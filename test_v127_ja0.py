"""ALL JA0 160 m, 19 Dec 2026. No contact with the organizer."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import unittest

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication,QEvent

from contest import select_logs, entries, sent_from_rmks2
from contest_rules import loads,score
from contest_event_ui import EventDialog
from contest_export import check_jarl_official_required,key,plan,save
from contest_ui import rule_number_candidates,sync_rule_exchange_fields
from contest_submission_import import parse_jarl,match_to_pslog
from model import QSO
from remarks_sections import compose
from storage import Repository

ROOT=Path(__file__).parent
RULE=ROOT/'config/rules/all_ja0_160m_2026.txt'


class Nagano(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo=Repository(self.temp.name)
        self.rule=loads(RULE.read_text(encoding='utf-8'))
        self.event=self.rule['event']
        self.ctx=dict(category='C18',power=50,station_type='individual',
                      flags={k:True for k in self.event['required_flags']},calendar_advisory=True)
        self.row=dict(own='JH1HST',call='JA0IXW',date='2026-12-19',time='21:00',band='1.9',mode='CW',
                      sent='001',exchange='009',rst_sent='599',rst_received='599')

    def evaluate(self,calls,own='JH1HST',**kwargs):
        return score(self.rule,[dict(self.row,own=own,call=v,sent=f'{i:03d}') for i,v in enumerate(calls,1)],dict(self.ctx,**kwargs))

    def test_outside(self):
        result=self.evaluate(['JA0IXW','JA0ABW','JF0JYR','JK2VOC/0','JA0MOQ/1','JH2COZ','JH5LUZ/6','JA0IXW'])
        self.assertEqual((result.points,result.multi1,result.total),(17,4,68))
        self.assertEqual([r['multiplier_values'] for r in result.rows],[['A_W'],['A_W'],['F_R'],['K_C'],['A_Q'],[],[],[]])
        zero=self.evaluate(['JH2COZ','JH1KRC'])
        self.assertEqual((zero.points,zero.multi1,zero.total),(2,0,0))

    def test_inside(self):
        for own in ('JA0ABC/1','JH1HST/0','7J0AAB','JH1HST'):
            result=self.evaluate(['JA0BJ','JA5FNX/0','JA5AA','JH2COZ'],own,ja0_operating_inside=own=='JH1HST')
            self.assertEqual((result.points,result.multi1,result.total),(8,3,24))
            self.assertEqual([r['multiplier_values'][0] for r in result.rows],['JA0','JA5','JA5','JH2'])

    def test_domestic_and_time(self):
        rows=[dict(self.row,call=call,time=t) for call,t in [('JA0IXW','20:59'),('JA0IXW','21:00'),
              ('W0ABC','21:01'),('JA1ABC/KH6','22:15'),('8J0N150A','22:59'),('JF0JYR','23:00')]]
        val=score(self.rule,rows,self.ctx)
        self.assertEqual([x['points'] for x in val.rows],[0,3,0,0,3,0])
        self.assertEqual(val.total,12)

    def test_number_error(self):
        for field,value in [('sent','09'),('sent','000'),('exchange','9'),('exchange','599009'),('rst_received','59'),('rst_sent','')]:
            result=score(self.rule,[dict(self.row,**{field:value})],self.ctx)
            self.assertIsNone(result.total)
            self.assertNotIn('地域番号',result.problems[0])

    def test_conditions(self):
        d=EventDialog(self.event,self.ctx)
        try:
            self.assertTrue(d.declarations['ja0_license_pref'].isEnabled())
            d.ja0_inside.setChecked(True)
            d.apply()
            self.assertTrue(d.context['ja0_operating_inside'])
            self.assertFalse(d.context['calendar_advisory'])
            self.assertEqual(score(self.rule,[dict(self.row,call='JH2COZ')],d.context).total,1)
        finally:
            d.deleteLater()
            QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def example(self,own,category):
        path=self.repo.path_for(own,'','2026-12-19')
        for serial,t,call,band,mode in [('001','21:00','JA0IXW','1.9','CW'),('002','21:01','JA0ABW','1.8','CW'),
            ('003','21:02','JH2COZ','1.9','LSB'),('004','21:03','JA0IXW','1.9','SSB'),('005','21:05','W0ABC','1.9','CW'),
            ('006','21:06','JA0ABC','7','CW'),('009','22:59','JK2VOC/0','1.9','CW'),('010','23:00','JA0MOQ/1','1.9','CW')]:
            rst='599' if mode=='CW' else '59'
            self.repo.open(path).append(QSO('2026-12-19',t,band,mode,call,rst,rst,'Japan','Japan',compose('017',serial+' 1.810'),''))
        sel=select_logs(self.repo,[path],own)
        draft={}
        for row in sel.rows:
            text=row[1].remarks
            valid,_=rule_number_candidates(self.rule,text)
            x=dict(sent=sent_from_rmks2(text),received=valid[0],status='確認済み')
            sync_rule_exchange_fields(self.rule,x)
            self.assertNotIn('area',x)
            draft[key(row)]=x
        ctx=dict(self.ctx,category=category)
        info=dict(contest=self.event['submission']['contest'],callsign=own,category=category,
                  categoryname=next(c['name'] for c in self.event['categories'] if c['id']==category),
                  name='試験',address='埼玉県',power='50',date='2026-12-19',signature='試験',oath=True,
                  email='test@example.com',powertype='定格出力',licenseclass='第2級アマチュア無線技士',zone='JST')
        check_jarl_official_required('JARL R1.0',info)
        return path,sel,draft,ctx,info

    def roundtrip(self,category):
        path,sel,draft,ctx,info=self.example('JH1HST',category)
        before=path.read_bytes()
        p=plan(sel,self.rule,draft,'JARL R1.0',info,context=ctx)
        saved=save(p,self.temp.name).read_bytes()
        self.assertEqual(before,path.read_bytes())
        self.assertEqual(saved,p.data)
        parsed=parse_jarl(saved,self.rule,ctx)
        again,work=match_to_pslog(self.repo,parsed,self.rule,ctx)
        self.assertEqual(plan(again,self.rule,work,'JARL R1.0',info,context=ctx).data,saved)
        self.assertEqual(before,path.read_bytes())
        text=saved.decode('cp932')
        self.assertIn('2026-12-19 2100 JA0IXW 599001 599017 A_W 1.8 CW 3',text)
        self.assertIn('2026-12-19 2101 JA0ABW 599002 599017  1.8 CW 3',text)
        self.assertIn('2259 JK2VOC/0 599009 599017 K_C 1.8 CW 3',text)
        self.assertNotIn('2300',text)
        self.assertNotIn('W0ABC',text)
        self.assertNotIn('JA0ABC',text)
        return text

    def test_c18(self):
        text=self.roundtrip('C18')
        self.assertIn('<SCORE BAND=1.8MHz>3,9,2</SCORE>',text)
        self.assertIn('<TOTALSCORE>18</TOTALSCORE>',text)
        self.assertNotIn('SSB',text)

    def test_f18(self):
        text=self.roundtrip('F18')
        self.assertIn('2102 JH2COZ 59003 59017  1.8 SSB 1',text)
        self.assertIn('2103 JA0IXW 59004 59017  1.8 SSB 0',text)
        self.assertIn('<TOTALSCORE>20</TOTALSCORE>',text)

    def test_portable(self):
        _,sel,draft,ctx,info=self.example('JA0XYZ/1','C18')
        with self.assertRaisesRegex(ValueError,'運用地'):
            plan(sel,self.rule,draft,'JARL R1.0',info,context=ctx)
        info.update(opplace='埼玉県')
        with self.assertRaisesRegex(ValueError,'免許を受けた県'):
            plan(sel,self.rule,draft,'JARL R1.0',info,context=ctx)
        ctx.update(declarations={'ja0_license_pref':'新潟県'})
        text=plan(sel,self.rule,draft,'JARL R1.0',info,context=ctx).preview()
        self.assertIn('<OPPLACE>埼玉県</OPPLACE>',text)
        self.assertIn('免許を受けた県:新潟県',text)
        self.assertIn('JA0IXW 599001 599017 JA0 1.8',text)
        with self.assertRaisesRegex(ValueError,'提出コール'):
            plan(sel,self.rule,draft,'JARL R1.0',dict(info,callsign='JH1HST'),context=ctx)

    def test_rule_sync(self):
        import rule_pack
        from contest_rules import _migrate_legacy_rule, dumps
        def packed(rev):
            return rule_pack.read_archive(ROOT/f'distribution/rules/all_ja0_160m_2026_r{rev}.zip')[1][0][2]
        old=packed(1)
        new=packed(2)
        self.assertEqual(new,RULE.read_bytes())
        self.assertEqual(_migrate_legacy_rule(RULE.name,old,new),new)
        edited=dumps(dict(loads(old.decode()),name='自分で編集')).encode()
        self.assertIsNone(_migrate_legacy_rule(RULE.name,edited,new))
