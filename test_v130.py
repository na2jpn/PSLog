"""1.30 acceptance tests use disposable repositories and a mocked rig only."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from model import QSO, JST
from storage import Repository, save_settings, ExternalChange
from search import Criteria, search
from main import Window
from my_qth import collect, apply_selected, complete, incomplete
from my_qth_ui import MyQthDialog
from import_ui import ImportDialog
from search_ui import SearchDialog
from test_adif_import import adi, BASE
from test_v126 import rule, annual_export, ROOT, score, rule_pack
from test_remaining9 import setup
from session_state import rollcall_session

HOME = 'Soka Saitama Japan'
OWN = 'JH1HST'


class Features130(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.repo = Repository(self.root)

    def put(self, place, call='JA1AAA', own=OWN, suffix=''):
        q = QSO('2026-12-29','01:00','7','CW',call,'599','579','Japan',place,'memo','1321')
        p = self.repo.path_for(own,suffix,q.date)
        self.repo.open(p).append(q)
        return p

    def test_completion_examples(self):
        for loc in ['','Japan','PM95','Japan PM95','PM95 Japan','pm95XX','PM95xx Japan','PM95ab12']:
            self.assertTrue(incomplete(loc))
            self.assertFalse(incomplete(complete(loc, HOME)))
        self.assertEqual(complete('Japan PM95', 'PM95 '+HOME),'PM95 '+HOME)
        self.assertEqual(complete('PM95XX', 'PM95 '+HOME),'PM95XX '+HOME)
        with self.assertRaises(ValueError):
            complete('PM95','PM85 Osaka Japan')
        for loc in [HOME, 'Yokohama Japan', 'France','PM95 Tokyo Japan']:
            self.assertEqual(complete(loc, HOME),loc)

    def test_adi_preview_change_and_commit(self):
        from importing import commit
        data = b''.join(adi(**(BASE|dict(STATION_CALLSIGN=OWN, CALL=f'JA1A{i}', **extras)))
                        for i,extras in enumerate([{},dict(MY_GRIDSQUARE='PM95'),
                            dict(MY_CITY='Japan',MY_GRIDSQUARE='PM95XX'),dict(MY_CITY='Osaka')]))
        src = self.root/'test.adi'
        src.write_bytes(data)
        d = ImportDialog(self.repo,OWN,my_qth=HOME)
        self.addCleanup(d.close)
        d.source.setText(str(src))
        self.assertFalse(d.my_qth.isHidden())
        d.preview()
        self.assertEqual([q.my_qth for _,q in d.plan.log.records],
                         [HOME,'PM95 '+HOME,'PM95XX '+HOME,'Osaka'])
        d.my_qth.clear()
        self.assertIsNone(d.plan)
        d.preview()
        self.assertEqual(d.plan.log.records[1][1].my_qth,'PM95')
        d.my_qth.setText(HOME)
        d.preview()
        _,files=commit(self.repo,d.plan,conversions_confirmed=True)
        self.assertEqual(self.repo.open(files[0]).log.records[1][1].my_qth,'PM95 '+HOME)
        self.assertEqual(src.read_bytes(),data)
        d.source.setText('sample.csv')
        self.assertTrue(d.my_qth.isHidden())

    def test_selective_batch_zero_and_backups(self):
        a = self.put('Japan PM95')
        self.put('Tokyo Japan','JA1BBB')
        b = self.put('','JA1CCC',suffix='NYP202701')
        mobile = self.put('Japan','JA1DDD',OWN+'/1')
        before = {p:p.read_bytes() for p in (a,b,mobile)}
        d = MyQthDialog(self.repo,OWN,HOME)
        self.addCleanup(d.close)
        self.assertEqual(len(d.model.hits),2)
        self.assertFalse(d.next_button.isEnabled())
        d.model.setData(d.model.index(0,0),Qt.CheckState.Checked,Qt.ItemDataRole.CheckStateRole)
        self.assertTrue(d.next_button.isEnabled())
        with patch('my_qth_ui.QInputDialog.getText',return_value=(HOME,True)):
            d.proceed()
            self.assertEqual(len(d.model.hits),1)
            self.assertFalse(d.model.checked)
            d.model.set_all(True)
            d.proceed()
        self.assertFalse(d.model.hits)
        self.assertEqual(before[mobile],mobile.read_bytes())
        self.assertEqual(a.read_bytes(),before[a].replace(b'Japan PM95',b'PM95 '+HOME.encode()))
        for p in [a,b]:
            self.assertIn(before[p],[backup.read_bytes() for backup in self.repo.backups(p)])
        self.assertEqual(len(collect(self.repo,OWN+'/1')),1)

    def test_conflict_no_partial_update(self):
        a = self.put('')
        b = self.put('PM95',suffix='TEST')
        rows = collect(self.repo,OWN)
        before = a.read_bytes()
        b.write_bytes(b.read_bytes()+b'\r\n')
        with self.assertRaises(ExternalChange):
            apply_selected(self.repo,rows,HOME)
        self.assertEqual(a.read_bytes(),before)

    def test_search_highlights(self):
        path = self.put('Japan')
        path.write_bytes(path.read_bytes()+b'bad row\r\n')
        d=SearchDialog(self.repo,OWN)
        self.addCleanup(d.close)
        d.run_search()
        self.assertIn('#b3261e">要確認1件',d.status.text())
        self.assertIn('#186438">対象1ファイル',d.status.text())
        self.assertIn('#1757a5">1件',d.status.text())
        d.model.set_all(False)
        self.assertIn('チェック済み 0件',d.status.text())

    def window(self):
        w=Window(self.root)
        self.addCleanup(w.close)
        return w

    def test_manual_connect_only(self):
        from settings_ui import SettingsDialog
        save_settings(self.root,dict(own=OWN,radio_enabled=True,radio_model='IC-7300',radio_port='COM8'))
        with patch('main.RadioManager.configure') as start:
            w=self.window()
            w.apply_preferences({'keep_band':True})
            start.assert_not_called()
            self.assertEqual(w.settings['radio_port'],'COM8')
            w.radio_connection_button.click()
            start.assert_called_once()
            start.reset_mock()
            d=SettingsDialog(w.current_settings(),w.apply_preferences,w,repo=w.repo,initial_tab='無線機設定')
            self.addCleanup(d.close)
            d._toggle_radio_connection()
            start.assert_called_once()

    def test_rollcall_keys_qth_search_and_restore(self):
        from PySide6.QtWidgets import QLineEdit
        save_settings(self.root,dict(own=OWN,my_qth=HOME))
        w=Window(self.root)
        w.show()
        session=rollcall_session(OWN,'20261229','朝','430','FM',HOME)
        w._open_rollcall(session)
        self.app.processEvents()
        page=w.rollcall
        table=page.table
        def key_target():
            return next((field for field in table.viewport().findChildren(QLineEdit) if field.isVisible()), table)
        def type_keys(value):
            for ch in value:
                QTest.keyClicks(key_target(),ch)
            self.app.processEvents()
        def enter():
            QTest.keyClick(key_target(),Qt.Key.Key_Return)
            self.app.processEvents()
        type_keys('JA1')
        QTest.keyClick(key_target(),Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(page.records)
        self.assertEqual(table.item(0,1).text(),'')
        with patch('rollcall_ui.now_jst',return_value=datetime(2026,12,29,20,0,tzinfo=JST)):
            type_keys('ja1aaa')
            self.assertIsInstance(key_target(),QLineEdit)
            self.assertEqual(table.item(0,2).text(),'20:00')
        enter()
        self.assertEqual((table.currentRow(),table.currentColumn()),(1,0))
        page.mode.setCurrentText('CW')
        with patch('rollcall_ui.now_jst',return_value=datetime(2026,12,29,20,1,tzinfo=JST)):
            type_keys('ja2bbb/2')
            enter()
        self.assertEqual(table.rowCount(),3)
        self.assertEqual(table.item(0,3).text(),'59')
        self.assertEqual(table.item(1,4).text(),'599')
        table.setCurrentCell(0,5)
        type_keys('1321')
        enter()
        type_keys('13008')
        enter()
        self.assertEqual(table.item(0,6).text(),HOME)
        self.assertEqual(table.item(1,6).text(),'Hikigun Saitama Japan')
        table.setCurrentCell(0,0)
        type_keys('ja1aac')
        enter()
        self.assertEqual(table.item(0,2).text(),'20:00')
        self.assertEqual(table.item(0,0).text(),'JA1AAC')
        path=w.repo.path_for(OWN,'RC-20261229-朝','2026-12-29')
        self.assertTrue(path.exists())
        self.assertFalse(w.repo.path_for(OWN,'','2026-12-29').exists())
        hits=search(w.repo,Criteria(OWN,call='JA2BBB/2')).hits
        self.assertEqual(len(hits),1)
        self.assertEqual(hits[0].qso.my_qth,HOME)
        w._close_workspace(1)
        w._reopen_recent_workspace(0)
        self.assertEqual(len(w.rollcall.records),2)
        w.close()
        other=self.window()
        self.assertEqual(other._active_workspace()['type'],'rollcall')
        self.assertEqual(other.rollcall.mode.currentText(),'CW')
        self.assertEqual(len(other.rollcall.records),2)

    def test_rollcall_manual_address_conflict_and_separate_sessions(self):
        save_settings(self.root,dict(own=OWN))
        w=self.window()
        w._open_rollcall(rollcall_session(OWN,'20261229','A'))
        p=w.rollcall
        p.table.item(0,0).setText('JA1AAA')
        p.table.item(0,6).setText('Manual Japan')
        p.table.item(0,5).setText('1321')
        self.assertEqual(p.records[0][2].his_qth,'Manual Japan')
        path=p.records[0][0].path
        raw=path.read_bytes()+b'\r\n'
        path.write_bytes(raw)
        p.table.item(0,7).setText('Conflict')
        self.assertTrue(p.failed)
        self.assertEqual(raw,path.read_bytes())
        w._open_rollcall(rollcall_session(OWN,'20261229','B'))
        self.assertFalse(p.records)
        w._open_rollcall(rollcall_session(OWN,'20261229','A'))
        self.assertEqual(len(p.records),1)
        self.assertEqual(len(w.workspace_sessions),3)

    def test_saitama_all_categories_and_outputs(self):
        r=rule('all_saitama')
        self.assertEqual(len(r['event']['categories']),28)
        for category in r['event']['categories']:
            with self.subTest(category=category['id']), tempfile.TemporaryDirectory() as tmp:
                ctx,v=setup(r,category)
                v.update(date='2027-01-11')
                outputs=annual_export(tmp,r,category,ctx,[v])
                self.assertEqual(len(outputs),3)
                for output,version in zip(outputs,['R1.0','R2.0','R2.1']):
                    self.assertIn(version,output.preview())
                    self.assertIn('<TOTALSCORE>3</TOTALSCORE>',output.preview())

    def test_saitama_pack_time_dupes(self):
        r=rule('all_saitama')
        _, items=rule_pack.read_archive(ROOT/'distribution/rules/pslog_130_all_saitama_2027_r1.zip')
        self.assertEqual(items[0][2],(ROOT/'config/rules/all_saitama_2027.txt').read_bytes())
        db=json.loads((ROOT/'config/db/contest/all_saitama_2027.json').read_text(encoding='utf-8'))
        self.assertEqual([len(db['inside']),len(db['outside'])],[72,60])
        source=ROOT/'docs/contest-research/sources'/db['source']
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),db['sha256'])
        ctx,v=setup(r,r['event']['categories'][0])
        v.update(date='2027-01-11')
        rows=[v,dict(v,remote_mode='SSB'),dict(v,mode='FM'),dict(v,call='JA2AAA',exchange='20'),
              dict(v,call='JA2AAA',exchange='20',mode='SSB')]
        s=score(r,rows,ctx)
        self.assertEqual((s.points,s.multi1,s.total),(8,2,16))
        for time,expected in [('08:59',0),('09:00',3),('14:59',3),('15:00',0)]:
            self.assertEqual(score(r,[dict(v,time=time)],ctx).points,expected)
