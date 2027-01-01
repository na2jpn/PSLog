"""Offline coverage for the Windows transport; no eQSL account or live site."""
import ctypes as c
import hashlib
import json
import os
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import UUID

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit
from PySide6.QtCore import QUrl
from PySide6.QtTest import QTest

import webview2_com as com
import webview2_host as host
import test_v127_archive as archive
from eqsl_archive import LOGIN, SELECTOR


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_loader(self):
        self.assertEqual(hashlib.sha256(host.LOADER.read_bytes()).hexdigest(),
                         '462b36fd1be6ca9f7563466a89e57c41ef4a4def3e0a84fa885d203aea4a3aaf')

    def test_callback_lifetime_and_foreign_interface(self):
        seen = []
        with com.handler(host.SCRIPT_READY, lambda hr, s: seen.append((hr,s)), self.fail) as ptr:
            iid = com.GUID.from_buffer_copy(UUID(host.SCRIPT_READY).bytes_le)
            out = com.P()
            self.assertEqual(com.call(ptr,0,(com.P,com.P),c.byref(iid),c.byref(out)),0)
            self.assertEqual(out.value,ptr)
            with self.assertRaises(OSError):
                with com.interface(ptr,host.ENV2):
                    pass
        self.assertIn(ptr,com._live)
        self.assertEqual(com.call(ptr,3,(com.INT,com.P),-42,None),0)
        self.assertEqual(seen,[(-42,None)])
        self.assertEqual(com.call(ptr,2),0)
        self.assertNotIn(ptr,com._live)

    def test_closed_or_changed_navigation_ignores_script(self):
        view = host.EdgeView(None)
        self.addCleanup(view.deleteLater)
        view._nav = 7
        callbacks = []
        def invoke(web,slot,types,script,cb):
            com.call(cb,1)
            callbacks.append(cb)
            return 0
        seen = []
        with patch.object(host,'call',invoke):
            for _ in range(3):
                view.runJavaScript('test',1,seen.append)
        raw = json.dumps({'state':'ready','own':'JX1XXX'})
        for i,cb in enumerate(callbacks):
            if i==1:
                view._nav = 8
            if i==2:
                view._nav = 7
                view.stop()
            com.call(cb,3,(com.INT,com.W),0,json.dumps(raw))
            com.call(cb,2)
        self.assertEqual(seen,[raw])
        for bad in ('null','[]','"error"','{}',None):
            self.assertIsNone(host.decode_result(bad))

    def test_navigation_blocks_external_and_http(self):
        view = host.EdgeView(None)
        self.addCleanup(view.deleteLater)
        for url in ('https://example.org','http://www.eqsl.cc/','file:///bad','https://www.eqsl.cc@example.org/'):
            with patch.object(host,'string',return_value=url), patch.object(host,'call',return_value=0) as call:
                view._starting(None,99)
                call.assert_called_once_with(99,8,(com.INT,),1)
                self.assertTrue(view.url().isEmpty())

    def dialog(self):
        import eqsl_browser as browser
        case = archive.ArchiveTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        parent = QDialog()
        parent.password = QLineEdit('fake test +&パス')
        self.addCleanup(parent.deleteLater)
        self.enterContext(patch.object(browser,'USE_EDGE',True))
        self.enterContext(patch.object(browser,'EdgeView',host.EdgeView,create=True))
        self.enterContext(patch.object(browser,'INSTALL_URL',host.INSTALL_URL,create=True))
        dialog = browser.MoveDialog(parent,case.sel,'')
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_missing_runtime_can_close_without_moving(self):
        dialog = self.dialog()
        with patch.object(host,'load_runtime',side_effect=OSError()):
            dialog.open()
            # The missing-runtime signal is queued. Wait for its UI response
            # even when earlier GUI tests have left events to process.
            deadline = monotonic() + 2
            while not dialog.install.isVisible() and monotonic() < deadline:
                QTest.qWait(10)
            self.assertTrue(dialog.install.isVisible())
            self.assertFalse(dialog.start.isEnabled())
            dialog.reject()
            self.assertFalse(dialog.selection.attempted)

    def test_login_post_and_selected_archive(self):
        from urllib.parse import parse_qs
        dialog = self.dialog()
        view = dialog.view
        view._url = QUrl(LOGIN)
        form = dict(state='form',action=LOGIN,method='post',user='Callsign',secret='Password',extra=[])
        with patch.object(view,'post') as post:
            dialog.login_status(0,json.dumps(form))
            post.assert_called_once()
            url,data = post.call_args.args
            self.assertEqual(url,LOGIN)
            self.assertEqual(parse_qs(data.decode())['Password'],[dialog.parent().password.text()])
        view._url = QUrl(SELECTOR)
        dialog.login_status(0,json.dumps(dict(state='ready',own='JX1XXX')))
        self.assertTrue(dialog.start.isEnabled())
        with patch.object(view,'lock_input'), patch.object(view,'load') as load, patch.object(view,'runJavaScript') as js:
            dialog.begin()
            js.call_args.args[-1](json.dumps(dict(selector=archive.LIST)))
            load.assert_called_once_with(QUrl(archive.LIST))
            view._url=QUrl(archive.LIST)
            dialog.loaded(True)
            js.call_args.args[-1](json.dumps(dict(rows=[archive.ROW],next='')))
            self.assertEqual(dialog.selection.attempted,{1})
            self.assertNotIn(dialog.parent().password.text(),js.call_args.args[0])
            js.call_args.args[-1](json.dumps(dict(clicked=1,formEvent='submit')))
            dialog.loading()
            dialog.loaded(True)
            self.assertEqual(dialog.stage,'done')
            self.assertFalse(dialog.reason)
            dialog.accept()

