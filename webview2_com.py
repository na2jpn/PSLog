"""Small Win64 COM binding for WebView2. No Python.NET or installed build tools.

Slots and interface IDs follow Microsoft.Web.WebView2 1.0.2903.40 WebView2.h.
Keep the callback vtables alive even if the dialog closes during an async call.
"""
import ctypes as c
from contextlib import contextmanager
from uuid import UUID

P, W, INT, U64 = c.c_void_p, c.c_wchar_p, c.c_int32, c.c_uint64
WIN = getattr(c, 'WINFUNCTYPE', c.CFUNCTYPE)
GUID = c.c_ubyte * 16
UNKNOWN = UUID('00000000-0000-0000-c000-000000000046').bytes_le


def check(hr):
    if hr < 0:
        raise OSError('WebView2 0x%08X' % (hr & 0xffffffff))


def call(ptr, slot, types=(), *args):
    if not ptr:
        raise RuntimeError('WebView2 object unavailable')
    table = c.cast(ptr, c.POINTER(c.POINTER(P))).contents
    method = WIN(INT, P, *types)(table[slot])
    return method(ptr, *args)


def get(ptr, slot, kind=P):
    result = kind()
    check(call(ptr, slot, (P,), c.byref(result)))
    return result.value


def string(ptr, slot):
    address = get(ptr, slot)
    if not address:
        return ''
    try:
        return c.wstring_at(address)
    finally:
        c.windll.ole32.CoTaskMemFree(P(address))


@contextmanager
def owned(ptr):
    try:
        yield ptr
    finally:
        if ptr:
            call(ptr, 2)


def interface(ptr, iid):
    obj = P()
    guid = GUID.from_buffer_copy(UUID(iid).bytes_le)
    check(call(ptr, 0, (P, P), c.byref(guid), c.byref(obj)))
    return owned(obj.value)


# COM owns references after the initiating call returns. All handlers are
# invoked on the GUI STA; late completions see a closed view and do nothing.
_live = {}


@WIN(INT, P, P, c.POINTER(P))
def _query(this, iid, out):
    if not out:
        return -2147467261
    out[0] = None
    if c.string_at(iid, 16) not in (UNKNOWN, _live[this].iid):
        return -2147467262
    _add(this)
    out[0] = this
    return 0


@WIN(c.c_uint32, P)
def _add(this):
    item = _live[this]
    item.refs += 1
    return item.refs


@WIN(c.c_uint32, P)
def _release(this):
    item = _live[this]
    item.refs -= 1
    if not item.refs:
        del _live[this]
    return item.refs


def _invoke(this, first, second):
    item = _live[this]
    try:
        item.fn(first, second)
    except Exception:
        item.failed()
        return -2147467259
    return 0


_event = WIN(INT, P, P, P)(_invoke)
_complete = WIN(INT, P, INT, P)(_invoke)


class Handler:
    def __init__(self, iid, fn, failed, event):
        self.iid = UUID(iid).bytes_le
        self.fn, self.failed, self.refs = fn, failed, 1
        self.table = (P * 4)(*(c.cast(fn, P) for fn in
                               (_query, _add, _release, _event if event else _complete)))
        self.vptr = P(c.addressof(self.table))


@contextmanager
def handler(iid, fn, failed, *, event=False):
    item = Handler(iid, fn, failed, event)
    address = c.addressof(item.vptr)
    _live[address] = item
    try:
        yield address
    finally:
        _release(address)
