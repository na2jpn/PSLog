"""Qt widget backed by the installed Evergreen WebView2 runtime (Windows x64)."""
import ctypes as c
import json
import os
from pathlib import Path
from hashlib import sha256

from PySide6.QtCore import Qt, QUrl, QTimer, Signal
from PySide6.QtWidgets import QWidget
from eqsl_archive import allowed
from webview2_com import P, W, INT, U64, call, check, get, handler, interface, owned, string

ENV10 = 'ee0eb9df-6f12-46ce-b53f-3f47b9c928e0'
ENV2 = '41f3632b-5ef4-404f-ad82-2d606c5a9a21'
CORE2 = '9e8f0cf8-e670-4b5e-b2bc-73e061e3184c'
CORE4 = '20d02d59-6df2-42dc-bd06-f98a694b1302'
SETTINGS4 = 'cb56846c-4168-4d53-b04f-03b6d6796ff2'
ENV_READY = '4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d'
CONTROL_READY = '6c4819f3-c9b7-4260-8127-c9f5bde7f68c'
SCRIPT_READY = '49511172-cc67-4bca-9923-137112f4c4cc'
START = '9adbe429-f36d-432b-9ddc-f8881fbd76e3'
FINISH = 'd33a35bf-1c49-4f98-93ab-006e0533fe1c'
POPUP = 'd4c185fe-c81c-4989-97af-2d3fa7ab5651'
DOWNLOAD = 'efedc989-c396-41ca-83f7-07f845a55724'
PROCESS_FAILED = '79e0aea4-990b-42d9-aa1d-0fcc2e5bc7f1'
INSTALL_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/#download-section'
LOADER = Path(__file__).resolve().parent / 'vendor/webview2/WebView2Loader.dll'


class Rect(c.Structure):
    _fields_ = [(s, INT) for s in ('left', 'top', 'right', 'bottom')]


def decode_result(result):
    # ExecuteScript adds a JSON layer to the JSON.stringify result.
    try:
        value = json.loads(result)
        if isinstance(value, str) and isinstance(json.loads(value), dict):
            return value
    except (ValueError, TypeError):
        pass
    return None


def load_runtime():
    dll = c.WinDLL(str(LOADER))
    dll.CreateCoreWebView2EnvironmentWithOptions.argtypes = [W, W, P, P]
    dll.CreateCoreWebView2EnvironmentWithOptions.restype = INT
    return dll


