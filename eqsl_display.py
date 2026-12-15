"""Show only explicitly selected cards, then independently verify Archive."""
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
import time
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, build_opener
from urllib.error import HTTPError

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImageReader
from eqsl_actions import archive_label, archive_worklist, verify_archive, report_file, write_report
from eqsl_client import Page, _get, checked_url, NoPostRedirect, _transport_error, download
from eqsl_receipts import inbox_records, card_identity
from storage import VERSION, Snapshot, StorageError, operation_lock, replace_bytes

GRAPHIC = 'https://www.eqsl.cc/qslcard/GeteQSL.cfm'
INTERVAL = 13
MAX_CARDS = 5


class CardPage(Page):
    def __init__(self):
        super().__init__()
        self.images = []

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == 'img':
            src = dict(attrs).get('src')
            if src:
                self.images.append(src)


def card_image(raw):
    if len(raw) > 8*1024*1024:
        raise StorageError('カード画像が8MBを超えました。')
    buf = QBuffer()
    buf.setData(raw)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    size = reader.size()
    if (bytes(reader.format()).lower() not in (b'jpeg', b'png', b'gif', b'webp')
            or not size.isValid() or min(size.width(),size.height()) < 80
            or size.width()*size.height() > 12000000):
        raise StorageError('カード画像を確認できません。')
    image = reader.read()
    if image.isNull():
        raise StorageError('カード画像が壊れています。')
    return image


def retrieve(own, password, entry, cancelled):
    utc = entry.stamp - timedelta(hours=9)
    fields = dict(Username=own, Password=password, CallsignFrom=entry.call,
                  QSOYear=utc.strftime('%Y'), QSOMonth=utc.strftime('%m'), QSODay=utc.strftime('%d'),
                  QSOHour=utc.strftime('%H'), QSOMinute=utc.strftime('%M'),
                  QSOBand=entry.band, QSOMode=entry.mode)
    request = Request(GRAPHIC, data=urlencode(fields).encode('ascii'),
                      headers={'User-Agent': f'PSLog/{VERSION} (+https://2jp.org/ps/pslog/)'})
    try:
        with build_opener(NoPostRedirect()).open(request,timeout=30) as response:
            raw = response.read(262145)
            if response.status != 200 or len(raw)>262144:
                raise StorageError('カード取得の応答が不正です。')
        text = raw.decode('utf-8',errors='replace')
        lower = text.casefold()
        if 'throttling invoked' in lower:
            raise StorageError('eQSL.ccが混雑しています。時間をおいてください。')
        if 'error:' in lower:
            for term,reason in [('overlapping','複数の自局アカウントで交信日が重なっています。'),
                               ('no match','交信日のアカウント・パスワードを確認してください。'),
                               ('cannot find','該当カードがありません。'),
                               ('not available','このカードは画像を取得できません。')]:
                if term in lower:
                    raise StorageError(reason)
            raise StorageError('eQSL.ccがカード取得を受け付けませんでした。')
        page=CardPage()
        page.feed(text)
        page.close()
        if len(page.images)!=1:
            raise StorageError('応答からカード画像を特定できません。')
        url=checked_url(urljoin(GRAPHIC,page.images[0]))
        if urlsplit(url).path.lower().endswith('.cfm') or cancelled():
            raise StorageError('画像取得を中止しました。')
        return _get(url,cancelled)[0]
    except HTTPError as ex:
        raise StorageError(f'カード取得：HTTP {ex.code}') from None
    except StorageError:
        raise
    except Exception as ex:
        raise StorageError(_transport_error('カード取得',ex)) from None


def _reserve(folder, cancelled):
    timer=folder/'last_request.txt'
    while not cancelled():
        with operation_lock(folder):
            snapshot=Snapshot.read(timer)
            now=time.time()
            remaining=INTERVAL-(now-float(snapshot.data or b'0'))
            if remaining<=0:
                replace_bytes(timer,str(now).encode('ascii'),snapshot)
                return
            if remaining>INTERVAL+1:
                raise StorageError('PCの日時を確認してください。')
        time.sleep(min(.25,remaining))
    raise StorageError('中止しました。')


def _unique(entry, records):
    # The graphic API has a five-minute tolerance and no record ID.
    matches=[]
    utc=entry.stamp-timedelta(hours=9)
    for row in records:
        key=card_identity(row)
        if key[0]!=entry.call or key[3]!=entry.band.upper():
            continue
        try:
            when=datetime.strptime(key[1]+key[2][:4],'%Y%m%d%H%M')
        except ValueError:
            return False
        if abs((utc-when).total_seconds())<=300:
            matches.append(key)
    return matches==[entry.card_key]


def display_cards(repo,plan,password,nickname,cancelled,progress,show):
    selected=archive_worklist(plan)
    if not password or not 1<=len(selected)<=MAX_CARDS:
        raise StorageError('パスワードを入力し、既読にするカードを1～5枚選んでください。')
    plan.snapshot.check(plan.source)
    folder=repo.root/'reports'/'eqsl_cards'
    notes=[]
    shown=0
    stamps=[e.stamp-timedelta(hours=9) for e in selected]
    lo=(min(stamps)-timedelta(minutes=5)).strftime('%Y%m%d')
    hi=(max(stamps)+timedelta(minutes=5)).strftime('%Y%m%d')
    data=download(plan.own,password,nickname,lo,hi,cancelled)
    all_rows=inbox_records(data,plan.own)
    source=Counter(e.card_key for e in plan.entries)
    for i,entry in enumerate(selected,1):
        if cancelled():
            break
        label=archive_label(entry)
        if source[entry.card_key]!=1 or not _unique(entry,all_rows):
            notes.append('【対象を特定できず】'+label)
            continue
        digest=hashlib.sha256(json.dumps([plan.own,entry.card_key]).encode()).hexdigest()
        path=folder/(digest+'.card')
        try:
            progress(i,len(selected),entry.call)
            if not path.exists():
                _reserve(folder,cancelled)
                if cancelled():
                    break
                if not path.exists():
                    raw=retrieve(plan.own,password,entry,cancelled)
                    image=card_image(raw)
                    replace_bytes(path,raw,Snapshot(None,None))
                else:
                    image=card_image(path.read_bytes())
            else:
                image=card_image(path.read_bytes())
            show(label,image)
            shown+=1
            notes.append('【画像表示】'+label)
        except (OSError,StorageError) as ex:
            notes.append(f'【表示中断】{label}　{ex}')
            break
    verified=set()
    summary='Archive未照合'
    path=report_file(repo.root/'reports','display')
    if not cancelled():
        try:
            summary,_,verified=verify_archive(repo,plan,password,nickname,cancelled,detail=notes)
        except (StorageError,OSError) as ex:
            notes.append(f'【Archive照合エラー】{ex}')
    else:
        notes.append('中止しました。移動の有無は「Archive照合」で確認してください。')
    summary=f'カード表示 {shown}/{len(selected)}　'+summary
    if len(verified)<len(selected):
        summary+='\nカード表示だけでは移動を確認できません。移動操作済みの場合は約2分後に「Archive照合」を押してください。'
    write_report(path,[plan.own,summary,'返信なし・ログ変更なし',*notes])
    return summary,path,verified
