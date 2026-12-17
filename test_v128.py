"""Regression cases for PSLog 1.28. Temporary logs; no real accounts."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtCore import Qt
from storage import Repository, StorageError, save_settings
from model import QSO
from test_v127 import adi
import nyp
import eqsl_actions as actions
from eqsl_receipts import prepare
from qsl_batch import set_selected, commit
from activity_ui import ActivityDialog
from search import search, Criteria


class Regression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = Repository(work.name)
        self.src = self.repo.root/'in.adi'
        self.account = 'JX1XXX/1'
        self.base = 'JX1XXX'
        self.src.write_bytes(adi([{}], self.account))
        self.q = QSO('2026-12-14','00:31','7','FT8','JA1AAA','-12','+04','Japan','Japan','eQSL','')
        self.event = QSO('2027-01-02','09:00','144','FM','JA1AAA','59','59','Japan','Japan',
                         'TARO BURO <<RMKS2>> HIRO 144.21','')

    def append(self, own, q, suffix=''):
        path = self.repo.path_for(own,suffix,q.date)
        self.repo.open(path).append(q)
        return path

    def plan(self):
        return prepare(self.repo,self.src,self.account,include_base=True)

    def test_opt_in_exact_and_base_only(self):
        for own in (self.base,'JX1XXX/2','JX1XXX/P'):
            self.append(own,self.q)
        self.assertTrue(prepare(self.repo,self.src,self.account).entries[0].no_log)
        plan=self.plan()
        e=plan.entries[0]
        self.assertEqual([h.own for h in e.candidates],[self.base])
        self.assertFalse(e.auto_selectable())
        self.assertFalse(e.selected)
        self.append(self.account,self.q)
        set_selected(e,e.candidates[0],True)
        with self.assertRaises(StorageError):
            commit(self.repo,plan,self.repo.root/'reports')
        self.assertEqual([h.own for h in self.plan().entries[0].candidates],[self.account,self.base])
        with self.assertRaises(StorageError):
            prepare(self.repo,self.src,self.base,include_base=True)

    def test_different_station_confirm_and_archive(self):
        from eqsl_ui import EQSLDialog
        self.append(self.base,self.q)
        d=EQSLDialog(self.repo,self.account)
        self.addCleanup(d.close)
        d.include_base.setChecked(True)
        d.source.setText(str(self.src));d.preview()
        self.assertIn('移動表記違い',d.table.item(0,1).text())
        with patch.object(QMessageBox,'question',return_value=QMessageBox.No):
            d.table.item(0,0).setCheckState(Qt.Checked)
        self.assertFalse(d.plan.entries[0].selected)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
            d.table.item(0,0).setCheckState(Qt.Checked)
        commit(self.repo,d.plan,self.repo.root/'reports')
        d._reload_after_update()
        hit=d.plan.entries[0].selected[0]
        self.assertEqual(hit.qso.remarks,'eQSL.R')
        self.assertEqual(hit.own,self.base)
        self.assertTrue(d.plan.entries[0].archive_selected)
        with patch.object(actions,'download',return_value=self.src.read_bytes()) as fetch:
            actions.verify_archive(self.repo,d.plan,'fake','',lambda:False)
            self.assertEqual(fetch.call_args.args[0],self.account)
        d.own.setCurrentText(self.base)
        self.assertIsNone(d.plan);self.assertFalse(d.include_base.isChecked())

    def test_sender_guard_and_adif(self):
        path=self.append(self.base,replace(self.q,remarks='BURO'))
        plan=self.plan();e=plan.entries[0];e.reply_hit=e.candidates[0]
        args=(self.repo,plan,'fake','',lambda:False,lambda *a:None)
        with patch.object(actions,'upload_one',return_value=('ok','OK')) as post:
            with self.assertRaises(StorageError):actions.send_replies(*args)
            post.assert_not_called()
            actions.send_replies(*args,account=self.base)
            self.assertEqual(post.call_args.args[0],self.base)
            self.assertIn(b'<STATION_CALLSIGN:6>JX1XXX<',post.call_args.args[2])
        self.assertIn('eQSL.R',self.repo.open(path).log.records[0][1].remarks)

    def test_multiple_accounts_do_not_send_together(self):
        self.src.write_bytes(adi([{},dict(CALL='JA1BBB')],self.account))
        self.append(self.base,replace(self.q,remarks=''))
        self.append(self.account,replace(self.q,call='JA1BBB',remarks=''))
        plan=self.plan()
        for e in plan.entries:e.reply_hit=e.candidates[0]
        with self.assertRaisesRegex(StorageError,'自局ごと'):actions.preview_replies(plan,'')

    def test_mic_multiple_licenses_and_absent_expiry(self):
        from internet_tools_ui import MicLookupDialog
        import his_qth_batch as mic
        def record(begin,end):
            return {'listInfo':{'name':'*** (JA1AAA)','tdfkCd':'埼玉県春日部市','licenseDate':begin},
                    'detailInfo':{'validTerms':end}}
        data={'musenInformation':{'totalCount':'3','lastUpdateDate':'2026-12-15'},
              'musen':[record('2021-12-14','2026-12-13'),record('2026-12-14','令和13年12月13日'),record('2024-01-01','')]}
        opts=mic.location_options(data,'JA1AAA',mic.load_locations(self.repo.root),all_licenses=True,today='2026-12-17')
        self.assertEqual([o['state'] for o in opts],['有効期間内','期限不明','期限切れ'])
        d=MicLookupDialog(self.repo);self.addCleanup(d.close)
        d.call.setText('JA1AAA');d.render(data)
        text=d.detail.toPlainText().split('取得したAPI')[0]
        self.assertIn('DB更新日：2026-12-15',text)
        self.assertIn('有効期限：未取得',text)
        self.assertEqual(text.count('JCC/JCG: 1314'),3)
        path=self.append(self.base,self.q)
        rows,_=mic.lookup_batch(self.repo,[path],self.base,lookup=lambda _:dict(musen=[record('2010-01-01','2014-12-31')]))
        self.assertFalse(rows[0].selected)

    def test_nyp_duplicate_boundaries_and_modes(self):
        e=nyp.entry(self.event)
        rows=[e,dict(e,mode='SSB'),dict(e,band='430'),dict(e,date='2027-01-03'),
              dict(e,date='2027-01-03',time='10:00',call='JA1AAA/1')]
        counts=nyp.Count(rows)
        self.assertEqual((len(counts.calls),len(counts.keys),counts.counts['電話']),(1,4,4))
        self.assertEqual(e['sent'],'HIRO');self.assertEqual(e['received'],'TARO')
        extra=nyp.Count([dict(e,time='08:59'),dict(e,date='2027-01-07',time='21:00',mode='FT8',rst_sent='-12',rst_received='+04'),
                         dict(e,date='2027-01-07',time='21:01'),dict(e,received='-'),dict(e,mode='DV'),
                         dict(e,mode='CW'),dict(e,mode='RTTY')])
        self.assertEqual(extra.counts,{'電話':1,'電信':1,'デジタル':2})
        self.assertEqual(len(extra.errors),3)
        with self.assertRaises(ValueError):counts.ensure()

    def test_nyp_submission_preserves_selection(self):
        for letter in 'ABCDEFGHIJKLMNOPQRSTU':
            path=self.append(self.base,replace(self.event,call='JA1AA'+letter),'NYP202701')
        self.append(self.base,replace(self.event,mode='FT8',sent='-12',received='+04'),'NYP202701')
        original=path.read_bytes()
        w=ActivityDialog(self.repo,self.base);self.addCleanup(w.close)
        w.extract()
        self.assertEqual(len(w.rows),22)
        self.assertEqual(w.kind.itemData(1),'nyp_activity')
        index=next(i for i,r in enumerate(w.rows) if r['call']=='JA1AAU')
        w.table.item(index,0).setCheckState(Qt.Unchecked)
        w.table.item(2,w.columns.index('sent')).setText('TANA')
        for k in ('name','address','signature'):w.info[k].setText('試験')
        w.info['email'].setText('test@example.com');w.info['power'].setText('5')
        w.oath.setChecked(True)
        data=w.output_data()[0].decode('cp932')
        self.assertIn('TANA',data);self.assertIn('-12 HIRO',data);self.assertNotIn('JA1AAU',data)
        self.assertIn('<CATEGORYCODE>30',data)
        w.kind.setCurrentIndex(1)
        self.assertEqual(len(w.selected()),21)
        report=w.output_data()[0].decode('cp932')
        self.assertIn('電話 20',report);self.assertIn('デジタル 1',report)
        self.assertNotIn('LOGSHEET',report)
        self.assertEqual(original,path.read_bytes())

    def test_live_nyp(self):
        from main import Window
        from session_state import contest_session
        session=contest_session('NYP','202701',self.base,'144','FM','Japan')
        save_settings(self.repo.root,dict(own=self.base,confirm_record=False,workspace_sessions=[session],active_workspace_id=session['id']))
        w=Window(self.repo.root);self.addCleanup(w.close)
        self.assertTrue(w.c_number_increment.isHidden())
        w.c_own_exchange.setText('HIRO');w.c_call.setText('JA1AAA');w.c_exchange.setText('TARO')
        w.c_date.setText('2027-01-02');w.c_time.setText('09:00')
        with patch.object(w,'_confirm_record_time',return_value='normal'),patch('main.QMessageBox.warning') as warning:
            w.contest_record()
            warning.assert_not_called()
        w.c_call.setText('JA1AAA/1')
        self.assertIn('100周年：重複',w.nyp_status.text())
        w.c_mode.setCurrentText('SSB')
        self.assertIn('100周年：新規',w.nyp_status.text())
        self.assertIn('NYP：交信済',w.nyp_status.text())
        self.assertEqual(w.c_own_exchange.text(),'HIRO')

    def test_export_panel(self):
        from export_ui import ExportDialog
        for i in range(7):self.append(self.base,replace(self.q,time=f'00:{i:02}'))
        hits=search(self.repo,Criteria(self.base)).hits[:6]
        d=ExportDialog(self.repo,self.base,hits=hits);self.addCleanup(d.close)
        self.assertTrue(d.logs.isHidden())
        self.assertIn('6件',d.source_note.text())
        self.assertFalse(d.start.isEnabled());self.assertTrue(d.format.isEnabled())
        d.next();d.next();self.assertEqual(len(d.plan.rows),6)
