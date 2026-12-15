"""Select only unambiguous incoming cards on the official eQSL InBox form."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import re
from urllib.parse import urlsplit, parse_qsl

from eqsl_actions import archive_label, archive_worklist, report_file, verify_archive, write_report
from storage import StorageError

SELECTOR = 'https://www.eqsl.cc/qslcard/InBoxSelector.cfm'
LOGIN = 'https://www.eqsl.cc/qslcard/Login.cfm'


def allowed(url, *, listing=False):
    try:
        p = urlsplit(url)
        if (p.scheme != 'https' or p.hostname not in ('www.eqsl.cc','eqsl.cc') or
                p.port not in (None,443) or p.username is not None or p.password is not None):
            return False
        if not listing:
            return True
        return (p.path.lower() in ('/qslcard/inbox.cfm','/qslcard/inboxselector.cfm') and
                all(k.lower() != 'archive' or v.lower() in ('0','no','false','')
                    for k,v in parse_qsl(p.query,keep_blank_values=True)))
    except ValueError:
        return False


_MONTHS = 'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split()
_DATE = re.compile(r'(?<!\d)(?:(\d{1,2})[\s/-]*([A-Z]{3})[\s/-]*(\d{4})|'
                   r'(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?)'
                   r'[\s,T]*(\d{1,2}):(\d{2})(?!\d)')


def row_key(cells):
    """Use UTC to the minute as shown in the web table. Never use local-log time."""
    cells = [' '.join(c.upper().split()) for c in cells]
    for i,cell in enumerate(cells):
        m = _DATE.search(cell)
        end = i
        if not m and i+1<len(cells) and re.match(r'^\d{1,2}:\d{2}',cells[i+1]):
            m = _DATE.search(cell+' '+cells[i+1])
            end += 1
        if not m:
            continue
        try:
            day,month,year,y,mo,d,h,minute = m.groups()
            if month:
                y,mo,d = year,_MONTHS.index(month)+1,day
            stamp = datetime(*map(int,(y,mo,d,h,minute)))
        except ValueError:
            return None
        calls = [x for x in cells[:i] if re.fullmatch(r'(?=.*\d)(?=.*[A-Z])[A-Z0-9/]+',x)]
        if len(calls)!=1 or end+2>=len(cells):
            return None
        band = cells[end+1].replace(' ','')
        mode = cells[end+2]
        sub = re.fullmatch(r'[\w-]+\s*\(\s*([\w-]+)\s*\)',mode)
        return calls[0],stamp,band,sub[1] if sub else mode
    return None


def key(e):
    return (e.call.upper(),(e.stamp-timedelta(hours=9)).replace(second=0,microsecond=0),
            e.band.upper(),e.mode.upper())


class Selection:
    """Move indistinguishable rows only as a complete, count-matched group."""
    def __init__(self, plan):
        self.plan = plan
        self.entries = archive_worklist(plan)
        self.counts = Counter(key(e) for e in plan.entries if e.stamp and not e.archive_verified)
        self.requested = Counter(key(e) for e in self.entries)
        self.matches = defaultdict(list)
        self.pages = []
        self.row_count = self.parsed = 0
        self.notes = {}
        self.attempted = set()
        self.attempted_at = {}
        self.events = []

    def scan(self, url, rows):
        if url in self.pages or len(self.pages)>=50 or not allowed(url,listing=True):
            raise StorageError('InBoxのページ範囲を特定できませんでした。')
        self.pages.append(url)
        for row in rows:
            self.row_count += 1
            identity = row_key(row)
            self.parsed += int(identity is not None)
            if identity in self.counts:
                self.matches[identity].append(url)

    def jobs(self):
        jobs = defaultdict(list)
        for e in self.entries:
            k = key(e)
            found = self.matches[k]
            if self.requested[k]!=self.counts[k]:
                self.notes[e.number] = '同じ交信が複数あり一部のみ選択・移動なし'
            elif not found:
                self.notes[e.number] = 'InBoxに一致なし'
            elif len(found)!=self.counts[k]:
                self.notes[e.number] = f'同じ交信の件数不一致（受信 {self.counts[k]}／InBox {len(found)}）・移動なし'
            elif len(set(found))!=1:
                self.notes[e.number] = '同じ交信が複数ページに分かれているため移動なし'
            else:
                jobs[found[0]].append(e)
        # Processing later pages first avoids shifting earlier page boundaries.
        return [(url,jobs[url]) for url in reversed(self.pages) if url in jobs]

    def choose(self, entries, rows):
        self.plan.snapshot.check(self.plan.source)
        grouped = defaultdict(list)
        for row in rows:
            grouped[row_key(row)].append(row)
        selected = []
        if any(e.number in self.attempted for e in entries):
            raise StorageError('操作済みの交信があるため、移動を中止しました。')
        for k,n in Counter(key(e) for e in entries).items():
            if n!=self.requested[k] or n!=self.counts[k] or len(grouped[k])!=n:
                raise StorageError('一覧が変わったため、移動を中止しました。')
            selected.extend(grouped[k])
        return selected


def finish_move(repo,plan,password,nickname,cancelled,selection,reason):
    detail = [f'自局 {plan.own}　返信なし・ログ変更なし',
              f'InBox {len(selection.pages)}ページ ／ 読取 {selection.parsed}行 ／ 形式不明 {selection.row_count-selection.parsed}行']
    detail.extend(selection.events)
    for e in selection.entries:
        status = selection.notes.get(e.number,'移動操作なし')
        detail.append(f'[{status}] '+archive_label(e))
    try:
        summary,_,verified = verify_archive(repo,plan,password,nickname,cancelled,detail=detail)
    except (StorageError,OSError) as exc:
        verified = set()
        summary = f'Archive照合未完了（{len(selection.entries)}件）。「Archive照合」で再確認してください。'
        detail.append('照合エラー：'+str(exc))
    if reason:
        detail.append('ブラウザー：'+reason)
        if len(verified)<len(selection.entries):
            summary += '\n'+reason
    skipped = {e.number for e in selection.entries if e.number not in selection.attempted
               and e.number not in verified and selection.notes.get(e.number,'').startswith('同じ交信')}
    if skipped:
        summary += f'\n重複分 {len(skipped)}件は移動していません。未読分を再取得し、同じ交信は全件選択してください。詳細は下の一覧をご確認ください。'
    if selection.attempted - verified:
        summary += '\n未確認分は移動操作から約2分たってから「Archive照合」で再確認してください。'
    path = report_file(repo.root/'reports','archive_move')
    write_report(path,[summary,*detail])
    return summary,path,verified


# Isolated browser world. Read visible cells, never cookies, login fields or hidden IDs.
# The final check and click run in one event-loop turn, against the current form.
def form_script(own, selected=None):
    return 'JSON.stringify(('+_FORM.replace('OWN_CALL',json.dumps(own.upper()))+')('+json.dumps(selected,ensure_ascii=True)+'))'


_FORM = r"""(wanted) => {
    const fail = error => ({error});
    const text = el => (el.innerText || el.textContent || '').trim().replace(/\s+/g,' ');
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility==='visible';
    const page = new URL(location.href);
    if (!/^https:\/\/(www\.)?eqsl\.cc$/i.test(page.origin) ||
        !/^\/qslcard\/inbox(selector)?\.cfm$/i.test(page.pathname) ||
        [...page.searchParams].some(([k,v])=>/^archive$/i.test(k) && !/^(0|false|no|)$/i.test(v)))
        return fail('InBoxの一覧ページではありません。');
    const body = document.body.innerText;
    if ([...document.querySelectorAll('input[type=password]')].some(visible) || /not yet logged in|ログインしていません/i.test(body))
        return fail('eQSL.ccのログインが必要です。');
    const own = body.match(/(?:Logged in as|Logged on as|Logged in:|ログイン中[:：])\s*([A-Z0-9/]*\d[A-Z0-9/]+)/i);
    if (own && own[1].toUpperCase() !== OWN_CALL) return fail('ログイン中の自局が違います。');
    const inboxLink = a => {
        const u = new URL(a.href,location.href);
        return /^https:\/\/(www\.)?eqsl\.cc$/i.test(u.origin) && !u.username && !u.password &&
            /^\/qslcard\/inbox\.cfm$/i.test(u.pathname) &&
            ![...u.searchParams].some(([k,v]) => /^archive$/i.test(k) && !/^(0|false|no|)$/i.test(v));
    };
    const selector = /\/inboxselector\.cfm$/i.test(page.pathname);
    if (selector && !wanted) {
        // The new-card graphic has a localized caption and a "click here" link.
        // Exclude the adjacent Archive, Reject Box and unrelated advertisement links.
        const candidates = [...document.links].filter(a=>visible(a) && inboxLink(a));
        const newCards = a => {
            if (!/click\s*here|ここをクリック|こちら|新着|new\s*eQSLs?/i.test(text(a))) return false;
            for (let node=a.parentElement; node && node!==document.body; node=node.parentElement) {
                const context=text(node);
                if (context.length>360) break;
                if (/新着(?:の)?\s*eQSL|未読(?:の)?\s*eQSL|new\s*(?:incoming\s*)?eQSLs?|new cards/i.test(context))
                    return true;
            }
            return false;
        };
        const fresh = [...new Set(candidates.filter(newCards).map(a=>a.href))];
        if (fresh.length===1) return {selector:fresh[0]};
        for (const tr of document.querySelectorAll('tr')) {
            if (![...tr.cells].some(c => /^(Entire InBox|全受信箱|受信箱全体|すべてのInBox|全てのInBox)$/i.test(text(c)))) continue;
            const a = candidates.filter(x=>tr.contains(x) && /^(?:[\d,]+|All|すべて|全て)$/i.test(text(x))).pop();
            if (a) return {selector:a.href};
        }
        const here = [...new Set(candidates.filter(a=>/^(?:click\s*here|こちら|ここをクリック)$/i.test(text(a))).map(a=>a.href))];
        if (here.length===1) return {selector:here[0]};
        if (!document.querySelector('input[type=checkbox]')) {
            if (/新着(?:の)?\s*eQSL|new\s*eQSLs?/i.test(body))
                return {selector:new URL('InBox.cfm',location.href).href};
            return fail('InBoxの入口で新着カード一覧へのリンクを特定できません。');
        }
    }
    const archiveLabel = s => /^(?:Move\s+checked\s+eQSLs?\s+to\s+(?:the\s+)?ARCHIVE|(?:チェック|選択)した(?:すべての)?\s*(?:eQSL|カード)(?:を)?\s*(?:アーカイブ|Archive)(?:へ|に)(?:移動)?)[.!。]?$/i.test(s.trim().replace(/\s+/g,' '));
    const buttons = [...document.querySelectorAll('input[type=submit],input[type=button],button,input[type=image]')]
        .filter(el => visible(el) && [el.tagName==='BUTTON'?text(el):el.value,el.alt,el.title].some(s => s && archiveLabel(s)));
    if (!buttons.length || !buttons[0].form || buttons.some(b => b.form!==buttons[0].form))
        return fail('InBoxの一覧でArchiveボタンを特定できません（チェック欄 '+document.querySelectorAll('input[type=checkbox]').length+'件）。');
    const submit = buttons[0], form = submit.form;
    const action = new URL(submit.hasAttribute('formaction') ? submit.formAction : form.action, location.href);
    if (action.origin!==page.origin || !/^\/qslcard\//i.test(action.pathname) ||
        /reject|confirm|delete|upload|import/i.test(action.pathname) || submit.disabled)
        return fail('移動先を確認できません。');
    const boxes = [...form.elements].filter(x=>x.type==='checkbox');
    const pairs = [];
    for (const box of boxes) {
        let tr = box.closest('tr');
        while (tr && tr.cells.length<4) tr = tr.parentElement.closest('tr');
        if (!tr || !visible(box) || tr.querySelectorAll('input[type=checkbox]').length!==1) continue;
        const cells = [...tr.cells].map(c=>text(c).slice(0,120));
        pairs.push({box,cells});
    }
    if (!pairs.length && boxes.length) {
        return fail('InBoxの選択欄と交信の対応を確認できません。');
    }
    if (!wanted) {
        const next = [...document.links].find(a=>visible(a) && /^(next(?: page| \d+)?|次へ|次のページ)\s*[>»→]*$/i.test(text(a)||a.title));
        return {rows:pairs.map(p=>p.cells),next:next ? next.href : ''};
    }
    if (!wanted.length || boxes.some(b=>b.checked)) return fail('既存のチェックがあるか、対象がありません。');
    const chosen = new Set(), counts = new Map();
    for (const row of wanted) {
        const k = JSON.stringify(row);
        counts.set(k,(counts.get(k)||0)+1);
    }
    for (const {box,cells} of pairs) {
        const k = JSON.stringify(cells);
        if (!counts.has(k)) continue;
        if (counts.get(k)===0 || box.matches(':disabled') ||
            /reject|confirm|delete/i.test(box.name)) return fail('移動対象の行を再確認できません。');
        counts.set(k,counts.get(k)-1);
        chosen.add(box);
    }
    if (chosen.size!==wanted.length) return fail('移動対象の件数が変わりました。');
    // Fire the site's click/change handlers (some forms track selected IDs separately).
    for (const b of chosen) {
        if (b.checked || !b.isConnected || b.form!==form) return fail('選択欄が変化しました。移動を中止します。');
        b.click();
    }
    const current = [...form.elements].filter(x=>x.type==='checkbox');
    if (current.length!==boxes.length || current.some(b=>!boxes.includes(b) || b.checked!==chosen.has(b)) ||
        [...chosen].some(b=>!current.includes(b) || !b.checked || b.matches(':disabled')))
        return fail('チェック内容が一致しません。移動を中止します。');
    const destination = submit.hasAttribute('formaction') ? submit.formAction : form.action;
    if (!submit.isConnected || submit.form!==form || submit.matches(':disabled') ||
        new URL(destination,location.href).href!==action.href)
        return fail('移動ボタンの状態が変化しました。移動を中止します。');
    // Keep the response in this view, including forms targeting a named window.
    const target = submit.hasAttribute('formtarget') ? submit.formTarget : form.target;
    if (target && !/^_(self|top|parent)$/i.test(target)) submit.formTarget='_self';
    let event=null;
    form.addEventListener('submit',e=>{event=e;},{capture:true,once:true});
    submit.click();
    return {clicked:chosen.size,formEvent:event ? (event.defaultPrevented?'cancelled':'submit') : 'none'};
}"""
