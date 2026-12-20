# SPDX-License-Identifier: GPL-3.0-only
"""The graphics cards of this PC, in the order Windows (and FFmpeg's d3d11va device number) counts them."""
import contextlib
import ctypes
import re
import sys
import uuid
from ctypes import wintypes

_kind = {}                     # id -> built in? (asking takes a moment, and it never changes)
VENDORS = {0x1002: "amf", 0x10DE: "nvenc", 0x8086: "qsv"}       # whose video encoder FFmpeg calls what


class _Desc1(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar * 128), ("vendor", wintypes.UINT), ("device", wintypes.UINT),
                ("subsys", wintypes.UINT), ("rev", wintypes.UINT), ("vram", ctypes.c_size_t),
                ("sysmem", ctypes.c_size_t), ("shared", ctypes.c_size_t), ("luid", ctypes.c_longlong),
                ("flags", wintypes.UINT)]


def _call(obj, index, *args, types=()):
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])(obj, *args)


def _built_in(card):
    """True if the card shares the PC's memory, as graphics inside a processor do."""
    dev, info = ctypes.c_void_p(), (wintypes.UINT * 8)()         # D3D11_FEATURE_DATA_D3D11_OPTIONS2
    create = ctypes.WinDLL("d3d11").D3D11CreateDevice
    create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
                       wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    if create(card, 0, None, 0, None, 0, 7, ctypes.byref(dev), None, None) < 0:
        return False
    ok = _call(dev, 33, 14, ctypes.byref(info), 32, types=(ctypes.c_int, ctypes.c_void_p, wintypes.UINT)) >= 0
    _call(dev, 2)
    return ok and bool(info[7])


def list_gpus():
    """[dict(index, id, name, vram, kind, built_in, luid)] of the cards with a video encoder FFmpeg knows.
    Dedicated cards come first, then the one with the most memory.

    id stays the same when the order changes (a monitor plugged elsewhere, a restart); index does not. A
    virtual monitor makes Windows list a card twice: only its first entry is kept."""
    if sys.platform != "win32":
        return []
    found, factory = [], ctypes.c_void_p()
    try:
        iid = uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le        # IDXGIFactory1
        if ctypes.WinDLL("dxgi").CreateDXGIFactory1(iid, ctypes.byref(factory)) < 0:
            return []
        for i in range(16):
            card, d = ctypes.c_void_p(), _Desc1()
            if _call(factory, 12, i, ctypes.byref(card), types=(wintypes.UINT, ctypes.c_void_p)) < 0:
                break
            ok = _call(card, 10, ctypes.byref(d), types=(ctypes.c_void_p,)) >= 0
            gid = f"{d.vendor:04x}:{d.device:04x}:{d.subsys:08x}"
            if ok and not d.flags & 2 and d.vendor in VENDORS and all(g["id"] != gid for g in found):
                if gid not in _kind:
                    _kind[gid] = _built_in(card)
                found.append(dict(index=i, id=gid, name=d.name, vram=d.vram, kind=VENDORS[d.vendor],
                                  built_in=_kind[gid],
                                  luid=f"0x{d.luid >> 32 & 0xFFFFFFFF:08x}_0x{d.luid & 0xFFFFFFFF:08x}"))
            _call(card, 2)
        _call(factory, 2)
    except (OSError, AttributeError, ValueError):
        return []
    return sorted(found, key=lambda g: (g["built_in"], -g["vram"]))


class _Display(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("name", wintypes.WCHAR * 32), ("text", wintypes.WCHAR * 128),
                ("flags", wintypes.DWORD), ("id", wintypes.WCHAR * 128), ("key", wintypes.WCHAR * 128)]


def label(g):
    return f"{g['name']} · " + ("built-in" if g["built_in"] else "dedicated")


def screen_gpus():
    """[((x, y) of the screen's top left corner in real pixels, list_gpus() id of its card, is main screen)]"""
    out = []
    if sys.platform != "win32":
        return out
    user = ctypes.WinDLL("user32")
    for i in range(64):
        d = _Display(cb=ctypes.sizeof(_Display))
        if not user.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            break
        mode = (ctypes.c_byte * 220)()                       # DEVMODEW: size at 68, position at 76
        ctypes.c_ushort.from_buffer(mode, 68).value = 220
        if d.flags & 1 and user.EnumDisplaySettingsW(d.name, -1, ctypes.byref(mode)):
            x, y = (ctypes.c_long.from_buffer(mode, o).value for o in (76, 80))
            m = re.search(r"VEN_(\w{4})&DEV_(\w{4})&SUBSYS_(\w{8})", d.id)
            out.append(((x, y), ":".join(m.groups()).lower() if m else d.id, bool(d.flags & 4)))
    return out


def drawing_corner(x, y, gid=""):
    """Where a window must start so that OpenGL draws on the wanted card: the corner of a screen of that card.

    Windows gives a window the card of the screen it starts on, and the window keeps it when it is moved.
    x, y: the screen it is meant for. gid: list_gpus() id, or "" for that screen's own card. None: there is
    nothing to choose (one card drives all screens), or no screen is connected to the wanted card."""
    screens = screen_gpus()
    if len({c for _p, c, _m in screens}) < 2:
        return None
    own = next((c for p, c, _m in screens if p == (x, y)), None)
    want = gid or own
    if own == want:
        return (x, y)
    return next((p for p, c, _m in sorted(screens, key=lambda s: not s[2]) if c == want), None)


class _Create(ctypes.Structure):                             # CREATESTRUCTW
    _fields_ = [("param", ctypes.c_void_p), ("inst", ctypes.c_void_p), ("menu", ctypes.c_void_p),
                ("parent", ctypes.c_void_p), ("h", ctypes.c_int), ("w", ctypes.c_int), ("y", ctypes.c_int),
                ("x", ctypes.c_int), ("style", ctypes.c_long), ("name", ctypes.c_void_p), ("cls", ctypes.c_void_p),
                ("ex", wintypes.DWORD)]


class _CreateWnd(ctypes.Structure):
    _fields_ = [("cs", ctypes.POINTER(_Create)), ("after", ctypes.c_void_p)]


@contextlib.contextmanager
def windows_start_at(x, y):
    """Meanwhile, every window this thread makes starts on the screen at x, y.

    Qt prepares OpenGL on hidden helper windows of its own, always on the main screen. If the real window is
    on a screen of another card, the two do not fit and AMD's driver (atio6axx.dll) crashes."""
    user = ctypes.WinDLL("user32")
    proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
    user.SetWindowsHookExW.restype = ctypes.c_void_p
    user.SetWindowsHookExW.argtypes = [ctypes.c_int, proc, ctypes.c_void_p, wintypes.DWORD]
    user.CallNextHookEx.restype = ctypes.c_ssize_t
    user.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
    user.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

    def on_event(code, wp, lp):
        if code == 3:                                        # HCBT_CREATEWND
            c = ctypes.cast(lp, ctypes.POINTER(_CreateWnd)).contents.cs.contents
            if not c.style & 0x40000000:                     # not a child window
                c.x, c.y = x + 50, y + 50
                if c.w < 0:                                  # "default size" only goes with "default place"
                    c.w = c.h = 200
        return user.CallNextHookEx(None, code, wp, lp)
    keep = proc(on_event)
    hook = user.SetWindowsHookExW(5, keep, None, ctypes.WinDLL("kernel32").GetCurrentThreadId())
    try:
        yield
    finally:
        if hook:
            user.UnhookWindowsHookEx(hook)
