"""PSLog 1.29: use temporary logbooks only; no uploads."""
import tempfile
import unittest
from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from test_v126 import rule, annual_export, score, ROOT, rule_pack, QApplication


class Rules129(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_revisions(self):
        _, items = rule_pack.read_archive(ROOT/'distribution/rules/pslog_129_rules_2027_r2.zip')
        self.assertEqual({r['id']:meta['revision'] for r,meta,data in items},
                         {'all_kumamoto':2,'toyama_emergency':2,'ehime_marathon':1})
        for r,meta,data in items:
            self.assertEqual(data,(ROOT/f"config/rules/{r['id']}_2027.txt").read_bytes())

    def test_ehime_days_and_area(self):
        r=rule('ehime_marathon')
        e=r['event']
        c=next(c for c in e['categories'] if c['id']=='PAG')
        ctx=dict(category='PAG',station_type='individual',power=50,
                 flags={k:True for k in e['required_flags']},declarations={})
        v=dict(own='JH1HST',call='JA5AAA',date='2027-02-01',time='00:00',
               mode='SSB',band='7',sent='1321',exchange='3801A',rst_sent='59',rst_received='59')
        rows=[v,dict(v,date='2027-02-02',mode='AM'),
              dict(v,date='2027-02-03',call='JA1ABC',exchange='100101'),
              dict(v,date='2027-02-10',time='23:59',band='14')]
        res=score(r,rows,ctx)
        self.assertEqual((res.points,res.multi1,res.multi2,res.total),(2,2,2,8))
        self.assertEqual([s['eligible'] for s in res.rows],[True,False,False,True])
        with tempfile.TemporaryDirectory() as tmp:
            text=annual_export(tmp,r,c,ctx,rows)[0].preview()
        self.assertIn('<SUMMARYSHEET VERSION=R2.1>',text)
        self.assertIn('<FDCOEFF>2</FDCOEFF>',text)
        self.assertIn('<TOTALSCORE>8</TOTALSCORE>',text)
        self.assertNotEqual(score(r,[dict(v,date='2027-02-11')],ctx).total,1)
        self.assertNotEqual(score(r,[dict(v,sent='3801')],ctx).total,1)
        self.assertEqual(score(r,[dict(v,sent='38003PA',exchange='100101')],dict(ctx,category='PAI')).total,1)
        self.assertIsNone(score(r,[v],dict(ctx,category='PJG')).total)
        self.assertIsNone(score(r,[v],dict(ctx,category='PJG',declarations={'junior_birthdate':'2008-02-10'})).total)
        self.assertEqual(score(r,[v],dict(ctx,category='PJG',declarations={'junior_birthdate':'2008-02-11'})).total,1)

    def test_all_ehime_individual_categories(self):
        r=rule('ehime_marathon')
        e=r['event']
        self.assertEqual(len(e['categories']),38)
        for c in e['categories']:
            inside=c['id'].endswith('I')
            cw=c['id'].startswith('X')
            ctx=dict(category=c['id'],station_type='individual',power=5,
                     flags={k:True for k in e['required_flags']},declarations={'junior_birthdate':'2010-01-01'})
            v=dict(own='JX1XXX',call='JA5AAA',date='2027-02-05',time='12:00',
                   mode='CW' if cw else 'SSB',band=c['bands'][0],sent='3801' if inside else '1321',
                   exchange='3802B',rst_sent='599' if cw else '59',rst_received='599' if cw else '59')
            with self.subTest(category=c['id']),tempfile.TemporaryDirectory() as tmp:
                text=annual_export(tmp,r,c,ctx,[v])[0].preview()
                self.assertIn('<CATEGORYCODE>'+c['id']+'</CATEGORYCODE>',text)
                self.assertIn('<TOTALSCORE>1</TOTALSCORE>',text)
                if c['id'].startswith('PJ'):self.assertEqual(text.count('2010-01-01'),1)

    def test_kumamoto_formats(self):
        from contest_submission_import import parse_jarl
        from test_regional_2026 import context,sample
        r=rule('all_kumamoto')
        c=r['event']['categories'][0]
        ctx=context(r,c)
        rows=sample(r,c)
        for v in rows:
            v['own']='JX1XXX'
            if v['mode']!='CW':
                v.update(rst_sent='59',rst_received='59')
        with tempfile.TemporaryDirectory() as tmp:
            one,two=annual_export(tmp,r,c,ctx,rows)
        self.assertIn('VERSION=R1.0',one.preview())
        self.assertIn('VERSION=R2.0',two.preview())
        self.assertNotIn('<CATEGORYNAME>',two.preview())
        self.assertNotIn('<AGE>',two.preview())
        self.assertEqual(parse_jarl(two.data,r,ctx).format,'JARL R2.0')

    def test_toyama_pages(self):
        r=rule("toyama_emergency")
        e=r['event']
        c=next(c for c in e['categories'] if c['bands']==['21'])
        ctx=dict(category=c['id'],station_type='individual',power=5,entry_categories=[c['id']],
                 flags={f:True for f in e['required_flags']+c['required_flags']},
                 declarations=dict(own_region='富山市',equipment='試験機と電池',antenna='携行可能アンテナ'))
        v=dict(own='JX1XXX',date='2027-01-09',time='19:30',band='21',mode='FM',
               rst_sent='59',rst_received='59',country='JA',sent='富山市 山田',
               exchange='宇奈月町 田中',area='宇奈月町',qso_power='5')
        rows=[dict(v,call='JA1A'+chr(65+i//26)+chr(65+i%26)) for i in range(51)]
        with tempfile.TemporaryDirectory() as tmp:
            output=annual_export(tmp,r,c,ctx,rows)[1]
        with ZipFile(BytesIO(output.data)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len(ET.fromstring(z.read('xl/workbook.xml')).findall('.//{*}sheet')),6)
            def value(page,ref):
                root=ET.fromstring(z.read(f'xl/worksheets/sheet{page}.xml'))
                cell=root.find(f".//{{*}}c[@r='{ref}']")
                return cell.findtext('{*}v') or cell.findtext('{*}is/{*}t')
            self.assertEqual(value(1,'H12'),'51')
            self.assertEqual(value(3,'F6'),'59 富山市 山田')
            self.assertEqual(value(4,'E6'),rows[-1]['call'])
            self.assertEqual(value(4,'H56'),'0')
