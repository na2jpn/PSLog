"""Selected eQSL replies, crash-safe send guard, results and Archive verification."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import json
import time
import re
import uuid

from eqsl_client import download, download_outbox, upload_one
from eqsl_receipts import card_identity, inbox_records, outbox_records, mode_key, local_mode_key, valid_rst
from exporting import adif_fields
from qsl_batch import commit, report_paths, BatchFailure
from storage import Snapshot, StorageError, replace_bytes, VERSION


def identity(hit):
    q=hit.qso
    return (hit.own,q.call.upper(),q.date,q.time,q.band,q.mode.upper())


def guard_path(folder,hit):
    key=hashlib.sha256(json.dumps(identity(hit)).encode()).hexdigest()
    return folder/'eqsl_outgoing'/(key+'.txt')


def reply_block(entry,hit):
    if not valid_rst(hit.qso.sent):
        return '送信RST不足'
    if entry.prop_mode:
        return '伝搬モードはWebで返信'
    return ''


def reply_adif(own,entry,hit,nickname):
    if (hit.own!=own or hit not in entry.candidates or entry.call!=hit.qso.call.upper()
            or not entry.stamp or abs(entry.minutes(hit))>10 or entry.can_apply(hit)):
        raise StorageError('返信対象が照合結果と一致しないか、既に処理されています。')
    if reply_block(entry,hit):
        raise StorageError(reply_block(entry,hit))
    fields=adif_fields(own,hit.qso,set(),remark_mapping={})
    fields['RST_SENT']=hit.qso.sent.strip()
    fields['APP_EQSL_QTH_NICKNAME']=nickname.strip()

    def tag(key,value):
        if not value.isascii() or not value.isprintable() or '<' in value or '>' in value:
            raise StorageError(f'{key}にADIFで送信できない文字があります。')
        return f'<{key}:{len(value)}>{value}'

    header='PSLog eQSL\r\n'+tag('PROGRAMID','PSLog')+tag('PROGRAMVERSION',VERSION)+'<EOH>\r\n'
    allowed=('STATION_CALLSIGN','CALL','QSO_DATE','TIME_ON','BAND','MODE','SUBMODE',
             'RST_SENT','APP_EQSL_QTH_NICKNAME')
    return (header+''.join(tag(k,fields[k]) for k in allowed if fields.get(k))+'<EOR>\r\n').encode('ascii')


def preview_replies(plan,nickname):
    jobs=[]
    seen=set()
    cards=set()
    protected={identity(h) for e in plan.entries for h in e.candidates if e.can_apply(h)}
    for e in plan.entries:
        h=e.reply_hit
        if h is None:
            continue
        key=identity(h)
        if e.selected or key in protected or key in seen or e.card_key in cards:
            raise StorageError('同じ交信の重複選択、または既に返信済みの候補があります。')
        seen.add(key)
        cards.add(e.card_key)
        if not plan.permits(h):
            raise StorageError('元ログの自局が照合範囲と異なります。')
        if jobs and h.own != jobs[0][1].own:
            raise StorageError('返信元が複数あります。元ログの自局ごとに分けて選択してください。')
        jobs.append((e,h,reply_adif(h.own,e,h,nickname)))
    if not jobs or plan.consumed:
        raise StorageError('返信する交信を選択してください。')
    return jobs


def report_file(folder,kind):
    return folder/f'eqsl_{kind}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.txt'


def write_report(path,lines):
    replace_bytes(path,('\r\n'.join(lines)+'\r\n').encode('utf-8-sig'),Snapshot(None,None))


def describe(entry,hit):
    q=hit.qso
    return (f'{entry.number}　{q.date} {q.time} JST　{q.call}　{q.band} MHz / {q.mode}'
            f'　送信RST {q.sent}　{hit.path.name} : {hit.line}行')


def save_reply_adif(repo,plan,nickname):
    """Manual eQSL file upload alternative. Does not send or write receipt flags."""
    jobs=preview_replies(plan,nickname)
    plan.snapshot.check(plan.source)
    folder=repo.root/'reports'
    for _,h,_ in jobs:
        h.snapshot.check(h.path)
        if guard_path(folder,h).exists():
            raise StorageError('送信履歴のある交信は除外してください。')
    data=jobs[0][2]+b''.join(data.split(b'<EOH>\r\n',1)[1] for _,_,data in jobs[1:])
    path=report_file(folder,'upload').with_suffix('.adi')
    replace_bytes(path,data,Snapshot(None,None))
    return path


def send_replies(repo,plan,password,nickname,cancelled,progress,*,interval=2,account=None):
    if not password:
        raise StorageError('eQSL.ccのパスワードを入力してください。')
    jobs=preview_replies(plan,nickname)
    sender=jobs[0][1].own
    if sender!=(account or plan.own):
        raise StorageError(f'返信元 {sender} のアカウントを確認してください。')
    folder=repo.root/'reports'
    path=report_file(folder,'reply')
    plan.snapshot.check(plan.source)
    if plan.watched_files(repo)!=sorted(plan.snapshots):
        raise StorageError('ログ構成が変わりました。再照合してください。')
    for p,s in plan.snapshots.items():
        s.check(p)
    lines=[f'eQSL.cc 返信結果　自局 {sender} ／ 受信 {plan.own}',f'受信ADIF: {plan.source}']
    accepted=[]
    counts=Counter()
    last=None
    stop=False
    for index,(entry,hit,data) in enumerate(jobs,1):
        if last is not None and not stop:
            while not cancelled() and time.monotonic()-last<interval:
                time.sleep(.05)
        guard=guard_path(folder,hit)
        label=describe(entry,hit)
        state,note='skip','中止または先行エラーのため未送信'
        if not stop and not cancelled():
            progress(index,len(jobs),hit.qso.call)
            try:
                hit.snapshot.check(hit.path)
                plan.snapshot.check(plan.source)
                if guard.exists():
                    state,note='duplicate','送信履歴あり。OutBoxで確認してください。'
                else:
                    # Exclusive creation before the POST. An interrupted upload is never retried silently.
                    marker=(label+'\n'+path.name+'\n').encode('utf-8')
                    replace_bytes(guard,marker,Snapshot(None,None))
                    if cancelled():
                        guard.unlink()
                    else:
                        last=time.monotonic()
                        state,note=upload_one(sender,password,data)
                        if state in ('failed','account','offline'):
                            guard.unlink()
                        if state=='ok':
                            accepted.append(replace(entry,reply_hit=None,server_confirmed=True,
                                reason='eQSL.ccへの返信成功',selected=[hit],pick=None,reply_confirmed=(hit.path,hit.line)))
                        if state in ('account','unknown','offline'):
                            stop=True
            except (StorageError,OSError) as exc:
                state,note='skip',str(exc)
                stop=True
        if state=='unknown':
            note='成否不明：'+note
        counts[state]+=1
        lines.append(f'[{note}] {label}')

    updated=0
    failed=counts['account']+counts['failed']
    problem=False
    if accepted:
        try:
            subset=replace(plan,entries=accepted)
            _,journal,_=commit(repo,subset,folder)
            updated=len(accepted)
            result,_=report_paths(journal)
            lines.extend(['',result.read_text(encoding='utf-8-sig')])
        except (StorageError,OSError,ValueError) as exc:
            problem=True
            lines.append('返信は送信済み。再送せず、元ログの保存状態を確認してください。'+str(exc))
            if isinstance(exc,BatchFailure) and exc.result_report:
                lines.append(str(exc.result_report))
    summary=(f'返信成功 {len(accepted)} ／ ログ更新 {updated if not problem else "要確認"} ／ '
             f'失敗 {failed} ／ 重複 {counts["duplicate"]} ／ 成否不明 {counts["unknown"]} ／ 未送信 {counts["skip"]+counts["offline"]}')
    if counts['offline']:
        summary+='\n接続できず送信していません。通信環境を確認してください。'
    if counts['unknown'] or counts['duplicate']:
        summary+='\n「OutBox照合」で送信履歴を確認してください。'
    if problem:
        summary+='\n再送せず、OutBoxと元ログを確認してください。'
    lines.insert(1,summary)
    write_report(path,lines)
    return summary,path


def archive_worklist(plan):
    return [e for e in plan.entries if e.stamp and e.archive_selected and not e.archive_verified]


def archive_label(e):
    utc=e.stamp-timedelta(hours=9)
    return f'{e.number}　{utc:%Y-%m-%d %H:%M} UTC　{e.call}　{e.band} / {e.mode}'


def verify_archive(repo,plan,password,nickname,cancelled,*,detail=None):
    """Only a positive Archive match proves presence. Missing InBox alone is insufficient."""
    selected=archive_worklist(plan)
    if not selected:
        raise StorageError('既読欄でカードを選択してください。')
    plan.snapshot.check(plan.source)
    dates=[(e.stamp-timedelta(hours=9)).strftime('%Y%m%d') for e in selected]
    data=download(plan.own,password,nickname,min(dates),max(dates),cancelled,archive_only=True)
    archived=Counter(card_identity(r) for r in inbox_records(data,plan.own)
                     if r.get('APP_EQSL_SWL','').strip().upper()!='Y')
    source=Counter(e.card_key for e in plan.entries)
    requested=Counter(e.card_key for e in selected)
    lines=[]
    verified=set()
    for e in selected:
        count=archived[e.card_key]
        if count==source[e.card_key]==requested[e.card_key]:
            verified.add(e.number)
            status='Archive確認済'
        elif count:
            status=f'同一カード・要確認（受信 {source[e.card_key]}／選択 {requested[e.card_key]}／Archive {count}）'
        else:
            status='Archive未確認'
        lines.append(f'[{status}] '+archive_label(e))
    summary=f'Archive確認済 {len(verified)} ／ 未確認 {len(selected)-len(verified)}'
    path=report_file(repo.root/'reports','archive')
    if detail is not None:
        detail.extend(lines)
    else:
        if len(verified)<len(selected):
            lines.append('移動操作をした場合は約2分後に「Archive照合」を押してください。'
                         'それでも未確認なら「未読のみ（InBox）」で再取得し、対象が残っているか確認してください。')
        write_report(path,[f'自局 {plan.own}　'+summary,'返信なし・ログ変更なし',*lines])
    return summary,path,verified



def check_outbox(repo, plan, password, nickname, cancelled, hit, *, account=None):
    """Read one UTC day. Never upload or edit a log when checking transport failures."""
    folder=repo.root/'reports'
    marker=Snapshot.read(guard_path(folder,hit))
    if marker.data is None or not plan.permits(hit) or hit.own!=(account or plan.own) or not any(hit in e.candidates for e in plan.entries):
        raise StorageError('送信履歴が変わりました。再照合してください。')
    plan.snapshot.check(plan.source)
    hit.snapshot.check(hit.path)
    q=hit.qso
    fields=adif_fields(hit.own,q,set(),remark_mapping={})
    utc=datetime.strptime(fields['QSO_DATE']+fields['TIME_ON'],'%Y%m%d%H%M%S')
    data=download_outbox(hit.own,password,nickname,utc,cancelled)
    if cancelled():
        raise StorageError('照合を中止しました。')
    rows=outbox_records(data,hit.own) if data is not None else []
    exact=0
    same=[]
    for row in rows:
        if row.get('CALL','').strip().upper()!=q.call.upper():
            continue
        same.append(row)
        mode=mode_key(row.get('MODE',''),row.get('SUBMODE',''))
        tm=row.get('TIME_ON','').strip()
        if (row.get('QSO_DATE')==fields['QSO_DATE'] and tm in (fields['TIME_ON'],fields['TIME_ON'][:4])
                and row.get('BAND','').lower()==fields['BAND'].lower() and mode==local_mode_key(q.mode)
                and row.get('STATION_CALLSIGN',hit.own).upper()==hit.own
                and row.get('QSL_SENT','').upper()=='Y' and row.get('QSL_SENT_VIA','').upper()=='E'
                and not row.get('PROP_MODE') and not row.get('SAT_NAME')
                and row.get('RST_SENT',q.sent).strip()==q.sent.strip()):
            exact+=1
    label=f'{hit.own} → {q.call}　{utc:%Y-%m-%d %H:%M} UTC　{q.band} MHz / {q.mode}'
    if exact==1:
        state='found'
        note='OutBoxに送信記録があります。再送せず、該当行の「反映」を選んでください。'
    elif same:
        state='review'
        note='同じ相手の交信があります。日時・バンド・モード・送信RSTを公式OutBoxで確認してください。'
    else:
        state='missing'
        note='この日のOutBoxに該当局が見つかりません。未送信とは限りません。公式OutBoxも確認してください。'
    hit.snapshot.check(hit.path)
    marker.check(guard_path(folder,hit))
    path=report_file(folder,'outbox')
    write_report(path,[label,note,'送信・ログ更新なし',*[f"{r.get('QSO_DATE','')} {r.get('TIME_ON','')} UTC　{r.get('BAND','')} / {r.get('MODE','')} {r.get('SUBMODE','')}　RST {r.get('RST_SENT','')}" for r in same]])
    return state,label+'\n'+note,path,marker


def uncertain_report(folder,marker):
    """A completed unknown result is required. Never unlock successful or in-flight uploads."""
    lines=marker.data.decode('utf-8').splitlines()
    if len(lines)!=2 or not re.fullmatch(r'eqsl_reply_\d{8}_\d{6}_[0-9a-f]{8}\.txt',lines[1]):
        return False
    path=folder/lines[1]
    if not path.is_file():
        return False
    report=path.read_text(encoding='utf-8-sig').splitlines()
    return (len(report)>1 and '成否不明 1' in report[1] and
            any(line.startswith('[成否不明：') and line.endswith('] '+lines[0]) or
                line=='[通信または応答読込エラー] '+lines[0] for line in report))


def release_unknown(folder,hit,marker):
    path=guard_path(folder,hit)
    if not uncertain_report(folder,marker):
        raise StorageError('この交信の送信保留を解除できません。')
    hit.snapshot.check(hit.path)
    marker.check(path)
    path.rename(path.with_suffix('.'+uuid.uuid4().hex+'.reviewed'))
