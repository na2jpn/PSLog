"""Submission exchanges and published annual editions added in PSLog 1.26."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox
from contest import sent_from_rmks2, entries, select_logs
from contest_ui import ContestDialog, key
from contest_rules import loads, score, dumps
from contest_export import plan
from model import QSO
from remarks_sections import compose
from storage import Repository
import rule_pack

ROOT = Path(__file__).resolve().parent
IDS = ['qso_party', 'all_hyogo', 'toyama_emergency', 'all_kumamoto', 'all_miyagi',
       'kcj-topband', 'hiroshima_was', 'kyoto', 'iwate_winter', 'tokai_qso']


def rule(ident, year=2027):
    return loads((ROOT/f'config/rules/{ident}_{year}.txt').read_text(encoding='utf-8-sig'))


def annual_export(tmp,r,c,ctx,rows):
    repo=Repository(tmp);paths=[]
    for v in rows:
        p=repo.path_for(v['own'],'',v['date'])
        repo.open(p).append(QSO(v['date'],v['time'],v['band'],v['mode'],v['call'],
                               v['rst_sent'],v['rst_received'],'Japan','Japan','元備考',''))
        if p not in paths:paths.append(p)
    sel=select_logs(repo,paths,rows[0]['own']);original={p:p.read_bytes() for p in paths}
    draft={key(rec):dict(v,received=v['exchange'],status='確認済み') for rec,v in zip(sel.rows,rows)}
    names=' '.join(v['name'] for v in ctx.get('qso_operators',[])) or 'JA1AAA JA1BBB'
    info=dict(contest=r['event']['submission']['contest'],category=c.get('submission_code',c['id']),
              categoryname=c['name'],name='試験',address='試験住所',power=str(ctx['power']),
              date='2027-04-01',signature='試験',oath=True,zone='JST',multiop=c.get('operator')=='MO',
              multioplist=names,opplace='試験運用地',tel='0000000000',email='test@example.com',
              age=str(ctx.get('age','')),licensedate=ctx.get('licensedate',''),comments='')
    outputs=[plan(sel,r,draft,fmt,info,context=ctx) for fmt in r['event']['submission']['formats']]
    assert all(p.read_bytes()==b for p,b in original.items())
    return outputs


class SentExchangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, values):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Repository(tmp.name)
        path = repo.path_for('JX1XXX', '', '2026-12-06')
        for i, value in enumerate(values):
            qso = QSO('2026-12-06', f'10:{i:02}', '7', 'CW', 'JA1A'+chr(65+i//26)+chr(65+i%26),
                      '599', '599', 'Japan', 'Soka Japan', compose('TK004', value), '')
            repo.open(path).append(qso)
        d = ContestDialog(repo, 'JX1XXX')
        self.addCleanup(d.deleteLater)
        d.advance();d.check_all(True);d.advance()
        return d, path

    def test_recorded_exchange_keeps_serial_and_removes_only_trailing_frequency(self):
        examples = {'ST001':'ST001', '13001':'13001', '01':'01', 'ST99':'ST99',
                    '001':'001', 'ST100':'ST100', 'ST':'ST', '':'',
                    'ST001 7.012 ':'ST001', '001 7012kHz':'001', '13001 145 MHz':'13001',
                    'ST002 1.296GHz':'ST002', 'ST003 7.012 7.013MHz':'ST003',
                    '7.012':'', '145MHz':'', 'W10 AB':'W10 AB', 'A7.012':'A7.012',
                    'ST001 MEMO':'ST001 MEMO'}
        for before, after in examples.items():
            with self.subTest(before=before):
                raw=compose('NN004 BURO', before, [(3, 'ST999')])
                self.assertEqual(sent_from_rmks2(raw), after)
        self.assertEqual(sent_from_rmks2('NN004 BURO'), '')

    def test_bulk_overwrites_all_pages_without_touching_received_fields_or_log(self):
        d, path = self.dialog([f'ST{i:03} 7.012' for i in range(1, 13)])
        before = path.read_bytes()
        for row in d.selection.rows:
            d.draft[key(row)].update(sent='ST', received='TK004', status='確認済み', area='TK', country='JA', tx='1')
        old = deepcopy(d.draft)
        d.result = object()
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes) as ask:
            d.rmks2_sent_button.click()
        self.assertEqual(ask.call_count, 1)
        for i, row in enumerate(d.selection.rows, 1):
            expected=dict(old[key(row)], sent=f'ST{i:03}')
            self.assertEqual(d.draft[key(row)], expected)
        d.move_page(1)
        self.assertEqual(d.table.item(0,4).text(), 'ST011')
        d.sent.setText('OTHER');d.fill_sent()
        self.assertEqual(d.draft[key(d.selection.rows[-1])]['sent'], 'ST012')
        self.assertIsNone(d.result)
        self.assertEqual(path.read_bytes(), before)

    def test_cancel_and_missing_rmks2_do_not_leave_old_common_number(self):
        d, path = self.dialog(['ST001', '', '7.012'])
        for row in d.selection.rows:d.draft[key(row)]['sent']='ST'
        before=deepcopy(d.draft);original=path.read_bytes()
        with patch.object(QMessageBox,'question',return_value=QMessageBox.No):d.fill_sent_from_rmks2()
        self.assertEqual(d.draft,before)
        d.fill_sent_from_rmks2(ask=False)
        self.assertEqual([d.draft[key(row)]['sent'] for row in d.selection.rows], ['ST001','',''])
        self.assertIn('空欄 2件',d.status.text())
        self.assertEqual(path.read_bytes(),original)

    def test_kcwa_checked_counterparts_allow_empty_per_qso_metadata(self):
        d,path=self.dialog([f'ST{i:03} 7.012' for i in range(1,28)])
        r=rule('kcwa_cw',2026);c=next(c for c in r['event']['categories'] if c['id']=='B7')
        for row in d.selection.rows:d.draft[key(row)].update(status='確認済み')
        d.fill_sent_from_rmks2(ask=False)
        ctx=dict(category='B7',station_type='individual',power=5,entry_categories=['B7'],
                 flags={f:True for f in r['event']['required_flags']+c['required_flags']},
                 declarations={'own_region':'ST','location':'Soka Saitama Japan'})
        values=entries(d.selection,d.draft);before=deepcopy(values);original=path.read_bytes()
        result=score(r,values,ctx)
        self.assertEqual((result.points,result.multi1,result.total),(27,1,27),result.problems)
        self.assertEqual(values,before)
        for row in d.selection.rows:
            self.assertFalse(d.draft[key(row)].get('country'))
            self.assertFalse(d.draft[key(row)].get('other_station'))
        info=dict(contest=r['name'],category=c.get('submission_code',c['id']),categoryname=c['name'],
                  name='試験',address='試験住所',power='5',date='2026-12-10',signature='試験',oath=True,
                  zone='JST',email='test@example.com',opplace='Soka Saitama Japan')
        output=plan(d.selection,r,d.draft,'JARL R1.0',info,context=ctx).preview()
        self.assertIn('599ST001',output);self.assertIn('<TOTALSCORE>27</TOTALSCORE>',output)
        self.assertEqual(path.read_bytes(),original)
        for conflict in [{'country':'DL'},{'other_station':'club'},{'other_station':'special'}]:
            with self.subTest(conflict=conflict):self.assertIsNone(score(r,[dict(values[0],**conflict)],ctx).total)
        unchecked=deepcopy(ctx);unchecked['flags'][c['required_flags'][0]]=False
        self.assertIsNone(score(r,values,unchecked).total)

    def test_kcwa_export_uses_real_serials_and_correct_edition_name(self):
        d, path = self.dialog(['ST001 7.012','ST002','ST004 7.023MHz'])
        original=path.read_bytes()
        r=rule('kcwa_cw',2026);c=next(c for c in r['event']['categories'] if c['id']=='B7')
        for row in d.selection.rows:
            d.draft[key(row)].update(sent='ST',status='確認済み',country='JA',other_station='individual')
        d.fill_sent_from_rmks2(ask=False)
        ctx=dict(category='B7',station_type='individual',power=5,entry_categories=['B7'],
                 flags={f:True for f in r['event']['required_flags']+c['required_flags']},
                 declarations={'own_region':'ST','location':'Soka Saitama Japan'})
        result=score(r,entries(d.selection,d.draft),ctx)
        self.assertIsNotNone(result.total,result.problems)
        info=dict(contest=r['name'],category=c.get('submission_code',c['id']),categoryname=c['name'],
                  name='試験',address='試験住所',power='5',date='2026-12-10',signature='試験',oath=True,
                  zone='JST',email='test@example.com',opplace='Soka Saitama Japan')
        out=plan(d.selection,r,d.draft,'JARL R1.0',info,context=ctx).preview()
        self.assertIn('<CONTESTNAME>第43回KCWA CWコンテスト</CONTESTNAME>',out)
        for sent in ['599ST001','599ST002','599ST004']:self.assertIn(sent,out)
        self.assertNotIn('599ST003',out)
        self.assertNotIn('7.012',out)
        self.assertEqual(path.read_bytes(),original)


class AnnualRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_published_dates_and_old_editions_still_available(self):
        expected={'qso_party':('2027-01-02 09:00','2027-01-07 21:01'),
                  'all_hyogo':('2027-01-04 09:00','2027-01-04 21:00'),
                  'toyama_emergency':('2027-01-09 19:00','2027-01-09 23:00'),
                  'all_kumamoto':('2027-01-10 09:00','2027-01-10 18:00'),
                  'all_miyagi':('2027-01-16 18:00','2027-01-17 12:00'),
                  'kcj-topband':('2027-02-13 21:00','2027-02-14 21:00'),
                  'hiroshima_was':('2027-02-27 21:00','2027-02-28 00:00'),
                  'kyoto':('2027-02-06 20:00','2027-02-06 22:00'),
                  'iwate_winter':('2027-02-11 09:00','2027-02-11 15:00'),
                  'tokai_qso':('2027-03-21 09:00','2027-03-21 15:00')}
        for ident, pair in expected.items():
            r=rule(ident);w=r['event']['windows'][0]
            with self.subTest(ident=ident):
                self.assertEqual((w['start'],w['end']),pair)
                self.assertEqual(rule(ident,2026)['year'],2026)
                self.assertEqual(r['event']['submission']['contest'],r['name'])
                self.assertNotIn('未検証',r['event']['submission']['instructions'])
        from party import PARTIES
        self.assertEqual(PARTIES['nyp'][1:],('2027','202701020900','202701072100'))

    def test_pack_rules_and_reference_hashes_match_canonical_files(self):
        _,items=rule_pack.read_archive(ROOT/'distribution/rules/pslog_126_rules_2027_r1.zip')
        self.assertEqual({r['id'] for r,_,_ in items},set(IDS))
        for r,entry,raw in items:
            if r['id'] in ('all_kumamoto','toyama_emergency'):
                current=rule(r['id'])
                for k in ('instructions','formats'):
                    current['event']['submission'][k]=r['event']['submission'][k]
                self.assertEqual(r,current)
            else:
                self.assertEqual(raw,(ROOT/f"config/rules/{r['id']}_2027.txt").read_bytes())
            db=json.loads((ROOT/f"config/db/contest/{r['id']}_2027.json").read_text(encoding='utf-8'))
            source=ROOT/'docs/contest-research/sources'/db['source']
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),db['sha256'])
        _,items=rule_pack.read_archive(ROOT/'distribution/rules/kcwa_cw_2026_r2.zip')
        self.assertEqual(items[0][1]['revision'],2)
        self.assertEqual(items[0][2],(ROOT/'config/rules/kcwa_cw_2026.txt').read_bytes())

    def test_new_year_categories_score_and_export(self):
        from test_final9 import fixture
        from test_remaining28 import setup as setup28
        from test_regional_2026 import sample,context
        count=0
        for ident in IDS:
            r=rule(ident);e=r['event']
            for c in e['categories']:
                with self.subTest(ident=ident,category=c['id']),tempfile.TemporaryDirectory() as tmp:
                    if ident in ('all_hyogo','hiroshima_was'):
                        old,_,ctx,rows=fixture(ident,c['id'])
                        for v in rows:
                            w=next(w for w in old['event']['windows'] if v['band'] in w['bands'])
                            new=next(w for w in e['windows'] if v['band'] in w['bands'])
                            offset=datetime.strptime(v['date']+' '+v['time'],'%Y-%m-%d %H:%M')-datetime.strptime(w['start'],'%Y-%m-%d %H:%M')
                            dt=datetime.strptime(new['start'],'%Y-%m-%d %H:%M')+offset
                            v.update(date=str(dt.date()),time=dt.strftime('%H:%M'))
                    elif ident in ('all_kumamoto','iwate_winter'):
                        ctx=context(r,c);rows=sample(r,c)
                        for v in rows:
                            v['own']='JX1XXX'
                            if v['mode']!='CW':v.update(rst_sent='59',rst_received='59')
                    elif ident in ('all_miyagi','tokai_qso','kcj-topband'):
                        ctx,rows=setup28(r,c)
                    else:
                        ctx=dict(category=c['id'],station_type='individual',power=5,entry_categories=[c['id']],
                                 flags={f:True for f in e['required_flags']+c['required_flags']},declarations={})
                        rows=[]
                        for b in c['bands'][:max(1,c['min_bands'])]:
                            w=next(w for w in e['windows'] if b in w['bands'])
                            rows.append(dict(own='JX1XXX',date=w['start'][:10],time=w['start'][11:],band=b,
                                             mode='FM' if ident=='toyama_emergency' else 'CW',call='JA1AAA',
                                             rst_sent='59' if ident=='toyama_emergency' else '599',
                                             rst_received='59' if ident=='toyama_emergency' else '599',country='JA'))
                        if ident=='kyoto':
                            ctx['declarations'].update(participation_age='50',young_birthdate='-',first_license_date='対象外')
                            for v in rows:v.update(sent='W10AB' if c['id'].startswith('I') else 'STAB',exchange='W10603')
                        elif ident=='toyama_emergency':
                            own='東京都' if c['id']=='O-M' else '富山市'
                            ctx['declarations'].update(own_region=own,equipment='試験機と電池',antenna='携行可能アンテナ')
                            for v in rows:v.update(sent=own+' 山田',exchange='宇奈月町 田中',area='宇奈月町',qso_power='5')
                        elif ident=='qso_party':
                            ctx['declarations']['own_country']='JA'
                            rows=[dict(rows[0],call='JA1AA'+chr(65+i),sent='TARO',exchange='JIRO') for i in range(20)]
                    before=deepcopy(rows)
                    result=score(r,rows,ctx)
                    self.assertIsNotNone(result.total,result.problems)
                    self.assertEqual(rows,before)
                    for output in annual_export(tmp,r,c,ctx,rows):
                        if output.filename.endswith('.xlsx'):
                            self.assertEqual(ident,'toyama_emergency')
                            self.assertTrue(output.data.startswith(b'PK'))
                        elif ident=='toyama_emergency':self.assertTrue(output.data.startswith(b'%PDF'))
                        else:self.assertIn('<CONTESTNAME>'+e['submission']['contest']+'</CONTESTNAME>',output.preview())
                    count+=1
        self.assertEqual(count,259)

    def test_hyogo_qrp_cw_exception_and_normal_mixed_category(self):
        from test_final9 import fixture
        r=rule('all_hyogo')
        for code,valid in [('I-MS-QRP',True),('O-MS-QRP',True),('I-MS-7',False)]:
            _,_,ctx,rows=fixture('all_hyogo',code)
            for v in rows:v.update(date='2027-01-04',mode='CW',rst_sent='599',rst_received='599')
            self.assertEqual(score(r,rows,ctx).total is not None,valid)

    def test_toyama_1978_places_are_separate_multipliers(self):
        from test_final9_completion import context,row
        r=rule('toyama_emergency');c=next(c for c in r['event']['categories'] if c['id']=='O-M')
        ctx=context(r,c,own_region='東京都',equipment='試験機と電池',antenna='携行可能アンテナ')
        rows=[row(date='2027-01-09',time='19:00',band='144',sent='東京都 山田',exchange=place+' 田中',
                  area=place,call='JA1AA'+chr(65+i)) for i,place in enumerate(['黒部市','宇奈月町','福野町','新湊市'])]
        result=score(r,rows,ctx)
        self.assertEqual((result.points,result.multi1,result.total),(4,4,16),result.problems)
        self.assertIsNone(score(r,[dict(rows[0],area='射水市')],ctx).total)
        self.assertIsNone(score(r,[dict(rows[0],area='南砺市')],ctx).total)
        old=rule('toyama_emergency',2026)
        self.assertIn('射水市',old['event']['regional']['local_a'])
        self.assertNotIn('宇奈月町',old['event']['regional']['local_a'])

    def test_kyoto_changed_band_hours_and_newcomer_cutoffs(self):
        from contest_remaining9 import kyoto_factor
        r=rule('kyoto');e=r['event'];c=next(c for c in e['categories'] if c['id']=='O1200')
        ctx=dict(category=c['id'],station_type='individual',power=5,entry_categories=[c['id']],
                 flags={f:True for f in e['required_flags']+c['required_flags']},
                 declarations=dict(participation_age='50',young_birthdate='-',first_license_date='2026-02-09'))
        v=dict(date='2027-02-07',time='10:00',band='1200',mode='CW',call='JA3AAA',sent='STAB',
               exchange='W10603',rst_sent='599',rst_received='599')
        self.assertEqual(score(r,[v],ctx).total,5)
        outside=score(r,[dict(v,time='11:00')],ctx)
        self.assertEqual(outside.points,0)
        self.assertFalse(outside.rows[0].get('eligible'))
        for day,factor in [('2026-02-09','2.5'),('2026-02-08','1.5'),('2025-02-03','1.5'),
                           ('2025-02-02','1.2'),('2024-02-06','1.2'),('2024-02-05','1')]:
            d=dict(ctx['declarations'],first_license_date=day)
            self.assertEqual(str(kyoto_factor(c,dict(ctx,declarations=d),e)),factor)
        young=dict(ctx['declarations'],participation_age='18',young_birthdate='2008-02-08')
        self.assertEqual(str(kyoto_factor(c,dict(ctx,declarations=young),e)),'2.5')
        bad=deepcopy(r);bad['event']['regional']['kyoto_newcomer']['boundaries'][0]['start']='2027-99-99'
        with self.assertRaises(ValueError):dumps(bad)
        bad=deepcopy(r);bad['event']['regional']['kyoto_newcomer']['boundaries'].append({'start':'2020-01-01','factor':1})
        with self.assertRaises(ValueError):dumps(bad)

    def test_toyama_pdf_uses_each_editions_round(self):
        from PySide6.QtCore import QByteArray,QBuffer,QIODevice
        from PySide6.QtPdf import QPdfDocument
        for year,round_number in [(2026,'49'),(2027,'50')]:
            r=rule('toyama_emergency',year);e=r['event'];c=next(c for c in e['categories'] if c['id']=='O-M')
            ctx=dict(category=c['id'],station_type='individual',power=5,entry_categories=[c['id']],
                     flags={f:True for f in e['required_flags']+c['required_flags']},
                     declarations=dict(own_region='東京都',equipment='試験機',antenna='アンテナ'))
            w=e['windows'][0]
            rows=[dict(own='JX1XXX',date=w['start'][:10],time='19:00',band='144',mode='FM',call='JA1AAA',
                       rst_sent='59',rst_received='59',sent='東京都 山田',exchange='黒部市 田中',area='黒部市',country='JA')]
            with tempfile.TemporaryDirectory() as tmp:data=annual_export(tmp,r,c,ctx,rows)[0].data
            content=QByteArray(data);buffer=QBuffer(content);buffer.open(QIODevice.ReadOnly)
            document=QPdfDocument();document.load(buffer)
            self.assertEqual(document.getAllText(0).text().splitlines()[0],round_number)
            document.close();buffer.close()


if __name__=='__main__':unittest.main()
