"""Offline tests for selected eQSL archive moves; no account or live network."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from eqsl_archive import Selection, allowed, finish_move, row_key
from eqsl_receipts import prepare
from storage import Repository, StorageError
from test_v127 import adi

LIST = 'https://www.eqsl.cc/qslcard/InBox.cfm?Archive=0'
ROW = ['DISPLAY','JA1AAA','13Dec2026 15:30','40M','FT8','Japan','Y','-10','Archive']


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repository(tmp.name)
        self.path = Path(tmp.name)/'in.adi'
        self.path.write_bytes(adi([{},dict(CALL='JA1AAA/1'),dict(TIME_ON='153100')]))
        self.plan = prepare(self.repo,self.path,'JX1XXX')
        self.a,self.b,self.c = self.plan.entries
        self.a.archive_selected = True
        self.sel = Selection(self.plan)

    def test_exact_utc_and_portable(self):
        other = ROW.copy()
        other[1] += '/1'
        different = ROW.copy()
        different[2] = '2026/12/13 15:31'
        rows = [other,different,ROW]
        self.sel.scan(LIST,rows)
        self.assertEqual(self.sel.jobs(),[(LIST,[self.a])])
        self.assertEqual(self.sel.choose([self.a],rows),[ROW])
        self.assertTrue(self.a.no_log)

    def test_duplicate_across_pages(self):
        self.sel.scan(LIST,[ROW])
        self.sel.scan(LIST+'&page=2',[ROW])
        self.assertEqual(self.sel.jobs(),[])
        self.assertIn('件数不一致',self.sel.notes[self.a.number])

    def test_local_duplicate_with_different_seconds(self):
        self.c.stamp=self.a.stamp
        s=Selection(self.plan)
        s.scan(LIST,[ROW])
        self.assertEqual(s.jobs(),[])

    def test_all_duplicates_must_be_present_together_and_checked(self):
        self.c.stamp=self.a.stamp
        self.c.archive_selected=True
        sel=Selection(self.plan)
        sel.scan(LIST,[ROW,ROW])
        self.assertEqual(sel.jobs(),[(LIST,[self.a,self.c])])
        self.assertEqual(sel.choose([self.a,self.c],[ROW,ROW]),[ROW,ROW])
        for changed in ([ROW],[ROW,ROW,ROW]):
            with self.assertRaises(StorageError):
                sel.choose([self.a,self.c],changed)
        split=Selection(self.plan)
        split.scan(LIST,[ROW])
        split.scan(LIST+'&page=2',[ROW])
        self.assertEqual(split.jobs(),[])
        self.c.archive_selected=False
        partial=Selection(self.plan)
        partial.scan(LIST,[ROW,ROW])
        self.assertEqual(partial.jobs(),[])

    def test_skip_wrong_mode_and_band(self):
        for i,value in [(1,'JA1AA'),(2,'13Dec2026 15:32'),(3,'80M'),(4,'FT4')]:
            other = ROW.copy()
            other[i]=value
            with self.assertRaises(StorageError):
                self.sel.choose([self.a],[other])
        self.assertEqual(row_key(ROW),row_key([*ROW[:4],'MFSK (FT8)']))

    def test_skip_repeated_page_and_replaced_file(self):
        self.sel.scan(LIST,[ROW])
        with self.assertRaises(StorageError):
            self.sel.scan(LIST,[ROW])
        self.path.write_bytes(adi([]))
        with self.assertRaises(StorageError):
            self.sel.choose([self.a],[ROW])

    def test_no_external_or_archive_navigation(self):
        for u in (LIST.replace('https','http'),LIST.replace('.cc','.cc.evil.example'),
                  LIST.replace('www.','x@www.'),LIST+'&Archive=1',LIST.replace('InBox','OutBox')):
            self.assertFalse(allowed(u,listing=True))

    def test_post_is_not_evidence_of_archive(self):
        self.sel.notes[1]='移動操作・照合待ち'
        with patch('eqsl_actions.download',return_value=adi([])) as get:
            summary,path,ids=finish_move(self.repo,self.plan,'secret','',lambda:False,self.sel,'')
        self.assertTrue(get.call_args.kwargs['archive_only'])
        self.assertEqual(ids,set())
        self.assertIn('未確認 1',summary)
        self.assertIn('JA1AAA',path.read_text(encoding='utf-8-sig'))

    def test_pending_move_not_retried_or_marked_on_browser_timeout(self):
        self.sel.events.append('【移動操作 0.1秒】移動ボタンをクリック')
        self.sel.attempted.add(self.a.number)
        with patch('eqsl_actions.download',return_value=adi([])) as get:
            summary,path,ids=finish_move(self.repo,self.plan,'secret','',lambda:False,self.sel,'ページ切替なし')
        self.assertEqual(get.call_count,1)
        self.assertTrue(get.call_args.kwargs['archive_only'])
        self.assertFalse(ids)
        self.assertIn('約2分',summary)
        self.assertIn('移動ボタンをクリック',path.read_text(encoding='utf-8-sig'))

    def test_positive_archive_overrides_browser_timeout(self):
        self.sel.attempted.add(self.a.number)
        with patch('eqsl_actions.download',return_value=adi([{}])):
            summary,path,ids=finish_move(self.repo,self.plan,'secret','',lambda:False,self.sel,'ページ切替なし')
        self.assertEqual(ids,{self.a.number})
        self.assertNotIn('ページ切替なし',summary)
        self.assertIn('ページ切替なし',path.read_text(encoding='utf-8-sig'))

    def test_verify_timeout_retains_report(self):
        with patch('eqsl_actions.download',side_effect=StorageError('timeout')):
            summary,path,ids=finish_move(self.repo,self.plan,'secret','',lambda:False,self.sel,'')
        self.assertFalse(ids)
        self.assertTrue(self.a.archive_selected)
        self.assertIn('timeout',path.read_text(encoding='utf-8-sig'))

    def test_only_selected_is_verified(self):
        with patch('eqsl_actions.download',return_value=self.path.read_bytes()), \
             patch('eqsl_actions.send_replies') as send:
            _,path,ids=finish_move(self.repo,self.plan,'secret','',lambda:False,self.sel,'')
        self.assertEqual(ids,{self.a.number})
        self.assertNotIn('secret',path.read_text(encoding='utf-8-sig'))
        send.assert_not_called()

class LoginTests(unittest.TestCase):
    def setUp(self):
        from eqsl_archive import LOGIN
        self.page = LOGIN
        self.form = dict(method='post',action=LOGIN.replace('Login.cfm','LoginFinish.cfm'),
                         user='Callsign',secret='Password',extra=[['language','JP']])

    def test_preserves_portable_suffix_and_reserved_characters(self):
        from urllib.parse import parse_qs
        from eqsl_login import login_body
        body = login_body(self.page,self.form,'JX1XXX/1','P&ss+日本語#')
        self.assertEqual(parse_qs(body.decode('ascii')),
                         {'Callsign':['JX1XXX/1'],'Password':['P&ss+日本語#'],'language':['JP']})

    def test_never_post_to_other_host_or_non_login_endpoint(self):
        from eqsl_login import login_body
        for url in (self.page.replace('https','http'),self.page.replace('www.','u@www.'),
                    self.page.replace('.cc','.cc.invalid'),LIST,self.page.replace('Login','UploadADIF')):
            self.assertIsNone(login_body(self.page,dict(self.form,action=url),'JX1XXX','test'))
            self.assertIsNone(login_body(url,self.form,'JX1XXX','test'))

    def test_reject_get_or_duplicate_login_values(self):
        from eqsl_login import login_body
        for change in (dict(method='get'),dict(extra=[['password','x']]),dict(user='Password')):
            self.assertIsNone(login_body(self.page,dict(self.form,**change),'JX1XXX','test'))