class EdgeView(QWidget):
    loadStarted = Signal()
    loadFinished = Signal(bool)
    urlChanged = Signal(QUrl)
    failed = Signal(str)

    def __init__(self, parent, *, smoke=False):
        super().__init__(parent)
        self.smoke = smoke
        account = getattr(parent, 'account', ('', ''))
        self._profile = 'PSLog' + sha256(json.dumps(account).encode()).hexdigest()[:24]
        self.setAttribute(Qt.WA_NativeWindow)
        self.setFocusPolicy(Qt.StrongFocus)
        self._env = self._controller = self._web = None
        self._closed = self._started = self._initialized = False
        self._url = QUrl()
        self._nav = None
        self._pending = None
        self._hooks = []
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(lambda: self._fail('起動が時間切れになりました。'))

    def url(self):
        return self._url

    def _fail(self, reason='ブラウザーの処理に失敗しました。'):
        if not self._closed:
            QTimer.singleShot(0, self, lambda: self._report(reason))

    def _report(self, reason):
        if not self._closed:
            self.stop()
            self.failed.emit(reason)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._started:
            self._started = True
            QTimer.singleShot(0, self, self._init)

    def _init(self):
        if self._closed:
            return
        try:
            self._timeout.start(20000)
            self._dll = load_runtime()
            check(c.windll.ole32.OleInitialize(None))
            self._initialized = True
            folder = Path(os.environ['LOCALAPPDATA']) / 'PSLog' / 'WebView2'
            folder.mkdir(parents=True, exist_ok=True)
            with handler(ENV_READY, self._environment, self._fail) as cb:
                check(self._dll.CreateCoreWebView2EnvironmentWithOptions(None, str(folder), None, cb))
        except (OSError, KeyError, AttributeError) as exc:
            self._fail('起動できません。' + (str(exc) if str(exc).startswith('WebView2 0x') else ''))

    def _environment(self, hr, env):
        if self._closed:
            return
        check(hr)
        call(env, 1)
        self._env = env
        with interface(env, ENV10) as extended, owned(get(extended, 20)) as options:
            # No sharing sign-ins across different stations or QTHs.
            check(call(options, 4, (W,), self._profile))
            check(call(options, 6, (INT,), 1))  # InPrivate
            with handler(CONTROL_READY, self._ready, self._fail) as cb:
                check(call(extended, 21, (P, P, P), int(self.winId()), options, cb))

    def _listen(self, obj, slot, iid, fn):
        token = U64()
        with handler(iid, fn, self._fail, event=True) as cb:
            check(call(obj, slot, (P, P), cb, c.byref(token)))
        call(obj, 1)
        self._hooks.append((obj, slot+1, token))

    def _ready(self, hr, controller):
        if self._closed:
            if controller:
                call(controller, 24)
            return
        check(hr)
        call(controller, 1)
        self._controller = controller
        web = self._web = get(controller, 25)
        with owned(get(web, 3)) as settings, interface(settings, SETTINGS4) as extended:
            # No host bridge, password manager, form autofill or developer tools.
            for slot in (6, 12, 14, 16, 26, 28):
                check(call(extended, slot, (INT,), 0))
        self._listen(web, 7, START, self._starting)
        self._listen(web, 15, FINISH, self._finished)
        self._listen(web, 44, POPUP, lambda src, args: check(call(args, 6, (INT,), 1)))
        self._listen(web, 25, PROCESS_FAILED, lambda *_: self._fail())
        with interface(web, CORE4) as extra:
            self._listen(extra, 75, DOWNLOAD, lambda src, args: check(call(args, 5, (INT,), 1)))
        self._resize()
        check(call(controller, 4, (INT,), 1))
        self._timeout.stop()
        if self.smoke:
            check(call(web, 6, (W,), '<html><body>PSLog</body></html>'))
        elif self._pending:
            self.load(self._pending)
            self._pending = None

    def _resize(self):
        rect = Rect()
        if c.windll.user32.GetClientRect(P(int(self.winId())), c.byref(rect)):
            check(call(self._controller, 6, (Rect,), rect))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._controller:
            self._resize()

    def _starting(self, sender, args):
        uri = string(args, 3)
        permitted = (uri == 'about:blank' or uri.startswith('data:text/html')) if self.smoke else allowed(uri)
        if self._closed or not permitted:
            check(call(args, 8, (INT,), 1))
            return
        self._nav = get(args, 9, U64)
        self._url = QUrl(uri)
        self.loadStarted.emit()
        self.urlChanged.emit(self._url)

    def _finished(self, sender, args):
        if self._closed or get(args, 5, U64) != self._nav:
            return
        self._url = QUrl(string(sender, 4))
        if not self.smoke and not allowed(self._url.toString()):
            self._fail('公式サイト以外のページは開けません。')
            return
        self.urlChanged.emit(self._url)
        self.loadFinished.emit(bool(get(args, 3, INT)))

    def load(self, url):
        if self._closed:
            return
        if not allowed(url.toString()):
            self._fail('公式サイト以外のページは開けません。')
        elif not self._web:
            self._pending = url
        else:
            try:
                check(call(self._web, 5, (W,), url.toString()))
            except OSError:
                self._fail('ページを開けません。')

    def post(self, url, body):
        if self._closed or not allowed(url):
            return
        try:
            # A native request, never a password in JS, a URL or a command line.
            stream = c.windll.shlwapi.SHCreateMemStream
            stream.argtypes = [c.c_char_p, c.c_uint32]
            stream.restype = P
            with owned(stream(body, len(body))) as data, interface(self._env, ENV2) as env:
                if not data:
                    raise OSError()
                request = P()
                header = 'Content-Type: application/x-www-form-urlencoded\r\n'
                check(call(env, 8, (W, W, P, W, P), url, 'POST', data, header, c.byref(request)))
                with owned(request.value) as req, interface(self._web, CORE2) as web:
                    check(call(web, 63, (P,), req))
        except OSError:
            self._fail('ログイン要求を送信できません。')

    def runJavaScript(self, script, world, callback):
        if self._closed:
            return
        serial = self._nav

        def completed(hr, result):
            if self._closed or self._nav != serial:
                return
            value = decode_result(c.wstring_at(result)) if hr >= 0 and result else None
            if value is None:
                self._fail('公式ページの応答を読み取れません。')
            else:
                callback(value)

        try:
            with handler(SCRIPT_READY, completed, self._fail) as cb:
                check(call(self._web, 29, (W, P), script, cb))
        except OSError:
            self._fail()

    def lock_input(self):
        # A native child HWND ignores Qt's WA_TransparentForMouseEvents.
        c.windll.user32.EnableWindow(P(int(self.winId())), False)

    def stop(self):
        if self._closed:
            return
        self._closed = True
        self._timeout.stop()
        for ptr, remove, token in reversed(self._hooks):
            call(ptr, remove, (U64,), token)
            call(ptr, 2)
        self._hooks.clear()
        if self._web:
            call(self._web, 43)
        if self._controller:
            call(self._controller, 24)
        for ptr in (self._web, self._controller, self._env):
            if ptr:
                call(ptr, 2)
        self._controller = self._web = self._env = None
        if self._initialized:
            c.windll.ole32.OleUninitialize()


def self_check():
    """Run the frozen Windows host against an in-memory page, without logging in."""
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    view = EdgeView(None, smoke=True)
    view.setAttribute(Qt.WA_DontShowOnScreen)
    view.resize(500, 300)

    def loaded(ok):
        if ok:
            view.runJavaScript('JSON.stringify({body: document.body.innerText})', 1,
                               lambda s: app.exit(0 if json.loads(s).get('body') == 'PSLog' else 3))
        else:
            app.exit(2)

    view.loadFinished.connect(loaded)
    view.failed.connect(lambda _: app.exit(4))
    QTimer.singleShot(25000, view, lambda: app.exit(5))
    view.show()
    result = app.exec()
    view.stop()
    return result

