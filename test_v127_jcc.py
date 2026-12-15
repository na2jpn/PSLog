"""JCC/JCG preview, local edits and offline MIC workflow."""
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from jccjcg_batch import MODE_RMKS_TO_BOTH, MODE_MISMATCH, MODE_MIC
from jccjcg_batch_ui import JccJcgBatchDialog
from his_qth_batch import collect
from model import QSO
from storage import Repository


class BatchPreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo=Repository(Path(tmp.name))
        self.path=self.repo.path_for('JH1HST','', '2026-12-01')
        self.q=QSO('2026-12-01','12:00','7','CW','JA1AAA','599','599','Japan','','','')

    def open(self,mode,*qsos):
        for q in qsos:self.repo.open(self.path).append(q)
        d=self.d=JccJcgBatchDialog(self.repo,'JH1HST')
        self.addCleanup(self.dispose)
        d._check_logs(True)
        d.mode_buttons[mode].click()
        return d

    def dispose(self):
        if self.d.thread:
            self.d.thread.requestInterruption()
            self.d.thread.wait(20000)
            self.app.processEvents()
        self.d.reject()
        self.d.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)

    def value(self,header,row=0):
        t=self.d.table
        return next(t.item(row,i).text() for i in range(t.columnCount()) if t.horizontalHeaderItem(i).text()==header)

    def save(self):
        d=self.d
        d.next()
        self.assertEqual(d.page,2,d.status.text())
        self.assertFalse(d.run_button.isEnabled())
        d.confirmed.click()
        with patch.object(QMessageBox,'information'):d.run()
        self.assertTrue(d.saved,d.status.text())
        return [q for _,q in self.repo.open(self.path).log.records]

    def test_serial_preview_and_unchecked_record_unchanged(self):
        first=replace(self.q,remarks='13001 <<RMKS2>> ST001')
        second=replace(self.q,time='12:01',remarks='1321 hQSL.R <<RMKS2>> ST002')
        d=self.open(MODE_RMKS_TO_BOTH,first,second)
        d.next()
        self.assertEqual(self.value('RMKS'),'13001')
        self.assertEqual(self.value('RMKS2'),'ST001')
        self.assertIn('Irumagun',self.value('HIS QTH（変更後）'))
        self.assertEqual(self.value('JCC/JCG（変更後）',1),'1321')
        d.target_checks[0].click()
        self.assertEqual(self.save(),[first,replace(second,his_qth='Soka Saitama Japan',code='1321')])

    def test_change_choice_refreshes_both_previews(self):
        d=self.open(MODE_MISMATCH,replace(self.q,code='100107',his_qth='Soka Saitama Japan'))
        d.next()
        self.assertEqual(self.value('HIS QTH（変更後）'),'選択待ち')
        d.choice_buttons[0]['his_qth'].click()
        self.assertEqual(self.value('JCC/JCG（変更後）'),'1321')
        d.choice_buttons[0]['jccjcg'].click()
        self.assertEqual(self.value('JCC/JCG（変更後）'),'100107')
        self.assertIn('Sumida',self.value('HIS QTH（変更後）'))

    def lookup(self,*addresses):
        payload={'musen':[{'listInfo':{'name':self.q.call,'tdfkCd':address,'licenseDate':f'202{i}-04-01'}} for i,address in enumerate(addresses)]}
        with patch('his_qth_batch.request_bytes',return_value=json.dumps(payload).encode()) as fetch:
            self.d.next()
            deadline=time.monotonic()+5
            while self.d.thread and time.monotonic()<deadline:
                self.app.processEvents()
                time.sleep(.005)
            self.assertIsNone(self.d.thread)
            fetch.assert_called_once()
        self.assertEqual(self.d.page,1,self.d.status.text())

    def test_mic_inclusive_period_skip_portable_and_keep_conflict(self):
        earlier=replace(self.q,date='2026-11-30')
        portable=replace(self.q,call='JA1XXX/1')
        conflict=replace(self.q,code='100107')
        later=replace(self.q,date='2026-12-02')
        d=self.open(MODE_MIC,earlier,self.q,portable,conflict,later)
        d.start.setText('20261201')
        d.end.setText('202612011200')
        self.lookup('埼玉県草加市')
        self.assertEqual(len(d.target_checks),2)
        d._set_all_targets(True)
        self.assertFalse(d.target_checks[1].isEnabled())
        self.assertEqual(self.save(),[earlier,replace(self.q,his_qth='Soka Saitama Japan',code='1321'),portable,conflict,later])

    def test_mic_exclusive_and_cooldown(self):
        d=self.open(MODE_MIC,self.q)
        self.lookup('東京都府中市','埼玉県草加市')
        self.assertEqual(self.value('免許開始日'),'2021-04-01')
        d._set_all_targets(True)
        self.assertFalse(any(box.isChecked() for box in d.target_checks))
        a,b=d.target_checks
        a.click()
        self.assertFalse(b.isEnabled())
        a.click()
        b.click()
        self.assertEqual(d._selected()[0][0].after.code,'1007')
        d.back()
        self.assertFalse(d.next_button.isEnabled())
        d.mode_buttons[MODE_RMKS_TO_BOTH].click()
        self.assertTrue(d.next_button.isEnabled())

    def test_mic_recent_cap_applied_before_mobile_exclusion(self):
        self.open(MODE_MIC,self.q,replace(self.q,time='12:01',call='JA1AAA/P'))
        with patch('jccjcg_batch.DEFAULT_RECENT_LIMIT',1):
            self.assertFalse(collect(self.repo,[self.path],'JH1HST',period=('','')))
            self.assertEqual(len(collect(self.repo,[self.path],'JH1HST')),1)

    def test_cancel_in_flight_stops_before_next_lookup_without_writing(self):
        from threading import Event
        d=self.open(MODE_MIC,self.q,replace(self.q,time='12:01',call='JA1ZZZ'))
        before=self.path.read_bytes()
        started,release=Event(),Event()
        def respond(*args,**kwargs):
            started.set()
            release.wait(3)
            return b'{"musen":[]}'
        with patch('his_qth_batch.request_bytes',side_effect=respond) as fetch:
            d.next()
            self.assertTrue(started.wait(3))
            d.stop_button.click()
            release.set()
            self.assertTrue(d.thread.wait(3000))
            self.app.processEvents()
            fetch.assert_called_once()
        self.assertIsNone(d.thread)
        self.assertIn('中止',d.status.text())
        self.assertEqual(before,self.path.read_bytes())
