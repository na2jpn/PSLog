"""Run with python -m devtools.eqsl_archive_smoke. No requests leave this fixture."""
from unittest.mock import patch
from urllib.parse import parse_qs
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit
from test_v127_archive import ArchiveTests, LIST, ROW
from eqsl_archive import LOGIN, SELECTOR, Selection
from eqsl_receipts import prepare
from test_v127 import adi


def fixture(variant):
    from eqsl_browser import MoveDialog, QWebEngineView, OfficialPage
    case = ArchiveTests()
    case.setUp()
    parent = QDialog()
    events = []
    parent.password = QLineEdit('test +&%#パス')
    auto = variant in ('close60','new60','badpassword','static60','loading60','cookie60')
    if auto:
        cards = [dict(TIME_ON=f'15{i:02d}00') for i in range(60)]
        case.path.write_bytes(adi(cards))
        plan = prepare(case.repo,case.path,'JX1XXX')
        for i in (4,5,6,9):
            plan.entries[i-1].archive_selected = True
        case.sel = Selection(plan)
    if variant=='duplicate_all':
        case.path.write_bytes(adi([{},{}]))
        plan=prepare(case.repo,case.path,'JX1XXX')
        for e in plan.entries:
            e.archive_selected=True
        case.sel=Selection(plan)
    form = ('<form method="POST" action="LoginFinish.cfm">'
            '<input name="Callsign"><input type="password" name="Password">'
            '<input type="submit" value="Login"></form>')

    def row(cells, n):
        tick = ' checked' if variant=='extra' and n==2 else ''
        if variant=='static60':
            tick += ' onclick="this.dataset.activated=1"'
        return ('<tr>'+''.join('<td>'+x+'</td>' for x in cells[:-1])+
                f'<td><input type=checkbox name=Archive value={n}{tick}>Archive</td></tr>')

    def load(view,u):
        if not isinstance(u,QUrl):
            assert auto and u.method()==u.Method.Post
            assert u.url().toString()==LOGIN.replace('Login.cfm','LoginFinish.cfm')
            fields = parse_qs(bytes(u.postData()).decode('ascii'))
            assert fields=={'Callsign':['JX1XXX'],'Password':[parent.password.text()]}
            events.append('POST')
            html = form if variant=='badpassword' else (
                    '<a href="Logout.cfm">Log Out</a><a href="InBox.cfm">InBox</a>'
                    '<p>新着のeQSLを見るには (60) <a href="InBoxSelector.cfm?Archive=1">click here</a>'
                    '<a href="https://example.invalid">click here</a>'
                    f'<a href="{LIST}">click here</a></p>')
            if variant=='cookie60':
                QTimer.singleShot(5,view,lambda:view.setHtml('Stand by...',QUrl(LOGIN.replace('Login.cfm','CookieTest.cfm'))))
            QTimer.singleShot(350 if variant=='cookie60' else 5,view,lambda:view.setHtml(html,QUrl(LOGIN if variant=='badpassword' else SELECTOR)))
            return
        url = u.toString()
        events.append(url)
        if url==LOGIN:
            html = form if auto else '<p>Logged in as JX1XXX</p>'
        elif url==SELECTOR:
            html = f'<table><tr><td>Entire InBox</td><td><a href="{LIST}">59</a></td></tr></table>'
        else:
            html = '<p>Logged in as '+('JX2XXX' if variant=='wrong' else 'JX1XXX')+'</p>'
            rows = (row(ROW,1)+row([ROW[0],'JA1AAA/1',*ROW[2:]],2)+
                    row([*ROW[:2],'13Dec2026 15:31',*ROW[3:]],3))
            if auto:
                rows = ''.join(row([*ROW[:2],f'13Dec2026 15:{i:02d}',*ROW[3:]],i+1) for i in range(60))
            if variant in ('duplicate','duplicate_all'):
                rows += row(ROW,4)
            action = 'Reject' if variant=='reject' else 'Move checked eQSLs to ARCHIVE'
            html += ('<form onsubmit="event.preventDefault();document.title=\'PICK:\'+'
                     'Array.from(document.querySelectorAll(\'input:checked\')).map(e=>e.value).join(\',\')">'
                     '<table>'+rows+'</table><input type=submit value="'+action+'"></form>')
        if variant=='static60':
            html=html.replace('input:checked','input:checked[data-activated]')
        QTimer.singleShot(5,view,lambda:view.setHtml(html,u))

    def changed(title):
        if title.startswith('PICK:'):
            events.append(title)
            if variant in ('static60','close60'):
                return
            if variant=='loading60':
                d.loading()
                return
            QTimer.singleShot(10,d,lambda:d.view.setHtml('<p>Moved</p>',QUrl(LIST)))

    def advance():
        if d.view.url().path().endswith('CookieTest.cfm'):
            events.append(('cookie','ログイン処理中' in d.note.text(),d.start.isEnabled()))
        elif variant=='badpassword':
            d.reject()
        elif 'Archiveへ移動' in d.note.text() and 'ログイン成功' in d.note.text():
            d.start.click()

    def loaded(ok):
        if d.stage=='login' and (not auto or 'POST' in events):
            QTimer.singleShot(130,d,advance)

    try:
        with patch.object(QWebEngineView,'load',load), \
             patch.object(OfficialPage,'acceptNavigationRequest',lambda p,u,t,m:u.scheme()=='data'):
            if variant=='close60':
                from eqsl_browser import ArchiveProfile
                from eqsl_ui import EQSLDialog
                from main import Window
                from storage import save_settings
                from PySide6.QtTest import QTest
                from time import monotonic
                save_settings(case.repo.root,{'own':'JX1XXX'})
                window=Window(case.repo.root)
                window.show()
                QTest.qWait(100)
                with patch('eqsl_credentials.AVAILABLE', False):
                    window.open_eqsl()
                tool=window.findChild(EQSLDialog)
                tool.password.setText(parent.password.text())
                tool.source.setText(str(case.path))
                tool.preview()
                for i in (4,5,6,9):
                    tool.table.item(i-1,2).setCheckState(Qt.Checked)
                with patch('eqsl_actions.download',return_value=adi([])) as get:
                    tool.move_button.click()
                    d=tool.move_dialog
                    d.NO_NAV_MS=550
                    d.view.titleChanged.connect(changed)
                    d.view.loadFinished.connect(loaded)
                    deadline=monotonic()+6
                    while monotonic()<deadline and (tool.move_dialog or tool.busy()):
                        QTest.qWait(20)
                    assert events==[LOGIN,'POST',LIST,'PICK:4,5,6,9'],events
                    assert get.call_count==1 and get.call_args.kwargs['archive_only']
                    assert '未確認 4' in tool.status.text() and tool.archive_timer.isActive()
                    result=QApplication.activeModalWidget()
                    assert result.windowTitle()=='Archive移動結果'
                    result.close()
                    tool.close()
                before=window.clock.text()
                QTest.qWait(1250)
                assert before!=window.clock.text()
                assert QApplication.activeModalWidget() is None
                assert not window.findChildren(EQSLDialog)
                assert not QApplication.instance().findChildren(ArchiveProfile)
                assert window.call.isEnabled()
                window.call.setFocus()
                QTest.keyClicks(window.call,'JX1XXX')
                assert window.call.text()=='JX1XXX'
                window.close()
                window.deleteLater()
                parent.deleteLater()
                print('close60 OK')
                return
            d = MoveDialog(parent,case.sel,'')
            d.NO_NAV_MS = 550
            d.POST_LIMIT_MS = 1250
            d.view.titleChanged.connect(changed)
            d.view.loadFinished.connect(loaded)
            QTimer.singleShot(6000,d,d.reject)
            result = d.exec()
            if auto and variant!='badpassword':
                expected = [LOGIN,'POST']
                if variant=='cookie60':
                    expected.append(('cookie',True,False))
                assert result and events==expected+[LIST,'PICK:4,5,6,9'], (events,d.reason)
                if variant=='static60':
                    assert '切り替わり' in d.reason and any('ボタンをクリック' in e for e in case.sel.events)
                elif variant=='loading60':
                    assert '読み込みが完了' in d.reason
                else:
                    assert not d.reason
            elif variant=='badpassword':
                assert not result and events==[LOGIN,'POST'] and not d.start.isEnabled(), events
            else:
                picks={'ok':['PICK:1'],'duplicate_all':['PICK:1,4']}
                assert result and events==[LOGIN,SELECTOR,LIST]+picks.get(variant,[]), events
                assert bool(d.reason)==(variant in ('extra','wrong','reject')), (variant,d.reason)
            print(variant,'OK')
            d.deleteLater()
            parent.deleteLater()
    finally:
        case.doCleanups()


if __name__=='__main__':
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    for variant in ('ok','duplicate','duplicate_all','wrong','extra','reject','new60','badpassword','cookie60','static60','loading60','close60'):
        fixture(variant)
    QTimer.singleShot(100,app.quit)
    app.exec()
