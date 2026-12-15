"""Receipt registry and eQSL receive-only matching regressions."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError

from PySide6.QtCore import Qt, QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from model import QSO, QSL_FLAGS
from storage import Repository, StorageError, ExternalChange
from qsl_registry import METHODS, QUICK_METHODS
from qsl_marks import change, tokens
from remarks_sections import compose, split_for_ui
from importing import merge_qsl_remarks
from exporting import adif_fields
from no_qsl import collect
from qsl_batch import prepare as prepare_text, commit, decisions, set_selected
from eqsl_receipts import prepare, inbox_records, limits
from eqsl_client import download, checked_url, ENDPOINT
from eqsl_ui import EQSLDialog
from search import search, Criteria
from search_ui import EditDialog, QSLQuickDialog


def adi(records, own='JX1XXX', program='eQSL.cc DownloadInBox'):
    def field(key, value):
        return f'<{key}:{len(value)}>{value}'
    header = f'ADIF 3 Export from eQSL.cc\nReceived eQSLs for {own}\n'+field('PROGRAMID', program)+'<EOH>\n'
    defaults = dict(CALL='JA1AAA', QSO_DATE='20261213', TIME_ON='153030', BAND='40m', MODE='FT8',
                    QSL_SENT='Y', QSL_SENT_VIA='E', EQSL_QSL_RCVD='Y')
    return (header+'\n'.join(''.join(field(k, str(v)) for k, v in (defaults | record).items())+'<EOR>'
                             for record in records)).encode('utf-8')


class ReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch('eqsl_credentials.AVAILABLE', False))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Dispose Qt wrappers while the application and the temporary repo
        # still exist, after all dialog.deleteLater cleanups have run.
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.repo = Repository(self.tmp.name)
        self.q = QSO('2026-12-14', '00:30', '7', 'FT8', 'JA1AAA', '-11', '-15',
                     'Japan', 'Soka Saitama Japan', compose('備考 BURO eQSL', 'ST001'), '')
        self.path = self.add(self.q)

    def add(self, q, own='JX1XXX', suffix=''):
        path = self.repo.path_for(own, suffix, q.date)
        self.repo.open(path).append(q)
        return path

    def source(self, records=None, **kw):
        path = Path(self.tmp.name)/'inbox.adi'
        path.write_bytes(adi([{}] if records is None else records, **kw))
        return path

    def test_registry_recognition_promotion_and_note_preservation(self):
        self.assertEqual(set(METHODS), QSL_FLAGS)
        self.assertIn('QSLWorld.R', QUICK_METHODS)
        before = compose('備考 QSLWorld eqsl.r', 'ST001', [(3, 'QSLWorld.R')])
        after, first, _ = change(before, 'QSLWorld.R')
        self.assertFalse(first)
        self.assertEqual(split_for_ui(after)[1:], split_for_ui(before)[1:])
        self.assertIn('備考 QSLWorld.R eqsl.r', after)
        self.assertTrue(replace(self.q, remarks=after).confirmed)
        for text in ['QSLWorld', 'XQSLWorld.R', 'QSLWorld.Rxxx', compose('', 'QSLWorld.R')]:
            self.assertFalse(replace(self.q, remarks=text).confirmed, text)
        self.assertIn('qslworld.r', tokens('qSlWoRlD.r'))
        merged, _ = merge_qsl_remarks(before, 'QSLWorld.R')
        self.assertEqual(merged, after)
        fields = adif_fields('JX1XXX', replace(self.q, remarks=after), set())
        self.assertIn('QSLWorld.R', fields['COMMENT'])
        self.assertNotIn('LOTW_QSL_RCVD', fields)
        self.assertNotIn('QSL_RCVD', fields)

    def test_qslworld_batch_marks_and_no_qsl_list(self):
        path = Path(self.tmp.name)/'receipt.txt'
        path.write_text('2026-12-14 00:30 JA1AAA', encoding='utf-8')
        plan = prepare_text(self.repo, path, 'JX1XXX', 'JST', 'QSLWorld.R')
        commit(self.repo, plan, Path(self.tmp.name)/'reports')
        q = self.repo.open(self.path).log.records[0][1]
        self.assertIn('QSLWorld.R', q.remarks)
        self.assertEqual(split_for_ui(q.remarks)[1], 'ST001')
        self.assertEqual(collect(self.repo, [self.path]), [])
        again = prepare_text(self.repo, path, 'JX1XXX', 'JST', 'QSLWorld.R')
        self.assertEqual(decisions(again)[0]['state'], '既受領スキップ')

    def test_quick_buttons_share_registry_and_remain_drafts(self):
        hit = search(self.repo, Criteria('JX1XXX')).hits[0]
        before = self.path.read_bytes()
        edit = EditDialog(hit)
        work = QSLQuickDialog(self.repo, hit)
        self.addCleanup(edit.deleteLater)
        self.addCleanup(work.deleteLater)
        for dialog in (edit, work):
            self.assertEqual(set(dialog.qsl_buttons), set(QUICK_METHODS))
            dialog.qsl_buttons['QSLWorld.R'].click()
        self.assertEqual(before, self.path.read_bytes())

    def test_inbox_matches_utc_band_mode_without_overwriting_reports(self):
        for q in [replace(self.q, band='14'), replace(self.q, mode='FT4'), replace(self.q, call='JA1AAB')]:
            self.add(q)
        portable = self.add(self.q, own='JX1XXX/1')
        original_portable = portable.read_bytes()
        source = self.source([dict(QSLMSG_INTL='交信ありがとう', RST_SENT='-99', RST_RCVD='')])
        plan = prepare(self.repo, source, 'JX1XXX')
        self.assertEqual(len(plan.entries[0].candidates), 1)
        self.assertEqual(plan.entries[0].stamp.strftime('%Y-%m-%d %H:%M'), '2026-12-14 00:30')
        commit(self.repo, plan, Path(self.tmp.name)/'reports')
        qs = [q for _, q in self.repo.open(self.path).log.records]
        self.assertEqual(qs[0], replace(self.q, remarks=change(self.q.remarks, 'eQSL.R')[0]))
        fields = adif_fields('JX1XXX', qs[0], set())
        self.assertEqual(fields['EQSL_QSL_RCVD'], 'Y')
        self.assertEqual(fields['EQSL_QSL_SENT'], 'Y')
        self.assertNotIn('eqsl', tokens(qs[0].remarks))
        self.assertTrue(all('eQSL.R' not in q.remarks for q in qs[1:]))
        self.assertEqual(portable.read_bytes(), original_portable)

    def test_ambiguous_qsos_require_one_selection_and_serials_stay(self):
        self.add(replace(self.q, time='00:32'))
        plan = prepare(self.repo, self.source(), 'JX1XXX')
        row = plan.entries[0]
        self.assertEqual(len(row.candidates), 2)
        self.assertEqual(row.selected, [])
        self.assertEqual(decisions(plan)[0]['state'], '複数候補')
        set_selected(row, row.candidates[0], True)
        commit(self.repo, plan, Path(self.tmp.name)/'reports')
        qs = [q for _, q in self.repo.open(self.path).log.records]
        self.assertEqual(sum('eQSL.R' in q.remarks for q in qs), 1)
        self.assertTrue(all(split_for_ui(q.remarks)[1] == 'ST001' for q in qs))

    def test_wrong_owner_and_outbox_are_rejected(self):
        for data in [adi([{}], own='JX1XXX/1'), adi([{}], program='eQSL.cc DownloadADIF'),
                     b'<CALL:6>JA1AAA<EOR>']:
            with self.subTest(data=data[:60]), self.assertRaises(StorageError):
                inbox_records(data, 'JX1XXX')

    def test_legacy_download_comments_do_not_break_the_next_qso(self):
        from adif_import import read_adi
        for encoding, msg in [('cp1252', '73 de André – München'), ('cp932', '交信ありがとう'),
                              ('utf-16', '交信ありがとう'), ('utf-16-be', '73 de André')]:
            with self.subTest(encoding=encoding):
                data = adi([dict(QSLMSG_INTL=msg), dict(CALL='JA1BBB')]).decode().encode(encoding)
                records = inbox_records(data, 'JX1XXX')
                self.assertEqual([r['CALL'] for r in records], ['JA1AAA','JA1BBB'])
                self.assertEqual(records[0]['QSLMSG_INTL'], msg)
                with self.assertRaises(StorageError):
                    inbox_records(data, 'JX1XXX/1')
                with self.assertRaises(StorageError):
                    read_adi(data)

    def test_mixed_and_byte_counted_message_lengths_preserve_matching(self):
        src = self.source()
        for data in (adi([dict(QSLMSG_INTL='東京'),dict(QSLMSG='André')]).replace(b'\xc3\xa9', b'\xe9'),
                     adi([dict(QSLMSG_INTL='東京')]).replace(b'QSLMSG_INTL:2', b'QSLMSG_INTL:6')):
            src.write_bytes(data)
            plan = prepare(self.repo, src, 'JX1XXX')
            self.assertTrue(all(row.selected for row in plan.entries))
            self.assertEqual(src.read_bytes(), data)
        with self.assertRaises(StorageError):
            inbox_records(data[:-4], 'JX1XXX')

    def test_invalid_status_swl_fields_and_date_range_never_match(self):
        records = [dict(EQSL_QSL_RCVD='N'), dict(APP_EQSL_SWL='Y'), dict(TIME_ON='256100'),
                   dict(BAND='20m'), dict(MODE='FT4'), dict(QSL_SENT='N'), dict(STATION_CALLSIGN='JX1XXX/1')]
        plan = prepare(self.repo, self.source(records), 'JX1XXX')
        self.assertTrue(all(not row.selected for row in plan.entries))
        outside = prepare(self.repo, self.source(), 'JX1XXX', start='20261214')
        self.assertIn('期間', outside.entries[0].reason)
        for start, end in [('20260230', ''), ('20261214', '20261213'), ('2026-1-1', '')]:
            with self.assertRaises(StorageError):
                limits(start, end)

    def test_old_received_records_without_new_tags_still_match(self):
        source = self.source()
        data = source.read_bytes().replace(b'<EQSL_QSL_RCVD:1>Y', b'')
        source.write_bytes(data)
        self.assertEqual(len(prepare(self.repo, source, 'JX1XXX').entries[0].selected), 1)

    def test_receipt_replaces_sent_and_exports_both_states(self):
        before = '備考 eQSL'
        after, _, _ = change(before, 'eQSL.R')
        self.assertEqual(after, '備考 eQSL.R')
        self.assertEqual(change(after, 'eQSL.R')[0], after)
        fields = adif_fields('JX1XXX', replace(self.q, remarks=after), set())
        self.assertEqual((fields['EQSL_QSL_SENT'], fields['EQSL_QSL_RCVD']), ('Y', 'Y'))

    def test_duplicate_import_uses_one_mark_outside_contest_number(self):
        for before, incoming in [('', 'eQSL eQSL.R'), ('eQSL.R', 'eQSL'),
                                 ('eQSL', 'eQSL.R'), ('', 'eQSL.R eQSL')]:
            with self.subTest(before=before, incoming=incoming):
                old = compose(before, 'ST001', [(3, 'extra')])
                merged, _ = merge_qsl_remarks(old, incoming)
                self.assertEqual(split_for_ui(merged)[1:], split_for_ui(old)[1:])
                self.assertEqual(tokens(merged), {'eqsl.r'})
                self.assertEqual(merge_qsl_remarks(merged, incoming), (merged, []))
        merged, _ = merge_qsl_remarks(compose('memo', 'ST001'), 'QSLWorld')
        self.assertEqual(merged, compose('memo QSLWorld', 'ST001'))
        self.assertEqual(merge_qsl_remarks('BURO.R', 'BURO'), ('BURO.R', []))

    def test_sent_field_does_not_downgrade_receipt(self):
        from adif_qsl import import_marks
        merged, _ = import_marks({'EQSL_QSL_SENT':'Y'}, compose('eQSL.R', 'ST001'))
        self.assertEqual(tokens(merged), {'eqsl.r'})
        self.assertEqual(split_for_ui(merged)[1], 'ST001')

    def test_receipt_skips_without_reformatting_notes(self):
        note = 'memo   note eQSL.R  <<RMKS2>> ST001'
        self.add(replace(self.q, call='JA1BBB', remarks=note))
        plan = prepare(self.repo, self.source([dict(CALL='JA1BBB')]), 'JX1XXX')
        row, = decisions(plan)
        self.assertEqual(row['state'], '既受領スキップ')
        self.assertEqual(row['after'], note)

    def test_inbox_rejects_partial_and_contradictory_owners(self):
        for data in (adi([{}], own='JX1XXX-SWL'),
                     adi([{}]).replace(b'<PROGRAMID', b'Received eQSLs for JX2XXX\n<PROGRAMID')):
            with self.assertRaises(StorageError):
                inbox_records(data, 'JX1XXX')

    def test_malformed_adif_mode_does_not_match_by_substring(self):
        records = [dict(MODE='NOTFT8'), dict(MODE='FT8junk'), dict(MODE='UNKNOWN', SUBMODE='FT8')]
        plan = prepare(self.repo, self.source(records), 'JX1XXX')
        self.assertTrue(all(not row.candidates for row in plan.entries))

    def test_empty_inbox_is_zero_receipts_and_never_changes_log(self):
        before = self.path.read_bytes()
        plan = prepare(self.repo, self.source([]), 'JX1XXX')
        self.assertEqual(plan.entries, [])
        self.assertEqual(self.path.read_bytes(), before)

    def test_time_boundaries_and_manual_candidates(self):
        source = self.source([dict(TIME_ON=t) for t in ('1525','1535','1524','1540','1519','1541')])
        dialog = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(dialog.deleteLater)
        dialog.source.setText(str(source))
        dialog.preview()
        dialog.clear_selection()
        dialog.select_unique()
        rows = dialog.plan.entries
        self.assertEqual([bool(r.selected) for r in rows], [True, True, False, False, False, False])
        self.assertEqual([r.no_log for r in rows], [False, False, False, False, True, True])
        dialog.clear_selection()
        dialog.table.item(3, 0).setCheckState(Qt.Checked)
        self.assertEqual(decisions(dialog.plan)[3]['state'], '更新予定')

    def test_no_log_only_report_read_status_does_not_touch_log(self):
        import csv
        before = self.path.read_bytes()
        dialog = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(dialog.deleteLater)
        dialog.source.setText(str(self.source([dict(CALL='JA1BBB'),dict(CALL='JA1CCC'),
                                               dict(APP_EQSL_SWL='Y'),dict(TIME_ON='2501')])))
        dialog.preview()
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertTrue(dialog.report_button.isEnabled())
        self.assertEqual(dialog.table.item(0,1).text(), 'ノーログ')
        self.assertFalse(dialog.table.item(0,0).flags() & Qt.ItemIsUserCheckable)
        dialog.table.item(0,2).setCheckState(Qt.Checked)
        dialog.report_button.click()
        report, = (self.repo.root/'reports').glob('eqsl_nolog_*.csv')
        with report.open(encoding='utf-8-sig', newline='') as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([r['相手コール'] for r in rows], ['JA1BBB', 'JA1CCC'])
        self.assertEqual([r['Archive照合状態'] for r in rows], ['確認待ち', '未確認'])
        self.assertEqual(rows[0]['交信日時JST'], '2026-12-14 00:30')
        self.assertEqual(rows[0]['交信日時UTC'], '2026-12-13 15:30')
        self.assertEqual(self.path.read_bytes(), before)

    def test_reply_required_rows_cannot_be_applied_by_bulk_or_stale_selection(self):
        self.add(replace(self.q, call='JA1BBB', remarks=compose('BURO', 'ST002')))
        source = self.source([dict(CALL='JA1BBB', APP_EQSL_AG='Y')])
        plan = prepare(self.repo, source, 'JX1XXX')
        entry, = plan.entries
        self.assertEqual(decisions(plan)[0]['state'], '要返信')
        before = self.path.read_bytes()
        set_selected(entry, entry.candidates[0], True)
        with self.assertRaisesRegex(StorageError, '未返信'):
            commit(self.repo, plan, Path(self.tmp.name)/'reports')
        self.assertEqual(self.path.read_bytes(), before)

    def test_mixed_apply_files_no_log_report_without_adding_a_qso(self):
        dialog = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(dialog.deleteLater)
        dialog.source.setText(str(self.source([{}, dict(CALL='JA1BBB')])))
        dialog.preview()
        dialog.table.item(1,2).setCheckState(Qt.Checked)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.apply_receipts()
        report, = (self.repo.root/'reports').glob('eqsl_nolog_*.csv')
        content = report.read_text(encoding='utf-8-sig')
        self.assertIn('JA1BBB', content)
        self.assertIn('確認待ち', content)
        self.assertNotIn('JA1AAA', content)
        (_, q), = self.repo.open(self.path).log.records
        self.assertEqual(q.remarks, compose('備考 BURO eQSL.R', 'ST001'))

    def test_reply_in_browser_then_confirm_only_the_replied_qso(self):
        self.add(replace(self.q, call='JA1BBB', remarks=compose('BURO', 'ST002')))
        self.add(replace(self.q, call='JA1CCC', remarks=''))
        dialog = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(dialog.deleteLater)
        dialog.source.setText(str(self.source([dict(CALL='JA1BBB'), dict(CALL='JA1CCC')])))
        dialog.preview()
        before = self.path.read_bytes()
        dialog.select_unique()
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertEqual(dialog.table.item(0, 1).text(), '要返信')
        with patch('eqsl_ui.QDesktopServices.openUrl', return_value=True) as opened:
            dialog.inbox_button.click()
            self.assertEqual(opened.call_args.args[0].toString(), 'https://www.eqsl.cc/qslcard/InBox.cfm')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
            dialog.table.item(0, 0).setCheckState(Qt.Checked)
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertEqual(self.path.read_bytes(), before)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.table.item(0, 0).setCheckState(Qt.Checked)
            self.assertTrue(dialog.apply_button.isEnabled())
            self.assertEqual(self.path.read_bytes(), before)
            dialog.apply_receipts()
        qs = [q for _, q in self.repo.open(self.path).log.records]
        self.assertEqual(qs[1].remarks, compose('BURO eQSL.R', 'ST002'))
        self.assertEqual(qs[2].remarks, '')

    def test_fetch_worker_success_then_failure_with_reopened_dialog(self):
        from PySide6.QtCore import QEventLoop, QTimer
        for success in (True, False):
            dialog = EQSLDialog(self.repo, 'JX1XXX')
            dialog.password.setText('demo   secret')
            dialog.source.setText('stale.adi')
            loop = QEventLoop()
            timeout = QTimer(loop)
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            timeout.start(5000)
            page = (b'Your ADIF log file has been built <a href="/received.adi">ADIF</a>'
                    if success else b'Error password: demo   secret')
            with patch('eqsl_client._get', side_effect=[(page, ENDPOINT), (adi([{}]), ENDPOINT)]):
                dialog.fetch()
                dialog.worker.finished.connect(loop.quit)
                loop.exec()
            timeout.stop()
            self.assertFalse(dialog.busy())
            self.assertEqual(dialog.password.text(), 'demo   secret')
            self.assertNotIn('secret', dialog.status.text())
            self.assertEqual(dialog.apply_button.isEnabled(), success)
            self.assertEqual(bool(dialog.source.text()), success)
            if success:
                self.assertTrue(Path(dialog.source.text()).is_file())
            dialog.close()
            self.assertFalse(dialog.password.text())
            dialog.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_fetch_retains_password_until_station_change_and_sets_cooldown(self):
        from eqsl_ui import DownloadWorker
        dialog = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(dialog.deleteLater)
        dialog.password.setText('demo-secret')
        dialog.worker = DownloadWorker((), dialog)
        dialog.download_finished()
        self.assertEqual(dialog.password.text(), 'demo-secret')
        self.assertTrue(dialog.inbox_only.isChecked())
        dialog.own.setCurrentText('JX1XXX/1')
        self.assertEqual(dialog.password.text(), '')
        self.assertFalse(dialog.fetch_button.isEnabled())
        self.assertIn('60', dialog.fetch_button.text())

    def test_saved_password_scope_failure_and_deletion(self):
        import eqsl_credentials as store
        values = {}
        self.enterContext(patch.object(store, 'AVAILABLE', True))
        self.enterContext(patch.object(store, 'read', lambda key: values.get(key, '')))
        self.enterContext(patch.object(store, 'save', lambda key, call, pw: values.update({key:pw})))
        self.enterContext(patch.object(store, 'delete', values.pop))
        d = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(d.deleteLater)
        d.password.insert(' test 123 ')
        d.downloaded(adi([{}]))
        d.password.setText('wrong')
        d.download_failed('認証エラー')
        d.close()
        self.assertFalse(d.password.text())
        d = EQSLDialog(self.repo, 'jx1xxx')
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.password.text(), ' test 123 ')
        d.own.setCurrentText('JX1XXX/1')
        self.assertFalse(d.password.text())
        d.own.setCurrentText('JX1XXX')
        d.nickname.setText('移動')
        self.assertFalse(d.password.text())
        d.password.insert('second')
        d.downloaded(adi([{}]))
        d.nickname.clear()
        self.assertEqual(d.password.text(), ' test 123 ')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            d.remember.click()
        self.assertFalse(d.password.text())
        d.password.insert('disabled')
        d.downloaded(adi([{}]))
        self.assertEqual(list(values.values()), ['second'])
        d.own.setCurrentText('JX1XXX/1')
        d.own.setCurrentText('JX1XXX')
        d.nickname.setText('移動')
        self.assertEqual(d.password.text(), 'second')
        for report in (self.repo.root/'reports').glob('*.*'):
            self.assertNotIn(b'test 123', report.read_bytes())

    def test_credential_failure_keeps_download_and_hides_error_details(self):
        self.enterContext(patch('eqsl_credentials.AVAILABLE', True))
        self.enterContext(patch('eqsl_credentials.read', side_effect=OSError('secret')))
        self.enterContext(patch('eqsl_credentials.save', side_effect=OSError('secret')))
        d = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(d.deleteLater)
        self.assertNotIn('secret', d.status.text())
        d.password.setText('secret')
        d.downloaded(adi([{}]))
        self.assertNotIn('secret', d.status.text())
        self.assertIn('保存できません', d.status.text())
        self.assertTrue(d.plan)

    def test_update_dialog_success_invalid_and_cancel(self):
        from PySide6.QtCore import QTimer
        from update_check_ui import UpdateCheckDialog
        from test_update_package import UpdatePackageTests
        from update_package import UPDATE_UPGRADE
        root = self.tmp.name
        source = UpdatePackageTests().make_zip(root)
        info, mode = UpdateCheckDialog(source, '1.00', root).check()
        self.assertEqual(mode, UPDATE_UPGRADE)
        self.assertEqual(info.version, '1.043')
        with self.assertRaises(StorageError):
            UpdateCheckDialog(self.path, '1.00', root).check()
        from threading import Event
        event = Event()
        def hold(*args, **kwargs):
            event.wait(3)
            raise StorageError('cancelled')
        with patch('update_check_ui.inspect_update', side_effect=hold):
            d = UpdateCheckDialog(source, '1.00', root)
            QTimer.singleShot(10, d.cancel.click)
            QTimer.singleShot(20, event.set)
            self.assertIsNone(d.check())
            self.assertFalse(d.worker.isRunning())
            self.assertTrue(event.is_set())

    def test_source_and_log_changes_block_stale_apply(self):
        source = self.source()
        plan = prepare(self.repo, source, 'JX1XXX')
        source.write_bytes(source.read_bytes()+b' ')
        before = self.path.read_bytes()
        with self.assertRaises(ExternalChange):
            commit(self.repo, plan, Path(self.tmp.name)/'reports')
        self.assertEqual(self.path.read_bytes(), before)
        plan = prepare(self.repo, source, 'JX1XXX')
        self.add(replace(self.q, time='00:31'))
        with self.assertRaises(ExternalChange):
            commit(self.repo, plan, Path(self.tmp.name)/'reports')

    def test_gui_ambiguous_choices_are_exclusive_and_apply_keeps_archive_choice(self):
        self.add(replace(self.q, time='00:32'))
        dialog = EQSLDialog(self.repo, 'JX1XXX')
        self.addCleanup(dialog.deleteLater)
        dialog.source.setText(str(self.source()))
        dialog.preview()
        self.assertFalse(dialog.apply_button.isEnabled())
        dialog.table.item(0, 0).setCheckState(Qt.Checked)
        self.assertTrue(dialog.apply_button.isEnabled())
        dialog.table.item(1, 0).setCheckState(Qt.Checked)
        self.assertEqual(len(dialog.plan.entries[0].selected), 1)
        self.assertEqual(dialog.table.item(0, 0).checkState(), Qt.Unchecked)
        dialog.table.item(1, 0).setCheckState(Qt.Unchecked)
        self.assertEqual(dialog.plan.entries[0].selected, [])
        self.assertFalse(dialog.apply_button.isEnabled())
        dialog.table.item(1, 0).setCheckState(Qt.Checked)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.apply_receipts()
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.table.item(0,0).checkState(),Qt.Unchecked)
        self.assertEqual(dialog.table.item(1,0).checkState(),Qt.Checked)
        self.assertEqual(dialog.table.item(1,2).checkState(),Qt.Checked)
        self.assertEqual(len([e for e in dialog.plan.entries if e.archive_selected]),1)
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIn('反映完了', dialog.status.text())


class EQSLNetworkTests(unittest.TestCase):
    def test_inbox_only_uses_archive_zero_and_not_confirmation_filter(self):
        import gzip
        page = b'Your ADIF log file has been built <a href="/received.adi">ADIF</a>'
        data = adi([dict(QSLMSG_INTL='München')]).decode().encode('cp1252')
        with patch('eqsl_client._get', side_effect=[(page, ENDPOINT), (gzip.compress(data), ENDPOINT)]) as get:
            self.assertEqual(download('JX1XXX', 'demo-secret', inbox_only=True), data)
        params = parse_qs(urlsplit(get.call_args_list[0].args[0]).query)
        self.assertEqual(params['Archive'], ['0'])
        self.assertNotIn('UnconfirmedOnly', params)
        self.assertNotIn('ConfirmedOnly', params)

    def test_invalid_server_responses_are_not_logged_as_receipts(self):
        import gzip
        for data in [b'<html>password: secret</html>', gzip.compress(adi([{}]))[:-5]]:
            with self.assertRaises(StorageError) as error:
                inbox_records(data, 'JX1XXX')
            self.assertNotIn('secret', str(error.exception))

    def test_api_parameters_follow_link_and_preserve_inbox_direction(self):
        page = b'Your ADIF log file has been built <a href="../DownloadedFiles/example.adi">Download</a>'
        with patch('eqsl_client._get', side_effect=[(page, ENDPOINT), (adi([{}]), 'https://www.eqsl.cc/DownloadedFiles/example.adi')]) as get:
            self.assertEqual(download('JX1XXX', 'demo-secret', 'home', '20261201', '20261213'), adi([{}]))
        params = parse_qs(urlsplit(get.call_args_list[0].args[0]).query)
        self.assertEqual(params['UserName'], ['JX1XXX'])
        self.assertEqual(params['QTHNickname'], ['home'])
        self.assertEqual(params['LimitDateLo'], ['12/01/2026'])
        self.assertEqual(params['LimitDateHi'], ['12/13/2026'])
        self.assertNotIn('Archive', params)
        self.assertNotIn('ConfirmedOnly', params)
        self.assertEqual(get.call_args_list[1].args[0], 'https://www.eqsl.cc/DownloadedFiles/example.adi')

    def test_external_and_insecure_links_are_refused(self):
        for url in ['http://www.eqsl.cc/file.adi', 'https://example.com/file.adi',
                    'https://www.eqsl.cc:444/file.adi', 'https://user:pass@www.eqsl.cc/file.adi']:
            with self.subTest(url=url), self.assertRaises(StorageError):
                checked_url(url)
        with patch('eqsl_client._get', return_value=(b'Your ADIF log file has been built <a href="https://example.com/file.adi">Download</a>', ENDPOINT)) as get:
            with self.assertRaises(StorageError):
                download('JX1XXX', 'demo-secret')
            self.assertEqual(get.call_count, 1)

    def test_errors_do_not_expose_password_or_url(self):
        with patch('eqsl_client._get', return_value=(b'Error: password demo   secret', ENDPOINT)):
            with self.assertRaises(StorageError) as error:
                download('JX1XXX', 'demo   secret')
            self.assertNotIn('demo secret', str(error.exception))
        with patch('eqsl_client._get', return_value=(b'Error: password demo-secret https://www.eqsl.cc/?Password=demo-secret', ENDPOINT)):
            with self.assertRaises(StorageError) as error:
                download('JX1XXX', 'demo-secret')
            self.assertNotIn('demo-secret', str(error.exception))
            self.assertNotIn('https://', str(error.exception))
        with patch('eqsl_client._get', side_effect=HTTPError(ENDPOINT+'?Password=demo-secret', 403, 'Forbidden', {}, None)):
            with self.assertRaisesRegex(StorageError, 'HTTP 403') as error:
                download('JX1XXX', 'demo-secret')
            self.assertNotIn('demo-secret', str(error.exception))

    def test_cancel_makes_no_request(self):
        with patch('eqsl_client._get') as get:
            with self.assertRaisesRegex(StorageError, '中止'):
                download('JX1XXX', 'demo-secret', cancelled=lambda: True)
            get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
