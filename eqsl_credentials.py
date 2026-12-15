"""Local, per-user eQSL credentials. Never fall back to a settings file."""
import ctypes as ct
from ctypes import wintypes as win
import hashlib
import sys

from model import validate_station

AVAILABLE = sys.platform == 'win32'
GENERIC = 1
LOCAL_MACHINE = 2  # current user, this PC, across logon sessions
NOT_FOUND = 1168


def target(call, nickname):
    name = 'PSLog/eQSL.cc/' + validate_station(call, '')
    if nickname.strip():
        name += '#' + hashlib.sha256(nickname.strip().encode('utf-8')).hexdigest()
    return name


class _Credential(ct.Structure):
    _fields_ = [
        ('Flags', win.DWORD), ('Type', win.DWORD), ('TargetName', win.LPWSTR),
        ('Comment', win.LPWSTR), ('LastWritten', win.FILETIME),
        ('CredentialBlobSize', win.DWORD), ('CredentialBlob', ct.c_void_p),
        ('Persist', win.DWORD), ('AttributeCount', win.DWORD),
        ('Attributes', ct.c_void_p), ('TargetAlias', win.LPWSTR), ('UserName', win.LPWSTR),
    ]


def _api():
    lib = ct.WinDLL('advapi32.dll', use_last_error=True)
    ptr = ct.POINTER(_Credential)
    lib.CredReadW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, ct.POINTER(ptr)]
    lib.CredWriteW.argtypes = [ptr, win.DWORD]
    lib.CredDeleteW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD]
    lib.CredFree.argtypes = [ct.c_void_p]
    lib.CredFree.restype = None
    return lib


def read(name):
    lib = _api()
    ptr = ct.POINTER(_Credential)()
    if not lib.CredReadW(name, GENERIC, 0, ct.byref(ptr)):
        error = ct.get_last_error()
        if error == NOT_FOUND:
            return ''
        raise ct.WinError(error)
    try:
        value = ptr.contents
        if not value.CredentialBlob or not value.CredentialBlobSize:
            return ''
        return ct.string_at(value.CredentialBlob, value.CredentialBlobSize).decode('utf-16-le')
    finally:
        lib.CredFree(ptr)


def save(name, call, password):
    if not password:
        raise ValueError('empty password')
    buf = ct.create_string_buffer(password.encode('utf-16-le'))
    try:
        item = _Credential(Type=GENERIC, TargetName=name, UserName=validate_station(call, ''),
                           Persist=LOCAL_MACHINE, CredentialBlob=ct.addressof(buf),
                           CredentialBlobSize=ct.sizeof(buf)-1)
        if not _api().CredWriteW(ct.byref(item), 0):
            raise ct.WinError(ct.get_last_error())
    finally:
        ct.memset(buf, 0, ct.sizeof(buf))


def delete(name):
    if not _api().CredDeleteW(name, GENERIC, 0):
        error = ct.get_last_error()
        if error != NOT_FOUND:
            raise ct.WinError(error)
