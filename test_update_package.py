import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from storage import StorageError
from update_package import (
    inspect_update,is_newer,REQUIRED_MANAGED_ROOTS,
    LEGACY_MANAGED_ROOTS_1042,LEGACY_MANAGED_ROOTS_1041,
    MANIFEST_PATH,LEGACY_MANIFEST_PATH,VERSIONUP_PATH,
    VERSIONUP_FORMAT_NAME,VERSIONUP_FORMAT_VERSION,
)


class UpdatePackageTests(unittest.TestCase):
    def make_zip(self, root, version='1.043', extra=None, corrupt_hash=False,
                 managed_roots=REQUIRED_MANAGED_ROOTS, legacy=False):
        root=Path(root);path=root/'update.zip'
        if managed_roots==REQUIRED_MANAGED_ROOTS:
            payload={
                'pslog.exe':b'MZ new pslog',
                'exec/PSLogUpdater.exe':b'MZ new updater',
                '_internal/a.dat':b'internal',
                'meta/BUILD_INFO.json':b'{}',
            }
            dirs=('PSLog/docs/',)
            manifest_path=MANIFEST_PATH
        else:
            payload={
                'pslog.exe':b'MZ new pslog',
                '_internal/a.dat':b'internal',
                'USER_GUIDE.txt':b'guide',
                'SAVE_LOCATION.md':b'save',
                'WINDOWS_CHECKLIST.txt':b'check',
                'BUILD_INFO.json':b'{}',
            }
            if managed_roots==LEGACY_MANAGED_ROOTS_1041:
                payload['PSLogUpdater.exe']=b'MZ old-root updater'
            else:
                payload['exec/PSLogUpdater.exe']=b'MZ updater'
            dirs=()
            manifest_path=LEGACY_MANIFEST_PATH
        if extra:payload.update(extra)
        hashes={k:hashlib.sha256(v).hexdigest() for k,v in payload.items()}
        if corrupt_hash:hashes['pslog.exe']='0'*64
        manifest={
            'format':'PSLog update package','format_version':1,'product':'PSLog',
            'version':version,'packaged_utc':'2026-09-19T00:00:00+00:00',
            'managed_roots':list(managed_roots),
            'preserve':['config/','logbook/','logbook_flr/','bak/','output/'],'files':hashes,
        }
        with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
            for d in dirs:z.writestr(d,b'')
            for name,data in payload.items():z.writestr('PSLog/'+name,data)
            z.writestr(manifest_path,json.dumps(manifest).encode())
        return path

    def test_large_member_streams_once_and_corrupt_crc_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.make_zip(d, extra={'_internal/qt.dll': b'x' * (3*1024*1024)})
            progress = []
            info = inspect_update(path, progress=lambda done,total: progress.append(done))
            self.assertIn('_internal/qt.dll', info.files)
            self.assertGreaterEqual(len(progress), len(info.files)+2)
            # Break just the central directory CRC, leaving the payload
            # and its SHA-256 intact. SHA-256 alone would still pass.
            data = bytearray(path.read_bytes())
            index = data.rindex(b'PSLog/_internal/qt.dll')-46
            self.assertEqual(data[index:index+4], b'PK\x01\x02')
            data[index+16] ^= 1
            path.write_bytes(data)
            with self.assertRaises(StorageError):
                inspect_update(path)

    def test_decimal_version_order(self):
        self.assertTrue(is_newer('1.041','1.04'))
        self.assertTrue(is_newer('1.042','1.041'))
        self.assertTrue(is_newer('1.043','1.042'))
        self.assertTrue(is_newer('1.044','1.043'))
        self.assertTrue(is_newer('1.05','1.049'))
        self.assertTrue(is_newer('1.051','1.05'))
        self.assertTrue(is_newer('1.052','1.051'))
        self.assertTrue(is_newer('1.055','1.052'))
        self.assertTrue(is_newer('1.10','1.078'))
        self.assertTrue(is_newer('1.101','1.10'))
        self.assertFalse(is_newer('1.078','1.10'))
        self.assertTrue(is_newer('1.13','1.12'))
        self.assertTrue(is_newer('1.15','1.14'))
        self.assertTrue(is_newer('1.131','1.13'))
        self.assertFalse(is_newer('1.12','1.13'))
        self.assertFalse(is_newer('1.043','1.043'))
        self.assertFalse(is_newer('1.04','1.043'))

    def test_valid_new_layout_and_forward_only(self):
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d,'1.044')
            info=inspect_update(p,'1.043',True)
            self.assertEqual(info.version,'1.044')
            self.assertEqual(info.manifest_logical,'meta/PSLOG_UPDATE_INFO.json')
            with self.assertRaisesRegex(StorageError,'同じ'):
                inspect_update(p,'1.044',True)
            with self.assertRaisesRegex(StorageError,'戻すことはできません'):
                inspect_update(p,'1.05',True)

    def test_legacy_1042_and_1041_layouts_remain_readable(self):
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d,managed_roots=LEGACY_MANAGED_ROOTS_1042)
            info=inspect_update(p)
            self.assertEqual(info.version,'1.043');self.assertEqual(info.manifest_logical,'PSLOG_UPDATE_INFO.json')
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d,managed_roots=LEGACY_MANAGED_ROOTS_1041)
            self.assertEqual(inspect_update(p).version,'1.043')

    def test_new_layout_requires_explicit_empty_docs_directory(self):
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d)
            with zipfile.ZipFile(p,'r') as zin:
                items=[(i,zin.read(i.filename) if not i.is_dir() else b'') for i in zin.infolist() if i.filename!='PSLog/docs/']
            with zipfile.ZipFile(p,'w',zipfile.ZIP_DEFLATED) as zout:
                for i,data in items:
                    zout.writestr(i,data)
            with self.assertRaisesRegex(StorageError,'docs'):
                inspect_update(p)

    def test_tamper_and_user_data_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d,corrupt_hash=True)
            with self.assertRaisesRegex(StorageError,'一致しません'):
                inspect_update(p)
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d,extra={'config/conf.cfg':b'private'})
            with self.assertRaisesRegex(StorageError,'利用者データ'):
                inspect_update(p)
        with tempfile.TemporaryDirectory() as d:
            p=self.make_zip(d,extra={'logbook_flr/free.txt':b'private'})
            with self.assertRaisesRegex(StorageError,'利用者データ'):
                inspect_update(p)

    def test_versionup_manifest_allows_future_managed_folder_and_root_exe(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);path=root/'future.zip'
            payload={
                'pslog.exe':b'MZ pslog',
                '_internal/a.dat':b'internal',
                'exec/PSLogUpdater.exe':b'MZ updater',
                'dll/helper.dll':b'dll bytes',
                'ToolHelper.exe':b'MZ helper',
                'meta/BUILD_INFO.json':b'{}',
            }
            hashes={k:hashlib.sha256(v).hexdigest() for k,v in payload.items()}
            manifest={
                'format':VERSIONUP_FORMAT_NAME,'format_version':VERSIONUP_FORMAT_VERSION,'product':'PSLog',
                'version':'1.16','packaged_utc':'2026-09-30T00:00:00+00:00',
                'managed_roots':['pslog.exe','_internal','exec','dll','ToolHelper.exe','meta'],
                'remove_roots':['old_runtime'],'files':hashes,
            }
            with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
                for name,data in payload.items():z.writestr('PSLog/'+name,data)
                z.writestr(VERSIONUP_PATH,json.dumps(manifest).encode())
            info=inspect_update(path)
            self.assertEqual(info.manifest_kind,'versionup')
            self.assertIn('dll',info.managed_roots);self.assertIn('ToolHelper.exe',info.managed_roots)
            self.assertEqual(info.remove_roots,('old_runtime',))

    def test_versionup_rejects_user_data_and_non_exe_root_file(self):
        def build(extra_name,managed):
            root=Path(self._testMethodName+'-tmp')
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);path=root/'bad.zip'
            payload={'pslog.exe':b'MZ','_internal/a':b'a','meta/BUILD_INFO.json':b'{}','config/conf.cfg':b'private'}
            hashes={k:hashlib.sha256(v).hexdigest() for k,v in payload.items()}
            manifest={'format':VERSIONUP_FORMAT_NAME,'format_version':VERSIONUP_FORMAT_VERSION,'product':'PSLog','version':'1.16','packaged_utc':'x','managed_roots':['pslog.exe','_internal','meta','config'],'remove_roots':[],'files':hashes}
            with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
                for name,data in payload.items():z.writestr('PSLog/'+name,data)
                z.writestr(VERSIONUP_PATH,json.dumps(manifest).encode())
            with self.assertRaisesRegex(StorageError,'利用者データ'):
                inspect_update(path)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);path=root/'badroot.zip'
            payload={'pslog.exe':b'MZ','_internal/a':b'a','meta/BUILD_INFO.json':b'{}','helper.dll':b'dll'}
            hashes={k:hashlib.sha256(v).hexdigest() for k,v in payload.items()}
            manifest={'format':VERSIONUP_FORMAT_NAME,'format_version':VERSIONUP_FORMAT_VERSION,'product':'PSLog','version':'1.16','packaged_utc':'x','managed_roots':['pslog.exe','_internal','meta','helper.dll'],'remove_roots':[],'files':hashes}
            with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
                for name,data in payload.items():z.writestr('PSLog/'+name,data)
                z.writestr(VERSIONUP_PATH,json.dumps(manifest).encode())
            with self.assertRaisesRegex(StorageError,'EXE'):
                inspect_update(path)


if __name__=='__main__':unittest.main()
