"""Official eQSL DownloadInBox API. HTTPS only; credentials are never saved.

API: https://www.eqsl.cc/qslcard/DownloadInBox.txt (revised 12 Oct 2025).
The returned ADIF link is followed rather than assuming a download directory.
"""
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler
from urllib.error import HTTPError, URLError
import socket
import ssl
import re
from http.client import HTTPSConnection, IncompleteRead, RemoteDisconnected
import time

from storage import StorageError, VERSION
from model import validate_station
from eqsl_receipts import limits, inbox_records, unpack_inbox, MAX_ADIF_BYTES

ENDPOINT = 'https://www.eqsl.cc/qslcard/DownloadInBox.cfm'
OUTBOX = 'https://www.eqsl.cc/qslcard/DownloadADIF.cfm'
MAX_BYTES = MAX_ADIF_BYTES


def checked_url(url):
    parts = urlsplit(url)
    if (parts.scheme.lower() != 'https' or parts.hostname not in ('www.eqsl.cc', 'eqsl.cc')
            or parts.username or parts.password or parts.port not in (None, 443)):
        raise StorageError('eQSL.ccから許可されていない取得先が返されました。')
    return url


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        checked_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == 'a':
            href = dict(attrs).get('href')
            if href:
                self.links.append(href)

    def handle_data(self, data):
        self.text.append(data)


def _get(url, cancelled):
    checked_url(url)
    request = Request(url, headers={'User-Agent': f'PSLog/{VERSION} (+https://2jp.org/ps/pslog/)',
                                    'Accept': 'text/html,text/plain,application/octet-stream'})
    with build_opener(SafeRedirect()).open(request, timeout=20) as response:
        checked_url(response.geturl())
        data = bytearray()
        started = time.monotonic()
        while True:
            if cancelled():
                raise StorageError('取得を中止しました。')
            if time.monotonic()-started > 60:
                raise StorageError('eQSL.ccの応答読込が60秒を超えました。期間を短くして再取得してください。')
            chunk = response.read(65536)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise StorageError('eQSL受信データが32MBを超えました。期間を短くして取得してください。')
        return bytes(data), response.geturl()


def download(own, password, nickname='', start='', end='', cancelled=lambda: False, *, inbox_only=False, archive_only=False):
    """Read incoming cards without changing their confirmation or archive state."""
    own = validate_station(own, '')
    lo, hi = limits(start, end)
    if not password:
        raise StorageError('eQSL.ccのパスワードを入力してください。')
    return _download_adif(ENDPOINT, own, password, nickname, lo, hi, cancelled, inbox_only, archive_only)


def download_outbox(own, password, nickname, day, cancelled):
    own = validate_station(own, '')
    if not password:
        raise StorageError('eQSL.ccのパスワードを入力してください。')
    return _download_adif(OUTBOX, own, password, nickname, day, day, cancelled)


def _download_adif(endpoint, own, password, nickname, lo, hi, cancelled, inbox_only=False, archive_only=False):
    params = {'UserName': own, 'Password': password, 'HamOnly': '1'}
    if inbox_only and archive_only:
        raise StorageError('InBoxとArchiveの指定が重複しています。')
    if inbox_only or archive_only:
        params['Archive'] = '1' if archive_only else '0'
    if nickname.strip():
        params['QTHNickname'] = nickname.strip()
    if lo:
        params['LimitDateLo'] = lo.strftime('%m/%d/%Y')
    if hi:
        params['LimitDateHi'] = hi.strftime('%m/%d/%Y')
    # No cookie jar: another browser's signed-in account cannot override own.
    # Omitting Archive includes archived cards. UnconfirmedOnly means something else.
    try:
        if cancelled():
            raise StorageError('取得を中止しました。')
        data, response_url = _get(endpoint+'?'+urlencode(params), cancelled)
        page = Page()
        page.feed(unpack_inbox(data).decode('utf-8-sig', errors='replace'))
        page.close()
        message = ' '.join(' '.join(page.text).split())
        if 'your adif log file has been built' not in message.casefold():
            # Do not echo the response: the server can include credentials
            # with HTML escaping, whitespace normalization or URL encoding.
            if endpoint == OUTBOX and 'you have no log entries' in message.casefold() and 'error:' not in message.casefold():
                return None
            reason = '自局・パスワード・QTH Nickname・取得期間を確認してください。'
            if 'nickname' in message.casefold():
                reason = '同じコールに複数のQTHがある場合は、QTH Nicknameを確認してください。'
            elif 'password' in message.casefold():
                reason = '自局コールとパスワードを確認してください。'
            elif 'no records' in message.casefold() or 'no qsos' in message.casefold():
                reason = '対象の交信が見つかりません。取得期間を確認してください。'
            raise StorageError('eQSL.ccがADIFを作成しませんでした。'+reason)
        url = next((urljoin(response_url, href) for href in page.links
                    if urlsplit(href).path.lower().endswith('.adi')), None)
        if not url:
            url = next((urljoin(response_url, href) for href in page.links
                        if urlsplit(href).path.lower().endswith('.txt')), None)
        if not url:
            raise StorageError('eQSL.ccの応答にADIF取得リンクがありません。仕様変更の可能性があります。')
        checked_url(url)
        if cancelled():
            raise StorageError('取得を中止しました。')
        data, _ = _get(url, cancelled)
        data = unpack_inbox(data)
        if endpoint == ENDPOINT:
            inbox_records(data, own)
        return data
    except HTTPError as ex:
        raise StorageError(f'eQSL.ccとの通信でHTTP {ex.code}が返されました。時間を置いて再取得してください。') from None
    except (socket.timeout, TimeoutError):
        raise StorageError('eQSL.ccとの通信がタイムアウトしました（接続・応答待ち20秒）。') from None
    except URLError as ex:
        # Network exceptions may embed the complete authentication URL.
        raise StorageError('eQSL.ccに接続できません。ネットワーク・DNS・HTTPS証明書を確認してください。原因種別: '+type(ex.reason).__name__) from None


class NoPostRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never resend a QSO or its credentials to a redirect target.


def _transport_error(stage, exc):
    # Exception messages may include the request, URL, body or credentials.
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        reason = 'HTTPS証明書の検証失敗'
    elif isinstance(cause, ssl.SSLError):
        reason = 'TLS通信エラー'
    elif isinstance(cause, socket.gaierror):
        reason = 'DNS名前解決失敗'
    elif isinstance(cause, TimeoutError):
        reason = 'タイムアウト'
    elif isinstance(cause, RemoteDisconnected):
        reason = '応答前に接続が切断されました'
    elif isinstance(cause, ConnectionResetError):
        reason = '接続がリセットされました'
    elif isinstance(cause, IncompleteRead):
        reason = '応答が途中で切れました'
    else:
        reason = '通信または応答処理エラー'
    code = getattr(cause, 'winerror', None) or getattr(cause, 'errno', None)
    detail = type(cause).__name__
    if isinstance(code, int):
        detail += f' {code}'
    return f'{stage}：{reason}（{detail}）'


class UploadHTTPS(HTTPSHandler):
    """Keep urllib proxy and TLS handling. Record phases without recording requests."""
    stage = 'HTTPS接続準備'

    def https_open(self, req):
        tracker = self

        class Connection(HTTPSConnection):
            def connect(self):
                tracker.stage = 'HTTPS接続'
                super().connect()
                tracker.stage = '送信中'

            def getresponse(self):
                tracker.stage = '送信後の応答待ち'
                return super().getresponse()

        return self.do_open(Connection, req, context=self._context)


def upload_one(own, password, data):
    """POST one record so a partial batch success can never mark the wrong row."""
    import uuid
    if not password:
        raise StorageError('eQSL.ccのパスワードを入力してください。')
    boundary = 'PSLog' + uuid.uuid4().hex
    body = bytearray()
    for name, value in [('EQSL_USER', validate_station(own, '').encode('ascii')),
                        ('EQSL_PSWD', password.encode('utf-8')), ('Filename', data)]:
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
        if name == 'Filename':
            head += '; filename="PSLog.adi"\r\nContent-Type: application/octet-stream'
        body.extend((head+'\r\n\r\n').encode('ascii') + value + b'\r\n')
    body.extend(f'--{boundary}--\r\n'.encode('ascii'))
    request = Request('https://www.eqsl.cc/qslcard/ImportADIF.cfm', data=bytes(body),
                      headers={'Content-Type': 'multipart/form-data; boundary='+boundary,
                               'User-Agent': f'PSLog/{VERSION} (+https://2jp.org/ps/pslog/)'})
    stage = None
    transport = UploadHTTPS()
    start = time.monotonic()
    try:
        with build_opener(NoPostRedirect(),transport).open(request, timeout=60) as response:
            if response.status != 200:
                return 'unknown', f'HTTP {response.status}：送信結果不明'
            stage = 'HTTP 200 応答読込'
            size = response.getheader('Content-Length')
            raw = response.read(262145)
            if len(raw) > 262144:
                return 'unknown', '応答サイズ超過'
            if isinstance(size, str) and size.isdecimal() and len(raw) != int(size):
                return 'unknown', f'HTTP 200 応答が途中で切れました（受信 {len(raw)} バイト）'
        stage = 'HTTP 200 応答解析'
        if raw.startswith(b'\x1f\x8b'):
            raw = unpack_inbox(raw)
        page = Page()
        page.feed(raw.decode('utf-8-sig', errors='replace'))
        page.close()
        msg = ' '.join(' '.join(page.text).casefold().split())
    except HTTPError as exc:
        return 'unknown', f'HTTP {exc.code}：送信結果不明'
    except Exception as exc:
        failed_at = stage or transport.stage
        state = 'offline' if failed_at == 'HTTPS接続' else 'unknown'
        return state, _transport_error(failed_at, exc)+f'　経過 {time.monotonic()-start:.1f}秒'
    # Never display returned HTML, credentials or exception text.
    results = re.findall(r'\bresult:\s*(\d+)\s+out of\s+(\d+)\s+records? added\b', msg)
    if results == [('1','1')] and not re.search(r'error:|warning:|duplicate', msg):
        return 'ok', 'eQSL.cc 登録成功'
    if 'duplicate' in msg:
        return 'duplicate', '登録済みの可能性。OutBoxを確認してください。'
    if 'multiple accounts' in msg or 'no match on eqsl' in msg or 'missing eqsl' in msg:
        return 'account', '自局・パスワード・QTH Nickname・交信日の有効期間を確認してください。'
    if results == [('0','1')]:
        for term in ('bad mode', 'bad band', 'bad callsign', 'bad qso date', 'bad qso time', 'in future'):
            if term in msg:
                return 'failed', '登録拒否：'+term
        return 'failed', 'eQSL.ccが登録を拒否しました（0/1）。'
    return 'unknown', f'HTTP 200 登録結果を識別できません（{len(raw)} バイト）。'

