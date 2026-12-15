"""First-party eQSL sign-in and selected Archive moves."""
import json
import sys
from pathlib import Path
from time import monotonic
from PySide6.QtCore import Qt, QTimer, QUrl, QElapsedTimer
from PySide6.QtWidgets import QLabel, QHBoxLayout, QVBoxLayout, QPlainTextEdit

from eqsl_archive import allowed, form_script, LOGIN, SELECTOR
from eqsl_actions import archive_label
from eqsl_login import login_body, STATUS_SCRIPT
from search_ui import button
from storage import StorageError
from window_geometry import SafeDialog

USE_EDGE = sys.platform == 'win32' and (
    not getattr(sys, 'frozen', False) or
    (Path(__file__).resolve().parent / 'vendor/webview2').is_dir())
if USE_EDGE:
    from webview2_host import EdgeView, INSTALL_URL
else:
    from eqsl_qt import ArchiveProfile, OfficialPage, QWebEngineView, QWebEngineHttpRequest


class MoveDialog(SafeDialog):
    POST_LIMIT_MS = 20000
    NO_NAV_MS = 8000

    def __init__(self, parent, selection, nickname):
        super().__init__(parent)
        self.selection = selection
        self.reason = ''
        self.stage = 'login'
        self.login_attempted = False
        self.login_visit = False
        self.load_id = 0
        self.account = (selection.plan.own, nickname.strip())
        self.setWindowTitle('eQSL.cc － 選択したカードをArchiveへ')
        self.resize(1020,750)
        layout = QVBoxLayout(self)
        name = self.account[0]+(' / '+self.account[1] if self.account[1] else '')
        self.name = name
        self.note = QLabel(name+' のログイン状態を確認しています…')
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        targets = QPlainTextEdit()
        targets.setReadOnly(True)
        targets.setMaximumHeight(92)
        targets.setPlainText('\n'.join(map(archive_label,selection.entries)))
        layout.addWidget(targets)
        self.view = EdgeView(self) if USE_EDGE else QWebEngineView(self)
        if USE_EDGE:
            self.view.failed.connect(self.web_error)
            self.install = QLabel('<a href="'+INSTALL_URL+'">Microsoft公式サイトでWebView2 Runtimeを入手</a>')
            self.install.setOpenExternalLinks(True)
            self.install.hide()
            layout.addWidget(self.install)
        layout.addWidget(self.view,1)
        actions = QHBoxLayout()
        self.hint = QLabel()
        self.hint.setStyleSheet('color:#126332;font-weight:bold;')
        self.hint.setWordWrap(True)
        actions.addWidget(self.hint,1)
        self.start = button(f'{name} で {len(selection.entries)}件をArchiveへ移動',self.begin)
        self.start.setAutoDefault(False)
        self.start.setStyleSheet('QPushButton:enabled {background:#1764a8;color:white;font-weight:bold;padding:7px 12px;}')
        self.start.setEnabled(False)
        actions.addWidget(self.start)
        self.stop = button('中止',self.reject)
        actions.addWidget(self.stop)
        layout.addLayout(actions)
        if USE_EDGE:
            self.page = self.view
            fresh = True
        else:
            # One private profile per station/QTH, reused only within the receipt window.
            if not hasattr(parent,'archive_profiles'):
                parent.archive_profiles = {}
                parent.finished.connect(parent.archive_profiles.clear)
            fresh = self.account not in parent.archive_profiles
            if fresh:
                parent.archive_profiles[self.account] = ArchiveProfile(parent)
            self.page = parent.archive_profiles[self.account].new_page(self.view)
            self.view.setPage(self.page)
        self.watch = QTimer(self)
        self.watch.setSingleShot(True)
        self.watch.timeout.connect(self.expired)
        self.elapsed = QElapsedTimer()
        self.ticker = QTimer(self)
        self.ticker.setInterval(250)
        self.ticker.timeout.connect(self.refresh_wait)
        self.view.urlChanged.connect(self.location_changed)
        self.view.loadStarted.connect(self.loading)
        self.view.loadFinished.connect(self.loaded)
        self.login_visit = fresh
        self.view.load(QUrl(LOGIN if fresh else SELECTOR))

    def web_error(self, reason):
        if self.stage == 'done':
            return
        if self.stage != 'login':
            self.end('WebView2：'+reason)
            return
        self.start.setEnabled(False)
        self.hint.clear()
        self.note.setStyleSheet('color:#9d241a;')
        self.note.setText('WebView2：'+reason+' Microsoft Edge WebView2 Runtimeを確認し、画面を開き直してください。')
        self.install.show()

    def location_changed(self,url):
        if self.stage=='login' and url.path().lower().endswith('/cookietest.cfm'):
            self.note.setText('ログイン処理中です。公式画面のお知らせが出たら、内容を確認して「OK」を押してください。')

    def loading(self):
        if self.stage=='done':
            return
        self.load_id += 1
        self.start.setEnabled(False)
        self.hint.clear()
        if self.stage=='posting' and not self.navigating:
            self.navigating = True
            self.record('ページの読み込み開始')
            self.refresh_wait()
        elif self.stage=='login':
            self.note.setStyleSheet('')
            self.note.setText(self.name+' のログイン状態を確認しています…')

    def record(self,message):
        self.selection.events.append(f'【移動操作 {self.elapsed.elapsed()/1000:.1f}秒】{message}')

    def refresh_wait(self):
        if self.stage!='posting':
            return
        limit = self.POST_LIMIT_MS if self.navigating else self.NO_NAV_MS
        left = max(0,limit-self.elapsed.elapsed())
        if not left:
            self.expired()
            return
        state = '公式ページの応答待ち' if self.navigating else ('移動ボタンを押しました' if self.clicked else '移動操作を確認中')
        self.note.setText(f'{len(self.entries)}件：{state}。あと{(left+999)//1000}秒以内にArchive照合へ進みます。')

    def expired(self):
        if self.stage=='posting':
            reason = 'ページの読み込みが完了しませんでした。' if self.navigating else '移動操作後にページの切り替わりを確認できませんでした。'
            self.end(reason)
        else:
            self.end('InBoxの読込が時間切れになりました。')

    def begin(self):
        if self.stage!='login' or not self.start.isEnabled():
            return
        self.start.setEnabled(False)
        self.hint.clear()
        self.note.setStyleSheet('')
        self.stop.setFocus()
        if USE_EDGE:
            self.view.lock_input()
        self.view.setFocusPolicy(Qt.NoFocus)
        self.view.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.note.setText('InBoxから選択した交信を探しています…')
        if allowed(self.view.url().toString(),listing=True) and self.view.url().path().lower().endswith('/inboxselector.cfm'):
            self.stage = 'scan'
            self.watch.start(45000)
            self.loaded(True)
        else:
            self.go('scan',SELECTOR)

    def go(self,stage,url):
        if not allowed(url,listing=True):
            self.end('InBoxの一覧リンクを確認できません。')
            return
        self.stage = stage
        self.watch.start(45000)
        self.view.load(QUrl(url))

    def loaded(self,ok):
        if self.stage=='done':
            return
        if self.stage=='login':
            if not ok:
                self.note.setText('公式ログイン画面を読み込めません。接続を確認して開き直してください。')
                return
            serial = self.load_id
            self.page.runJavaScript(STATUS_SCRIPT,1,lambda raw:self.login_status(serial,raw))
            return
        if not ok:
            self.end('公式ページの読込に失敗しました。')
        elif self.stage=='posting' and self.navigating:
            self.record('ページの読み込み完了')
            self.ticker.stop()
            self.next_job()
        elif self.stage in ('scan','recheck'):
            if not allowed(self.view.url().toString(),listing=True):
                self.end('ログイン状態またはInBoxのページを確認できません。')
                return
            self.page.runJavaScript(form_script(self.account[0]),1,self.scanned)

    def login_status(self,serial,raw):
        if self.stage!='login' or serial!=self.load_id or not raw:
            return
        url = self.view.url().toString()
        if not allowed(url):
            return
        try:
            data = json.loads(raw)
            state = data['state']
        except (ValueError, KeyError, TypeError):
            self.note.setText('公式画面のログイン状態を確認できません。')
            return
        if state=='waiting':
            self.location_changed(self.view.url())
            return
        if state=='ready':
            if data['own'] and data['own']!=self.account[0].upper():
                self.note.setText('ログイン中の自局が異なります。'+self.name+' に切り替えてください。')
                return
            self.note.setStyleSheet('background:#e0f4e7;color:#125728;font-weight:bold;padding:8px;')
            self.note.setText('ログイン成功　右下の「Archiveへ移動」を押してください。')
            self.hint.setText('自局と対象を確認して、こちらを押してください →')
            self.start.setEnabled(True)
            return
        if state in ('login','unknown') and not self.login_visit:
            self.login_visit = True
            self.view.load(QUrl(LOGIN))
            return
        if state=='form' and not self.login_attempted:
            body = login_body(url,data,self.account[0],self.parent().password.text())
            if body is not None:
                self.login_attempted = True
                self.note.setText(self.name+' でeQSL.ccに自動ログインしています…')
                if USE_EDGE:
                    self.view.post(data['action'],body)
                    return
                req = QWebEngineHttpRequest(QUrl(data['action']),QWebEngineHttpRequest.Method.Post)
                req.setHeader(b'Content-Type',b'application/x-www-form-urlencoded')
                req.setPostData(body)
                self.view.load(req)
                return
        self.note.setText('自動ログインを確認できません。下の公式画面でログインまたはQTHの選択を完了してください。')

    def scanned(self,raw):
        if self.stage not in ('scan','recheck'):
            return
        try:
            data = json.loads(raw)
            if 'error' in data:
                self.end(data['error'])
                return
            url = self.view.url().toString()
            if self.stage=='scan':
                if 'selector' in data:
                    if getattr(self,'opened',False):
                        self.end('新着リンクからInBoxの入口に戻りました。移動操作はしていません。')
                        return
                    self.opened = True
                    self.go('scan',data['selector'])
                    return
                self.selection.scan(url,data['rows'])
                if data['next']:
                    self.note.setText(f'InBoxを検索中…  {len(self.selection.pages)}ページ確認')
                    self.go('scan',data['next'])
                    return
                if not self.selection.parsed and self.selection.row_count:
                    self.end('InBoxの交信日時・コールサインを読み取れません。')
                    return
                self.jobs = self.selection.jobs()
                self.next_job(data['rows'])
            elif url==self.current:
                self.submit(data['rows'])
            else:
                self.end('InBoxのページが変わりました。')
        except StorageError as exc:
            self.end(str(exc))
        except (TypeError,ValueError,KeyError,AttributeError):
            self.end('InBoxの一覧形式を確認できません。')

    def next_job(self,rows=None):
        if not self.jobs:
            self.end('')
            return
        self.current,self.entries = self.jobs.pop(0)
        if rows is not None and self.view.url().toString()==self.current:
            self.submit(rows)
        else:
            self.go('recheck',self.current)

    def submit(self,rows):
        picked = self.selection.choose(self.entries,rows)
        self.stage = 'posting'
        self.clicked = self.navigating = False
        self.elapsed.start()
        self.watch.start(self.POST_LIMIT_MS)
        self.record(f'InBoxで{len(picked)}件を特定')
        self.stop.setText('待機をやめて照合')
        self.ticker.start()
        self.refresh_wait()
        started = monotonic()
        for entry in self.entries:
            self.selection.attempted.add(entry.number)
            self.selection.attempted_at[entry.number] = started
            self.selection.notes[entry.number] = '対象特定・操作結果不明'
        group = self.entries
        self.page.runJavaScript(form_script(self.account[0],picked),1,lambda raw:self.submitted(group,raw))

    def submitted(self,group,raw):
        if self.stage!='posting' or group is not self.entries or not raw:
            return
        try:
            result = json.loads(raw)
            if 'error' in result:
                for entry in group:
                    self.selection.notes[entry.number] = '移動中止'
                    self.selection.attempted.discard(entry.number)
                self.end(result['error'])
                return
            if result['clicked']!=len(group):
                raise ValueError()
            event = {'submit':'フォーム送信イベントあり','cancelled':'標準の送信処理はキャンセル',
                     'none':'フォーム送信イベントなし'}[result['formEvent']]
        except (KeyError,ValueError,TypeError):
            self.end('移動操作の結果を読み取れませんでした。')
            return
        self.clicked = True
        self.record(f'移動ボタンをクリック（{event}）')
        for entry in group:
            self.selection.notes[entry.number] = 'ボタン操作済み・移動は下記照合結果を参照'
        self.refresh_wait()

    def end(self,reason):
        if self.stage=='done':
            return
        if self.stage=='posting':
            self.record(reason or 'Archive照合へ移行')
        self.reason = reason
        self.stage = 'done'
        self.watch.stop()
        self.ticker.stop()
        self.note.setText('移動操作を終了しました。Archiveを照合します…')
        QTimer.singleShot(0,self,self.accept)

    def done(self,result):
        self.stage = 'done'
        self.watch.stop()
        self.ticker.stop()
        self.view.stop()
        super().done(result)

    def reject(self):
        if self.stage=='login':
            super().reject()
        elif self.stage=='posting':
            self.end('応答待ちを終了しました。')
        else:
            self.end('中止しました。操作済みのカードを照合します。')
