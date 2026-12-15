"""No live eQSL requests: use fake ADIF, POST responses and temporary logs."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from dataclasses import replace
import tempfile
import time
import unittest
from unittest.mock import patch
from PySide6.QtWidgets import QApplication,QLabel,QDialog,QPlainTextEdit,QPushButton,QMessageBox
from PySide6.QtCore import Qt,QCoreApplication,QEvent
from storage import Repository,StorageError
from eqsl_actions import preview_replies,send_replies,verify_archive
from eqsl_client import upload_one,ENDPOINT
from eqsl_receipts import prepare,valid_rst
from eqsl_ui import EQSLDialog
from model import QSO
from test_v127 import adi


class ReplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch('eqsl_credentials.AVAILABLE',False))
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(QCoreApplication.sendPostedEvents,None,QEvent.Type.DeferredDelete)
        self.repo=Repository(tmp.name)
        self.path=self.repo.path_for('JX1XXX','','2026-12-14')
        self.src=self.repo.root/'incoming.adi'
        self.q=QSO('2026-12-14','00:31','7','FT8','JA1AAA','-12','+04','Japan','Japan',
                   'BURO 備考 <<RMKS2>> ST001','')

    def plan(self,qs=None,records=None):
        for q in (qs or [self.q]):
            self.repo.open(self.path).append(q)
        self.src.write_bytes(adi(records or [{}]))
        return prepare(self.repo,self.src,'JX1XXX')

    def dialog(self):
        d=EQSLDialog(self.repo,'JX1XXX')
        def close():
            if d.worker:
                d.worker.requestInterruption()
                d.worker.wait(4000)
                self.app.processEvents()
            d.deleteLater()
        self.addCleanup(close)
        d.password.setText('secret')
        d.source.setText(str(self.src))
        d.preview()
        return d

    def wait(self,d):
        deadline=time.monotonic()+4
        while d.busy() and time.monotonic()<deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertFalse(d.busy(),d.status.text())

    def send(self,plan):
        return send_replies(self.repo,plan,'secret','Soka',lambda:False,lambda *a:None,interval=0)

    def test_utc_own_rst_and_only_intended_tags(self):
        plan=self.plan(records=[dict(RST_SENT='-04')])
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        data=preview_replies(plan,'Soka')[0][2].decode()
        for text in ('<TIME_ON:6>153100','<QSO_DATE:8>20261213','<RST_SENT:3>-12',
                     '<APP_EQSL_QTH_NICKNAME:4>Soka','<BAND:3>40m','<CALL:6>JA1AAA'):
            self.assertIn(text,data)
        for text in ('BURO','RST_RCVD','+04','ST001','-04','COMMENT','Japan','secret'):
            self.assertNotIn(text,data)

    def test_missing_report_cannot_send_or_mark_unsent(self):
        for value in ('','  ','-',' - ','－'):
            self.assertFalse(valid_rst(value))
        for value in ('59','599','-12','+03'):
            self.assertTrue(valid_rst(value))
        plan=self.plan([replace(self.q,sent='',received='')])
        d=self.dialog()
        self.assertEqual(d.table.item(0,1).text(),'送信RST不足')
        self.assertIsNone(d.table.item(0,3))
        self.assertFalse(d.table.item(0,0).flags() & Qt.ItemIsUserCheckable)
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        with self.assertRaises(StorageError):
            self.send(plan)

    def test_confirmed_tag_both_values_and_ag_only(self):
        self.plan(records=[dict(EQSL_AG='Y'),dict(EQSL_AG='N'),dict(APP_EQSL_AG='Y')])
        d=self.dialog()
        self.assertEqual([bool(e.selected) for e in d.plan.entries],[True,True,False])
        self.assertIsNone(d.table.item(2,3))
        self.assertFalse(d.reply_button.isEnabled())

    def test_duplicate_and_ambiguous_rows(self):
        self.plan([self.q,replace(self.q,time='00:34')],[{},{}])
        d=self.dialog()
        d.table.item(0,3).setCheckState(Qt.Checked)
        self.assertIsNone(d.table.item(2,3))
        self.assertIsNone(d.table.item(3,3))
        duplicate=d.plan.entries[1]
        duplicate.reply_hit=duplicate.candidates[1]
        with self.assertRaises(StorageError):
            preview_replies(d.plan,'')
        duplicate.reply_hit=None
        d.table.item(1,3).setCheckState(Qt.Checked)
        self.assertEqual(d.table.item(0,3).checkState(),Qt.Unchecked)
        self.assertEqual(len(preview_replies(d.plan,'')),1)
        self.assertTrue(d.reply_button.isEnabled())
        self.assertFalse(d.apply_button.isEnabled())

    def test_partial_success_preserves_rmks_and_raw_lines(self):
        qs=[self.q,replace(self.q,call='JA1BBB'),replace(self.q,call='JA1CCC')]
        plan=self.plan(qs,[dict(CALL=q.call) for q in qs])
        for e in plan.entries:e.reply_hit=e.candidates[0]
        with patch('eqsl_actions.upload_one',side_effect=[('ok','成功'),('failed','失敗'),('duplicate','重複')]):
            summary,path=self.send(plan)
        self.assertIn('返信成功 1 ／ ログ更新 1 ／ 失敗 1 ／ 重複 1',summary)
        log=self.repo.open(self.path).log
        self.assertIn(log.lines[0].raw.strip(),path.read_text(encoding='utf-8-sig'))
        self.assertIn('eQSL.R',log.records[0][1].remarks)
        self.assertIn('<<RMKS2>> ST001',log.records[0][1].remarks)
        self.assertEqual([q for _,q in log.records][1:],qs[1:])
        self.assertNotIn('secret',path.read_text(encoding='utf-8-sig'))


    def test_changed_log_blocks_post(self):
        plan=self.plan()
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        self.repo.open(self.path).append(replace(self.q,time='00:50'))
        with patch('eqsl_actions.upload_one') as post,self.assertRaises(StorageError):
            self.send(plan)
        post.assert_not_called()

    def test_accepted_but_save_failed_does_not_resend(self):
        plan=self.plan()
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        with patch('eqsl_actions.upload_one',return_value=('ok','成功')) as post, \
             patch('eqsl_actions.commit',side_effect=StorageError('locked')):
            summary,path=self.send(plan)
            self.assertIn('要確認',summary)
            self.assertIn('再送せず',path.read_text(encoding='utf-8-sig'))
            self.send(plan)
            post.assert_called_once()
        self.assertEqual(self.repo.open(self.path).log.records[0][1],self.q)
        self.assertIsNone(self.dialog().table.item(0,3))

    def test_unknown_stops_following_jobs(self):
        plan=self.plan([self.q,replace(self.q,call='JA1BBB')],[{},dict(CALL='JA1BBB')])
        before=self.path.read_bytes()
        for e in plan.entries:e.reply_hit=e.candidates[0]
        with patch('eqsl_actions.upload_one',return_value=('unknown','不明')) as post:
            summary,path=self.send(plan)
            post.assert_called_once()
        self.assertIn('成否不明 1 ／ 未送信 1',summary)
        self.assertEqual(before,self.path.read_bytes())

    def test_post_and_redaction(self):
        with patch('eqsl_client.build_opener') as opener:
            response=opener.return_value.open.return_value.__enter__.return_value
            response.status=200
            for msg,status in [('Result: 1 out of 1 records added','ok'),
                               ('Warning: Bad record: Duplicate<br>Result: 0 out of 1 records added','duplicate'),
                               ('Error: No match on eQSL_User/eQSL_Pswd secret','account'),
                               ('Result: 0 out of 1 records added','failed'),
                               ('Result: 1 out of 2 records added','unknown'),('secret','unknown')]:
                response.read.return_value=msg.encode()
                kind,note=upload_one('JX1XXX','secret',b'<EOH><EOR>')
                self.assertEqual(kind,status)
                self.assertNotIn('secret',note)
            request=opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_method(),'POST')
            self.assertNotIn('secret',request.full_url)
            self.assertIn(b'name="Filename"',request.data)
            self.assertIn(b'name="EQSL_PSWD"',request.data)

    def test_close_returns_to_main_and_disposes_timers_and_dialogs(self):
        from main import Window
        from storage import save_settings
        save_settings(self.repo.root,{'own':'JX1XXX'})
        window=Window(self.repo.root)
        self.addCleanup(window.close)
        window.show()
        self.app.processEvents()
        for by_titlebar in (True,False):
            window.open_eqsl()
            d=window.findChild(EQSLDialog)
            self.assertTrue(d.isVisible())
            d.password.setText('dummy')
            d.downloaded(adi([{}]))
            d.table.item(0,2).setCheckState(Qt.Checked)
            d.archive_deadlines[d._archive_key(d.plan.entries[0])]=time.monotonic()+120
            d.refresh_archive()
            d.timer.start()
            self.assertTrue(d.archive_timer.isActive())
            if by_titlebar:
                d.close()
            else:
                next(b for b in d.findChildren(QPushButton) if b.text()=='閉じる').click()
            self.assertFalse(d.password.text())
            self.assertFalse(d.timer.isActive() or d.archive_timer.isActive())
            self.assertIsNone(d.plan)
            QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
            self.assertFalse(window.findChildren(EQSLDialog))
            self.assertIsNone(self.app.activeModalWidget())
            self.assertTrue(window.isEnabled())

    def test_close_during_fetch_does_not_block_or_render_late_data(self):
        from threading import Event
        waiting=Event()
        release=Event()
        d=self.dialog()
        d.open()
        def download(*args,**kwargs):
            waiting.set()
            release.wait(3)
            return adi([{}])
        with patch('eqsl_ui.download',side_effect=download), patch.object(d,'render') as render:
            d.fetch()
            try:
                self.assertTrue(waiting.wait(2))
                render.reset_mock()
                d.close()
                self.assertTrue(d.worker.isInterruptionRequested())
                self.assertTrue(d.isVisible())
                self.assertFalse(d.password.text())
            finally:
                release.set()
                self.wait(d)
            self.assertFalse(d.isVisible())
            self.assertFalse(d.timer.isActive())
            render.assert_not_called()

    def test_archive_verifies_checked_only_without_logging(self):
        self.plan(records=[dict(CALL='JA1BBB'),dict(CALL='JA1CCC')])
        before=self.path.read_bytes()
        d=self.dialog()
        self.assertFalse(d.archive_button.isEnabled())
        d.table.item(0,2).setCheckState(Qt.Checked)
        self.assertTrue(d.archive_button.isEnabled())
        page=b'Your ADIF log file has been built <a href="/in.adi">ADIF</a>'
        with patch('eqsl_client._get',side_effect=[(page,ENDPOINT),(adi([dict(CALL='JA1BBB')]),ENDPOINT)]) as get:
            d._start('archive')
            self.wait(d)
            self.assertIn('Archive=1',get.call_args_list[0].args[0])
        self.assertEqual([e.archive_verified for e in d.plan.entries],[True,False])
        self.assertFalse(d.archive_button.isEnabled())
        self.assertEqual(before,self.path.read_bytes())

    def test_pending_archive_recheck_timed_from_form_and_only_for_unverified(self):
        self.plan(records=[dict(CALL='JA1BBB'),dict(CALL='JA1CCC')])
        d=self.dialog()
        for row in (0,1):
            d.table.item(row,2).setCheckState(Qt.Checked)
        def moved(parent,selection,qth):
            for entry in selection.entries:
                selection.attempted.add(entry.number)
                selection.attempted_at[entry.number]=100
            dialog=QDialog(parent)
            dialog.selection=selection
            dialog.reason='応答待ち終了'
            return dialog
        with patch('eqsl_browser.MoveDialog',side_effect=moved) as move, \
             patch('eqsl_ui.time') as clock, \
             patch('eqsl_actions.download',return_value=adi([dict(CALL='JA1BBB')])) as get:
            clock.monotonic.return_value=120
            d.move_button.click()
            d.move_dialog.accept()
            self.wait(d)
            self.assertEqual([e.archive_selected for e in d.plan.entries],[False,True])
            result=next(w for w in d.findChildren(QDialog) if w.windowTitle()=='Archive移動結果')
            check=next(b for b in result.findChildren(QPushButton) if b.text().startswith('Archive照合'))
            self.assertFalse(check.isEnabled())
            self.assertTrue(any('あと100秒' in n.text() for n in result.findChildren(QLabel)))
            check.click()
            self.assertEqual(get.call_count,1)
            clock.monotonic.return_value=219.5
            d.archive_timer.timeout.emit()
            self.assertTrue(any('あと1秒' in n.text() for n in result.findChildren(QLabel)))
            result.reject()
            d.table.item(1,2).setCheckState(Qt.Unchecked)
            d.table.item(1,2).setCheckState(Qt.Checked)
            self.assertIn('あと1秒',d.archive_note.text())
            self.assertFalse(d.verify_button.isEnabled())
            clock.monotonic.return_value=220
            d.archive_timer.timeout.emit()
            self.assertTrue(d.verify_button.isEnabled())
            self.assertFalse(d.move_button.isEnabled())
            self.assertIn('「Archive照合」を押してください',d.archive_note.text())
            d.verify_button.click()
            self.wait(d)
            self.assertIn('未読のみ（InBox）',d.archive_note.text())
            self.assertFalse(d.archive_timer.isActive())
            self.assertTrue(d.plan.entries[1].archive_selected)
            self.assertEqual(get.call_count,2)
            self.assertTrue(all(c.kwargs['archive_only'] for c in get.call_args_list))
            move.assert_called_once()

    def test_archive_recheck_no_history_offers_guidance_without_new_delay(self):
        self.plan()
        d=self.dialog()
        d.table.item(0,2).setCheckState(Qt.Checked)
        with patch('eqsl_actions.download',return_value=adi([])):
            d.verify_button.click()
            self.wait(d)
        result=next(w for w in d.findChildren(QDialog) if w.windowTitle()=='Archive照合結果')
        self.assertIn('約2分後',d.status.text())
        self.assertIn('未読のみ（InBox）',result.findChild(QPlainTextEdit).toPlainText())
        self.assertNotIn('選択をArchiveへ',[b.text() for b in result.findChildren(QPushButton)])
        self.assertTrue(d.verify_button.isEnabled())

    def test_archive_absent_or_duplicate_not_assumed_read(self):
        plan=self.plan(records=[{}, {}, dict(CALL='JA1BBB')])
        for e in plan.entries:e.archive_selected=True
        with patch('eqsl_actions.download',return_value=adi([{}])):
            _,_,found=verify_archive(self.repo,plan,'secret','',lambda:False)
        self.assertFalse(found)

    def test_gui_reply_only_after_confirmation_and_show_saved_row(self):
        self.plan()
        d=self.dialog()
        self.assertEqual(d.table.item(0,11).text(),self.q.remarks)
        d.table.item(0,3).setCheckState(Qt.Checked)
        with patch('eqsl_actions.upload_one',return_value=('ok','成功')) as post:
            d.reply_button.click()
            post.assert_not_called()
            confirm=next(b for b in d.findChildren(QPushButton) if b.text()=='1件を送信する')
            confirm.click()
            self.wait(d)
            post.assert_called_once()
        self.assertFalse(d.reply_button.isEnabled())
        self.assertIn('eQSL.R',d.table.item(0,11).text())
        self.assertIn('要返信 0',d.summary.text())
        self.assertEqual(d.table.item(0,2).checkState(),Qt.Checked)
        self.assertFalse(d.plan.entries[0].archive_verified)
        raw=self.repo.open(self.path).log.lines[0].raw.strip()
        self.assertTrue(any(raw in w.toPlainText() for w in d.findChildren(QPlainTextEdit)))

    def test_received_and_duplicates_checked_only_after_local_receipt(self):
        self.plan([replace(self.q,remarks='eQSL'),replace(self.q,call='JA2BBB',remarks='BURO eQSL.R')],
                  [{},{},dict(CALL='JA2BBB'),dict(CALL='JA2BBB'),dict(CALL='JA2BBB',TIME_ON='153800'),
                   dict(CALL='JA3CCC')])
        d=self.dialog()
        def checks():
            return [d.table.item(i,2).checkState()==Qt.Checked for i in range(6)]
        self.assertEqual(checks(),[False,False,True,True,False,False])
        self.assertEqual(d.table.item(3,1).text(),'同一交信の重複入力')
        d.table.item(2,2).setCheckState(Qt.Unchecked)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes),patch('eqsl_actions.download') as get:
            d.apply_receipts()
            get.assert_not_called()
        self.assertEqual(checks(),[True,True,False,True,False,False])
        self.assertFalse(any(e.archive_verified for e in d.plan.entries))
        self.assertEqual(d.table.item(0,1).text(),'既受領スキップ')
        self.assertEqual(d.table.item(1,1).text(),'同一交信の重複入力')
        self.assertIn('3件',d.move_button.text())
        self.assertFalse(d.apply_button.isEnabled())
        d.clear_selection()
        self.assertFalse(any(checks()))
        d.select_unique()
        self.assertEqual(checks(),[True,True,True,True,False,False])

    def test_exact_archive_duplicates_require_all_selected_and_same_count(self):
        plan=self.plan([replace(self.q,remarks='eQSL.R')],[{},{}])
        def verify(records):
            with patch('eqsl_actions.download',return_value=adi(records)):
                return verify_archive(self.repo,plan,'secret','',lambda:False)[2]
        self.assertEqual(verify([{},{}]),{1,2})
        for reply in ([{}],[{},{},{}],[{},dict(RST_SENT='-11')]):
            self.assertFalse(verify(reply))
        plan.entries[0].archive_selected=False
        self.assertFalse(verify([{},{}]))

    def test_reply_also_resolves_other_cards_for_same_log_line(self):
        self.plan(records=[{},{},dict(CALL='JA1CCC')])
        d=self.dialog()
        d.table.item(0,3).setCheckState(Qt.Checked)
        with patch('eqsl_actions.upload_one',return_value=('ok','成功')) as post:
            d._start('reply')
            self.wait(d)
            post.assert_called_once()
        self.assertEqual([e.archive_selected for e in d.plan.entries],[True,True,False])
        self.assertFalse(d.reply_button.isEnabled())

    def test_local_apply_does_not_post(self):
        self.plan([replace(self.q,remarks='eQSL')])
        d=self.dialog()
        with patch('eqsl_actions.upload_one') as post,patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
            d.apply_receipts()
            post.assert_not_called()
        self.assertIn('更新 1',d.status.text())
        raw=self.repo.open(self.path).log.lines[0].raw.strip()
        self.assertIn(raw,d.findChild(QPlainTextEdit).toPlainText())


    def test_transport_without_network(self):
        import io
        from http.client import HTTPSConnection
        from email.parser import BytesParser
        from email.policy import default
        from unittest.mock import Mock
        from urllib.request import ProxyHandler
        sock=Mock()
        body=b'<!-- Reply form eQSL.cc ADIF Real-time Interface --><br>Result: 1 out of 1 records added<br>'
        response=b'HTTP/1.1 200 OK\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body
        sock.makefile.return_value=io.BytesIO(response)
        def connected(c):
            c.sock=sock
        with patch.object(ProxyHandler,'__init__',return_value=None),patch.object(HTTPSConnection,'connect',connected):
            state,note=upload_one('JX1XXX','secret',b'<EOH><EOR>')
            self.assertEqual(state,'ok',note)
            request=b''.join(c.args[0] for c in sock.sendall.call_args_list)
            self.assertTrue(request.startswith(b'POST /qslcard/ImportADIF.cfm HTTP/1.1'))
            msg=BytesParser(policy=default).parsebytes(request.split(b'\r\n',1)[1])
            fields={p.get_param('name',header='Content-Disposition'):p.get_payload(decode=True) for p in msg.iter_parts()}
            self.assertEqual(fields,{'EQSL_USER':b'JX1XXX','EQSL_PSWD':b'secret','Filename':b'<EOH><EOR>'})
            sock.makefile.return_value=io.BytesIO(b'')
            state,note=upload_one('JX1XXX','secret',b'<EOH><EOR>')
            self.assertEqual(state,'unknown')
            self.assertIn('送信後の応答待ち',note)
            sock.makefile.return_value=io.BytesIO(response[:-2])
            state,note=upload_one('JX1XXX','secret',b'<EOH><EOR>')
            self.assertEqual(state,'unknown')
            self.assertIn('途中',note)

    def test_dns_failure_stops_before_send(self):
        import socket
        from eqsl_actions import guard_path
        plan=self.plan()
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        with patch('http.client.HTTPSConnection.connect',side_effect=socket.gaierror(11001,'secret')):
            summary,path=self.send(plan)
        self.assertIn('未送信 1',summary)
        text=path.read_text(encoding='utf-8-sig')
        self.assertIn('DNS',text)
        self.assertNotIn('secret',text)
        self.assertFalse(guard_path(self.repo.root/'reports',e.reply_hit).exists())

    def test_outbox_confirmation_without_second_post(self):
        plan=self.plan()
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        with patch('eqsl_actions.upload_one',return_value=('unknown','不明')) as post:
            self.send(plan)
            d=self.dialog()
            self.assertTrue(d.outbox_button.isEnabled())
            page=b'Your ADIF log file has been built <a href="/out.adi">ADIF</a>'
            data=adi([dict(TIME_ON='153100',RST_SENT='-12')],program='eQSL.cc DownloadADIF').replace(b'Received eQSLs for',b'For')
            with patch('eqsl_client._get',side_effect=[(page,ENDPOINT),(data,ENDPOINT)]) as req:
                d.outbox_button.click()
                self.wait(d)
                url=req.call_args_list[0].args[0]
                self.assertIn('DownloadADIF.cfm',url)
                self.assertIn('LimitDateLo=12%2F13%2F2026',url)
            self.assertEqual(d.table.item(0,1).text(),'OutBox確認済',d.status.text())
            self.assertEqual(self.repo.open(self.path).log.records[0][1],self.q)
            self.assertIsNone(d.table.item(0,3))
            d.table.item(0,0).setCheckState(Qt.Checked)
            with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
                d.apply_receipts()
            self.assertIn('eQSL.R',self.repo.open(self.path).log.records[0][1].remarks)
            post.assert_called_once()

    def test_r5_hold_only_release_after_explicit_check(self):
        from eqsl_actions import guard_path
        plan=self.plan()
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        with patch('eqsl_actions.upload_one',return_value=('unknown','通信または応答読込エラー')) as post:
            _,path=self.send(plan)
            data=path.read_text(encoding='utf-8-sig').replace('[成否不明：','[')
            path.write_text(data,encoding='utf-8-sig')
            marker=guard_path(path.parent,e.reply_hit)
            d=self.dialog()
            with patch('eqsl_actions.download_outbox',return_value=None):
                d.outbox_button.click()
                self.wait(d)
            btn=next(b for b in d.findChildren(QPushButton) if b.text()=='未送信を確認・保留解除')
            with patch.object(QMessageBox,'question',return_value=QMessageBox.No):
                btn.click()
            self.assertTrue(marker.exists())
            with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
                btn.click()
            self.assertFalse(marker.exists())
            self.assertFalse(d.reply_button.isEnabled())
            self.assertEqual(d.table.item(0,3).checkState(),Qt.Unchecked)
            post.assert_called_once()

    def test_adif_fallback_is_not_a_reply(self):
        from eqsl_actions import save_reply_adif
        from adif_import import read_adi
        plan=self.plan([self.q,replace(self.q,call='JA1BBB')],[{},dict(CALL='JA1BBB')])
        for e in plan.entries:
            e.reply_hit=e.candidates[0]
        before=self.path.read_bytes()
        with patch('eqsl_actions.upload_one') as upload:
            data=save_reply_adif(self.repo,plan,'Soka').read_bytes()
            upload.assert_not_called()
        self.assertEqual([r['CALL'] for r in read_adi(data)],['JA1AAA','JA1BBB'])
        self.assertNotIn(b'EQSL_PSWD',data)
        self.assertEqual(before,self.path.read_bytes())


    def card_bytes(self):
        from PySide6.QtGui import QImage
        from PySide6.QtCore import QBuffer,QIODevice
        image=QImage(360,220,QImage.Format_RGB32)
        image.fill(Qt.blue)
        buf=QBuffer()
        buf.open(QIODevice.WriteOnly)
        self.assertTrue(image.save(buf,'PNG'))
        return bytes(buf.data())

    def test_graphic_selection_and_positive_archive(self):
        from PySide6.QtWidgets import QTabWidget
        from urllib.parse import parse_qs
        self.plan(records=[dict(CALL='JA1BBB'),dict(CALL='JA1CCC')])
        before=self.path.read_bytes()
        d=self.dialog()
        d.table.item(0,2).setCheckState(Qt.Checked)
        with patch('eqsl_display.build_opener') as op, \
             patch('eqsl_display.download',return_value=self.src.read_bytes()), \
             patch('eqsl_display._get',return_value=(self.card_bytes(),'')), \
             patch('eqsl_actions.download',return_value=adi([dict(CALL='JA1BBB')])), \
             patch('eqsl_actions.upload_one') as send:
            resp=op.return_value.open.return_value.__enter__.return_value
            resp.status=200
            resp.read.return_value=b'<!-- comment --><IMG SRC="/qslcard/temp/card.png">'
            d.archive_button.click()
            self.wait(d)
            op.return_value.open.assert_called_once()
            req=op.return_value.open.call_args.args[0]
            self.assertNotIn('secret',req.full_url)
            params=parse_qs(req.data.decode())
            self.assertEqual(params['QSOHour'],['15'])
            self.assertEqual(params['QSOMinute'],['30'])
            self.assertEqual(params['CallsignFrom'],['JA1BBB'])
            send.assert_not_called()
        self.assertEqual([e.archive_verified for e in d.plan.entries],[True,False],d.status.text())
        self.assertEqual(d.findChild(QTabWidget).count(),2)
        self.assertEqual(before,self.path.read_bytes())

    def test_image_not_proof_of_archive_and_cached(self):
        from eqsl_display import display_cards
        plan=self.plan()
        plan.entries[0].archive_selected=True
        with patch('eqsl_display.retrieve',return_value=self.card_bytes()) as get, \
             patch('eqsl_display.download',return_value=self.src.read_bytes()), \
             patch('eqsl_actions.download',return_value=adi([])):
            for _ in range(2):
                summary,path,verified=display_cards(self.repo,plan,'secret','',lambda:False,lambda *a:None,lambda *a:None)
                self.assertFalse(verified)
                self.assertIn('未確認 1',summary)
                self.assertNotIn('secret',path.read_text(encoding='utf-8-sig'))
            get.assert_called_once()

    def test_ambiguous_graphic_skip_and_cross_host_redaction(self):
        from eqsl_display import display_cards,retrieve
        plan=self.plan()
        e=plan.entries[0]
        e.archive_selected=True
        with patch('eqsl_display.retrieve') as get, \
             patch('eqsl_display.download',return_value=adi([{},dict(TIME_ON='153500')])), \
             patch('eqsl_actions.download',return_value=adi([])):
            summary,path,verified=display_cards(self.repo,plan,'secret','',lambda:False,lambda *a:None,lambda *a:None)
            self.assertFalse(verified)
            get.assert_not_called()
        with patch('eqsl_display.build_opener') as op,patch('eqsl_display._get') as image:
            resp=op.return_value.open.return_value.__enter__.return_value
            resp.status=200
            for payload in (b'<img src="https://example.org/card?secret">',b'Error: secret',b'<!-- Warning: Processor Overload - Throttling invoked -->'):
                resp.read.return_value=payload
                with self.assertRaises(StorageError) as ctx:
                    retrieve(plan.own,'secret',e,lambda:False)
                self.assertNotIn('secret',str(ctx.exception))
            image.assert_not_called()


    def test_first_unknown_followed_by_46_unsent(self):
        qs=[replace(self.q,call=f'JA1X{i:02d}') for i in range(47)]
        self.plan(qs,[{'CALL':q.call} for q in qs])
        d=self.dialog()
        for entry in d.plan.entries:
            entry.reply_hit=entry.candidates[0]
        before=self.path.read_bytes()
        with patch('eqsl_actions.upload_one',return_value=('unknown','応答待ち')) as post:
            d._start('reply')
            self.wait(d)
            post.assert_called_once()
        self.assertIn('成否不明 1 ／ 未送信 46',d.status.text())
        self.assertFalse(any(e.archive_selected for e in d.plan.entries))
        self.assertEqual(d.table.item(0,1).text(),'送信結果未確認')
        self.assertEqual(len(preview_replies(d.plan,'')),46)
        self.assertEqual(before,self.path.read_bytes())

    def test_outbox_wrong_owner_or_nearby_qso_never_releases_marker(self):
        from eqsl_actions import check_outbox,guard_path
        plan=self.plan()
        e=plan.entries[0]
        e.reply_hit=e.candidates[0]
        with patch('eqsl_actions.upload_one',return_value=('unknown','切断')):
            self.send(plan)
        data=adi([dict(TIME_ON='153200')],program='eQSL.cc DownloadADIF').replace(b'Received eQSLs for',b'For')
        args=(self.repo,plan,'secret','',lambda:False,e.reply_hit)
        with patch('eqsl_actions.download_outbox',return_value=data):
            self.assertEqual(check_outbox(*args)[0],'review')
        with patch('eqsl_actions.download_outbox',return_value=data.replace(b'JX1XXX',b'JX1XXX/1')):
            with self.assertRaises(StorageError):
                check_outbox(*args)
        self.assertTrue(guard_path(self.repo.root/'reports',e.reply_hit).exists())

