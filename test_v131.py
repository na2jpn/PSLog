"""Regression checks for the dedicated party tab, DV logging and 2027 editions."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import tempfile
import unittest
from PySide6.QtCore import QTimer, QEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton
from adif_import import convert, read_adi, read_adx
from contest_rules import score
from exporting import prepare
from main import Window
from model import QSO, default_rst
from search import Criteria, search
from session_state import contest_session, contest_suffix, restore
from storage import Repository, save_settings
from test_regional_2026 import context, sample
from test_v126 import ROOT, annual_export, rule
import nyp
import rule_pack


def example(r,c):
    ctx=context(r,c)
    if r['id']=='all_kushiro':
        rows=sample(r,c)
    else:
        ctx['flags'].update(dict.fromkeys(r['event']['mode_confirmations'].values(),True))
        rows=[dict(date='2027-02-11',time=f'10:0{i}',band=band,
                   mode='CW' if c['id'].startswith('A') else 'D-STAR',
                   call='JA1AA'+chr(65+i),sent='1321',exchange='100116')
              for i,band in enumerate(c['bands'][:c['min_bands']])]
    for row in rows:
        rst='599' if row['mode']=='CW' else '59'
        row.update(own='JH1HST',rst_sent=rst,rst_received=rst)
    return ctx,rows


class AnnualRules(unittest.TestCase):
    def test_all_departments_and_installer_data(self):
        count=0
        for ident,size in [('kanto_uhf',13),('all_kushiro',16)]:
            r=rule(ident)
            _,items=rule_pack.read_archive(ROOT/f'distribution/rules/pslog_131_{ident}_2027_r1.zip')
            self.assertEqual(items[0][2],(ROOT/f'config/rules/{ident}_2027.txt').read_bytes())
            self.assertEqual(len(r['event']['categories']),size)
            for c in r['event']['categories']:
                with self.subTest(ident=ident,category=c['id']),tempfile.TemporaryDirectory() as tmp:
                    ctx,rows=example(r,c)
                    result=score(r,rows,ctx)
                    self.assertIsNotNone(result.total,result.problems)
                    for output in annual_export(tmp,r,c,ctx,rows):
                        preview=output.preview()
                        self.assertIn('<CONTESTNAME>'+r['name']+'</CONTESTNAME>',preview)
                        if c['id']=='YM':self.assertIn('<COMMENTS>運用者年齢: 18歳</COMMENTS>',preview)
                        if rows[0]['mode']=='D-STAR':self.assertIn(' DV JA1AAA 59 1321 59 100116 ',preview)
                        count+=1
        self.assertEqual(count,42)

    def test_kanto(self):
        r=rule('kanto_uhf')
        def attempt(code):
            return example(r,next(c for c in r['event']['categories'] if c['id']==code))
        ctx,rows=attempt('BM')
        first=rows[0]
        dup=dict(first,mode='FM',time='10:05',exchange='16001')
        result=score(r,rows+[dup],ctx)
        self.assertEqual((result.points,result.multi1,result.total),(2,2,4),result.problems)
        self.assertIsNone(score(r,[first],ctx).total)
        ctx,[row]=attempt('B430')
        self.assertEqual(score(r,[dict(row,mode='DSTAR')],ctx).total,1)
        self.assertEqual(score(r,[dict(row,time='08:59')],ctx).points,0)
        self.assertEqual(score(r,[dict(row,time='15:01')],ctx).points,0)
        self.assertIsNone(score(r,[row],dict(ctx,station_type='club')).total)
        self.assertIsNone(score(r,[dict(row,exchange='999999')],ctx).total)
        self.assertIsNone(score(r,[dict(row,mode='CW',rst_sent='599',rst_received='599')],ctx).total)
        ctx['flags'].pop(r['event']['mode_confirmations']['DV'])
        self.assertIsNone(score(r,[row],ctx).total)
        ctx,[row]=attempt('YM')
        self.assertIsNone(score(r,[row],dict(ctx,age=19)).total)
        ctx,[row]=attempt('A10G')
        self.assertEqual(score(r,[dict(row,band='10000')],ctx).total,1)

    def test_kushiro_years(self):
        r=rule('all_kushiro')
        self.assertEqual(r['event']['windows'][0]['start'],'2027-06-06 09:00')
        self.assertNotEqual(r['event']['windows'],rule('all_kushiro',2026)['event']['windows'])


class PartyAndVoice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_dv_search_and_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo=Repository(tmp)
            path=repo.path_for('JH1HST','','2027-01-03')
            modes=['D-STAR','DSTAR']
            for i,mode in enumerate(modes):
                self.assertEqual(default_rst(mode),'59')
                repo.open(path).append(QSO('2027-01-03',f'09:0{i}','430',mode,'JA1AAA','59','59','Japan','Japan','TARO',''))
            for mode in modes:
                self.assertEqual(len(search(repo,Criteria('JH1HST',mode=mode)).hits),2)
                self.assertEqual(nyp.category(nyp.key('JA1AAA','2027-01-03','430',mode)[3]),'電話')
            for fmt,read in [('adi',read_adi),('adx',read_adx)]:
                data=prepare(repo,[path],fmt).data
                self.assertEqual([(f['MODE'],f['SUBMODE']) for f in read(data)],[('DIGITALVOICE','DSTAR')]*2)
                log,_=convert(data,fmt,'JH1HST')
                self.assertEqual([q.mode for _,q in log.records],modes)

    def test_old_sessions_and_recent(self):
        for name in ['NYP','NYP2027']:
            old=dict(contest_session(name,'202701','JH1HST'),type='contest',own_exchange='TANA',number_increment=True)
            others=[contest_session('TEST'+str(n),'202701','JH1HST') for n in range(6)]
            tabs,index,recent=restore(dict(workspace_sessions=others+[old],active_workspace_id=old['id'],recent_workspace_sessions=[dict(old,id='closed')]))
            self.assertEqual(index,6)
            for session in [tabs[index],recent[0]]:
                self.assertEqual(session['type'],'nyp')
                self.assertEqual(session['own_exchange'],'TANA')
                self.assertFalse(session['number_increment'])
                self.assertEqual(contest_suffix(session['contest_name'],session['event_ym']),name+'202701')
        self.assertEqual(contest_session('NYP','202601')['type'],'contest')

    def dispose_window(self,w):
        # Finish native widget disposal while the temporary repository still exists.
        w.close()
        w.deleteLater()
        self.app.sendPostedEvents(w,QEvent.Type.DeferredDelete)

    def test_independent_dialog_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_settings(tmp,dict(own='JH1HST',band='430',mode='D-STAR',my_qth='Soka Saitama Japan'))
            w=Window(tmp)
            try:
                for widget in [w.fields['mode'],w.e_mode,w.c_mode,w.rollcall.mode]:
                    self.assertGreaterEqual(widget.findText('D-STAR'),0)
                labels=[]
                def cancel():
                    dialog=self.app.activeModalWidget()
                    labels.extend(b.text() for b in dialog.findChildren(QPushButton))
                    dialog.reject()
                QTimer.singleShot(0,cancel)
                w._add_contest_workspace()
                self.assertFalse(any('NYP' in s for s in labels))
                QTimer.singleShot(0,cancel)
                w._add_nyp_workspace()
                self.assertEqual(len(w.workspace_sessions),1)
                def accept():
                    dialog=self.app.activeModalWidget()
                    dialog.findChildren(QLineEdit)[1].setText('Tana')
                    dialog.accept()
                QTimer.singleShot(0,accept)
                w._add_nyp_workspace()
                self.assertEqual(w._active_workspace()['type'],'nyp')
                self.assertTrue(w.c_name.isReadOnly())
                self.assertEqual(w.c_my_qth.text(),'Soka Saitama Japan')
                self.assertEqual(w.c_sent.text(),'59')
                self.assertEqual(w.c_own_exchange.text(),'TANA')
                w._open_nyp(contest_session('NYP','202701','JH1HST'))
                self.assertEqual(len(w.workspace_sessions),2)
            finally:self.dispose_window(w)
            w=Window(tmp)
            try:
                self.assertEqual(w._active_workspace()['type'],'nyp')
                self.assertEqual(w.station,('JH1HST','NYP202701'))
                self.assertEqual(w.c_own_exchange.text(),'TANA')
            finally:self.dispose_window(w)
