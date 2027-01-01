"""
My Computer — Zero-Dependency Windows Screen Capture & GDI+ JPEG Streamer.
Uses native Win32 user32/gdi32/gdiplus/ole32 via ctypes (no Pillow/mss/numpy required),
so it runs seamlessly inside the standalone embedded Python runtime.
Strictly silent: zero audio APIs.
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import atexit
import ctypes
import ctypes.wintypes as wt
import platform
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

IS_WINDOWS = platform.system() == "Windows"

_gdiplus_lock = threading.Lock()
_gdiplus_token: Optional[ctypes.c_size_t] = None
_capture_lock = threading.Lock()
_last_frame_key: Tuple[int, int, int, bool] = (-99, 0, 0, False)
_last_frame_ts: float = 0.0
_last_frame_bytes: bytes = b""
_last_frame_meta: Dict[str, Any] = {}
_CACHE_TTL_SEC = 0.008  # 8ms coalescing (~120 FPS cap)

_mon_cache_lock = threading.Lock()
_mon_cache_ts: float = 0.0
_mon_cache_list: List[Dict[str, Any]] = []
_MON_CACHE_TTL_SEC = 3.0

_gdi_hdc_screen: Any = None
_gdi_hdc_mem: Any = None
_gdi_hbmp_cache: Dict[Tuple[int, int], Any] = {}
_GDI_HBMP_CACHE_MAX = 3

_ticket_lock = threading.Lock()
# Maps ticket -> (sliding_exp_monotonic, created_at_monotonic, peer_id, scope)
_screen_tickets: Dict[str, Tuple[float, float, str, str]] = {}
_TICKET_TTL_SEC = 600.0
_TICKET_MAX_TTL_SEC = 1800.0


def issue_screen_ticket(peer_id: str = "", scope: str = "stream") -> str:
    """Issue a short-lived, scoped ticket ('stream' read-only or 'cmd' mirror-only) with absolute max TTL."""
    now = time.monotonic()
    tok = secrets.token_hex(16)
    pid = str(peer_id or "").strip()
    sc = "cmd" if scope == "cmd" else "stream"
    with _ticket_lock:
        expired = [
            k for k, (exp, created, _p, _s) in _screen_tickets.items()
            if exp <= now or (created + _TICKET_MAX_TTL_SEC) <= now
        ]
        for k in expired:
            _screen_tickets.pop(k, None)
        if len(_screen_tickets) >= 32:
            oldest = min(_screen_tickets, key=lambda k: _screen_tickets[k][0])
            _screen_tickets.pop(oldest, None)
        _screen_tickets[tok] = (now + _TICKET_TTL_SEC, now, pid, sc)
    return tok


def verify_screen_ticket(ticket: str, required_scope: str = "stream") -> bool:
    if not ticket:
        return False
    now = time.monotonic()
    req_sc = "cmd" if required_scope == "cmd" else "stream"
    with _ticket_lock:
        entry = _screen_tickets.get(ticket)
        if entry is None:
            return False
        exp, created, pid, sc = entry
        abs_exp = created + _TICKET_MAX_TTL_SEC
        if exp <= now or abs_exp <= now:
            _screen_tickets.pop(ticket, None)
            return False
        if sc != req_sc:
            return False
        new_exp = min(now + _TICKET_TTL_SEC, abs_exp)
        _screen_tickets[ticket] = (new_exp, created, pid, sc)
        return True


def resolve_screen_ticket_peer(ticket: str, required_scope: Optional[str] = None) -> str:
    if not ticket:
        return ""
    now = time.monotonic()
    with _ticket_lock:
        entry = _screen_tickets.get(ticket)
        if entry is None:
            return ""
        exp, created, pid, sc = entry
        if exp <= now or (created + _TICKET_MAX_TTL_SEC) <= now:
            _screen_tickets.pop(ticket, None)
            return ""
        if required_scope is not None and sc != required_scope:
            return ""
        return str(pid or "")


def revoke_screen_tickets_for_peer(peer_id: str) -> int:
    pid = str(peer_id or "").strip()
    if not pid:
        return 0
    with _ticket_lock:
        to_remove = [k for k, (_exp, _c, p, _s) in _screen_tickets.items() if p == pid]
        for k in to_remove:
            _screen_tickets.pop(k, None)
        return len(to_remove)


def _release_gdi_cache() -> None:
    global _gdi_hdc_screen, _gdi_hdc_mem
    if not IS_WINDOWS:
        return
    try:
        for hbmp in list(_gdi_hbmp_cache.values()):
            if hbmp:
                gdi32.DeleteObject(hbmp)
        _gdi_hbmp_cache.clear()
        if _gdi_hdc_mem:
            gdi32.DeleteDC(_gdi_hdc_mem)
        if _gdi_hdc_screen:
            user32.ReleaseDC(None, _gdi_hdc_screen)
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at screen_stream.py:128: %s", type(_exc).__name__, _exc)
    _gdi_hdc_screen = None
    _gdi_hdc_mem = None


atexit.register(_release_gdi_cache)

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    gdiplus = ctypes.windll.gdiplus
    ole32 = ctypes.windll.ole32
    kernel32 = ctypes.windll.kernel32

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at screen_stream.py:148: %s", type(_exc).__name__, _exc)

    SRCCOPY = 0x00CC0020
    CAPTUREBLT = 0x40000000
    COLORONCOLOR = 3
    HALFTONE = 4
    CURSOR_SHOWING = 0x00000001
    DI_NORMAL = 0x0003
    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    SM_CXVIRTUALSCREEN = 78
    SM_CYVIRTUALSCREEN = 79
    MONITORINFOF_PRIMARY = 1

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def _make_guid(d1: int, d2: int, d3: int, d4: Tuple[int, ...]) -> GUID:
        return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))

    # GDI+ built-in JPEG Encoder CLSID: {557CF401-1A04-11D3-9A73-0000F81EF32E}
    CLSID_JPEG = _make_guid(0x557CF401, 0x1A04, 0x11D3, (0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E))
    # GDI+ EncoderQuality GUID: {1D5BE4B5-FA4A-452D-9CDD-5DB35105E7EB}
    GUID_ENCODER_QUALITY = _make_guid(0x1D5BE4B5, 0xFA4A, 0x452D, (0x9C, 0xDD, 0x5D, 0xB3, 0x51, 0x05, 0xE7, 0xEB))

    class GdiplusStartupInput(ctypes.Structure):
        _fields_ = [
            ("GdiplusVersion", wt.UINT),
            ("DebugEventCallback", ctypes.c_void_p),
            ("SuppressBackgroundThread", wt.BOOL),
            ("SuppressExternalCodecs", wt.BOOL),
        ]

    class EncoderParameter(ctypes.Structure):
        _fields_ = [
            ("Guid", GUID),
            ("NumberOfValues", wt.ULONG),
            ("Type", wt.ULONG),
            ("Value", ctypes.c_void_p),
        ]

    class EncoderParameters(ctypes.Structure):
        _fields_ = [
            ("Count", wt.UINT),
            ("Parameter", EncoderParameter * 1),
        ]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
            ("szDevice", wt.WCHAR * 32),
        ]

    class CURSORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("flags", wt.DWORD),
            ("hCursor", wt.HANDLE),
            ("ptScreenPos", wt.POINT),
        ]

    class ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wt.BOOL),
            ("xHotspot", wt.DWORD),
            ("yHotspot", wt.DWORD),
            ("hbmMask", wt.HBITMAP),
            ("hbmColor", wt.HBITMAP),
        ]

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM
    )

    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, MONITORENUMPROC, wt.LPARAM]
    user32.EnumDisplayMonitors.restype = wt.BOOL
    user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wt.BOOL
    user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
    user32.GetCursorInfo.restype = wt.BOOL
    user32.GetIconInfo.argtypes = [wt.HICON, ctypes.POINTER(ICONINFO)]
    user32.GetIconInfo.restype = wt.BOOL
    user32.DrawIconEx.argtypes = [
        wt.HDC, ctypes.c_int, ctypes.c_int, wt.HICON,
        ctypes.c_int, ctypes.c_int, wt.UINT, wt.HBRUSH, wt.UINT,
    ]
    user32.DrawIconEx.restype = wt.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteObject.restype = wt.BOOL
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.DeleteDC.restype = wt.BOOL
    gdi32.BitBlt.argtypes = [
        wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD,
    ]
    gdi32.BitBlt.restype = wt.BOOL
    gdi32.StretchBlt.argtypes = [
        wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD,
    ]
    gdi32.StretchBlt.restype = wt.BOOL
    gdi32.SetStretchBltMode.argtypes = [wt.HDC, ctypes.c_int]
    gdi32.SetStretchBltMode.restype = ctypes.c_int
    gdi32.SetBrushOrgEx.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    gdi32.SetBrushOrgEx.restype = wt.BOOL

    gdiplus.GdiplusStartup.argtypes = [
        ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(GdiplusStartupInput), ctypes.c_void_p
    ]
    gdiplus.GdiplusStartup.restype = ctypes.c_int
    gdiplus.GdipCreateBitmapFromHBITMAP.argtypes = [
        wt.HBITMAP, wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)
    ]
    gdiplus.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
    gdiplus.GdipSaveImageToStream.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(EncoderParameters)
    ]
    gdiplus.GdipSaveImageToStream.restype = ctypes.c_int
    gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]
    gdiplus.GdipDisposeImage.restype = ctypes.c_int

    ole32.CreateStreamOnHGlobal.argtypes = [wt.HGLOBAL, wt.BOOL, ctypes.POINTER(ctypes.c_void_p)]
    ole32.CreateStreamOnHGlobal.restype = ctypes.c_long
    ole32.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.HGLOBAL)]
    ole32.GetHGlobalFromStream.restype = ctypes.c_long

    kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalUnlock.restype = wt.BOOL

    _COM_RELEASE_FUNC = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

    def _com_release(ptr: ctypes.c_void_p) -> None:
        if not ptr or not ptr.value:
            return
        try:
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            release_fn = _COM_RELEASE_FUNC(vtable[2])
            release_fn(ptr)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at screen_stream.py:312: %s", type(_exc).__name__, _exc)

    def _ensure_gdiplus() -> bool:
        global _gdiplus_token
        if _gdiplus_token is not None:
            return True
        with _gdiplus_lock:
            if _gdiplus_token is not None:
                return True
            tok = ctypes.c_size_t(0)
            inp = GdiplusStartupInput(1, None, False, False)
            status = gdiplus.GdiplusStartup(ctypes.byref(tok), ctypes.byref(inp), None)
            if status == 0:
                _gdiplus_token = tok
                return True
            return False


def get_virtual_desktop_rect() -> Dict[str, int]:
    if not IS_WINDOWS:
        return {"left": 0, "top": 0, "width": 1920, "height": 1080}
    left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    height = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    return {"left": left, "top": top, "width": width, "height": height}


def list_monitors(force_refresh: bool = False) -> List[Dict[str, Any]]:
    global _mon_cache_ts, _mon_cache_list
    if not IS_WINDOWS:
        return [{"id": 0, "name": "主显示器", "left": 0, "top": 0, "width": 1920, "height": 1080, "primary": True}]
    now = time.monotonic()
    with _mon_cache_lock:
        if not force_refresh and _mon_cache_list and (now - _mon_cache_ts) < _MON_CACHE_TTL_SEC:
            return [dict(m) for m in _mon_cache_list]
    raw_monitors: List[Dict[str, Any]] = []

    def _cb(hmon: int, hdc: int, lprc: Any, lparam: int) -> bool:
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            w = max(1, int(r.right - r.left))
            h = max(1, int(r.bottom - r.top))
            primary = bool(mi.dwFlags & MONITORINFOF_PRIMARY)
            raw_monitors.append({
                "device": mi.szDevice,
                "left": int(r.left),
                "top": int(r.top),
                "width": w,
                "height": h,
                "primary": primary,
            })
        return True

    cb = MONITORENUMPROC(_cb)
    user32.EnumDisplayMonitors(None, None, cb, 0)
    if not raw_monitors:
        v = get_virtual_desktop_rect()
        raw_monitors.append({
            "device": "DISPLAY1",
            "left": v["left"],
            "top": v["top"],
            "width": v["width"],
            "height": v["height"],
            "primary": True,
        })
    # Primary monitor first, then left-to-right
    raw_monitors.sort(key=lambda m: (0 if m["primary"] else 1, m["left"], m["top"]))
    out: List[Dict[str, Any]] = []
    for idx, m in enumerate(raw_monitors):
        label = f"主屏 ({m['width']}×{m['height']})" if m["primary"] else f"屏幕 {idx + 1} ({m['width']}×{m['height']})"
        out.append({
            "id": idx,
            "name": label,
            "left": m["left"],
            "top": m["top"],
            "width": m["width"],
            "height": m["height"],
            "primary": m["primary"],
        })
    with _mon_cache_lock:
        _mon_cache_list = out
        _mon_cache_ts = time.monotonic()
    return [dict(m) for m in out]


def _draw_cursor_on_dc(
    hdc_mem: Any,
    mon_left: int,
    mon_top: int,
    mon_w: int,
    mon_h: int,
    out_w: int,
    out_h: int,
) -> None:
    ci = CURSORINFO()
    ci.cbSize = ctypes.sizeof(CURSORINFO)
    if not user32.GetCursorInfo(ctypes.byref(ci)):
        return
    if not (ci.flags & CURSOR_SHOWING) or not ci.hCursor:
        return
    cx = int(ci.ptScreenPos.x)
    cy = int(ci.ptScreenPos.y)
    if not (mon_left <= cx < mon_left + mon_w and mon_top <= cy < mon_top + mon_h):
        return
    hx = 0
    hy = 0
    ii = ICONINFO()
    if user32.GetIconInfo(ci.hCursor, ctypes.byref(ii)):
        hx = int(ii.xHotspot)
        hy = int(ii.yHotspot)
        if ii.hbmMask:
            gdi32.DeleteObject(ii.hbmMask)
        if ii.hbmColor:
            gdi32.DeleteObject(ii.hbmColor)
    scale_x = out_w / float(max(1, mon_w))
    scale_y = out_h / float(max(1, mon_h))
    dx = int(round((cx - hx - mon_left) * scale_x))
    dy = int(round((cy - hy - mon_top) * scale_y))
    user32.DrawIconEx(hdc_mem, dx, dy, ci.hCursor, 0, 0, 0, None, DI_NORMAL)


def capture_jpeg(
    monitor_idx: int = 0,
    max_width: int = 1280,
    quality: int = 65,
    show_cursor: bool = True,
    force_fresh: bool = False,
) -> Tuple[Optional[bytes], Dict[str, Any]]:
    """Capture the requested monitor (or -1 for all monitors) and encode as JPEG bytes."""
    global _last_frame_key, _last_frame_ts, _last_frame_bytes, _last_frame_meta
    if not IS_WINDOWS:
        return None, {"error": "windows_only"}

    max_w = max(320, min(int(max_width), 2560))
    qual = max(25, min(int(quality), 92))
    mon_idx = int(monitor_idx)
    key = (mon_idx, max_w, qual, bool(show_cursor))
    now = time.monotonic()

    with _capture_lock:
        if (
            not force_fresh
            and _last_frame_bytes
            and _last_frame_key == key
            and (now - _last_frame_ts) < _CACHE_TTL_SEC
        ):
            return _last_frame_bytes, dict(_last_frame_meta)

        # v2.2.0: Prefer DXGI Desktop Duplication hardware capture for the primary physical monitor.
        # For virtual/extended monitors (mon_idx > 0), use GDI BitBlt/StretchBlt with SRCCOPY so the
        # full composed desktop is cleanly overwritten every frame (prevents blank screen + cursor trails).
        if mon_idx == 0:
            try:
                from dxgi_capture import capture_jpeg_dxgi
                mons = list_monitors()
                rect = mons[mon_idx] if mon_idx < len(mons) else None
                t_rect = (
                    (int(rect["left"]), int(rect["top"]), int(rect["left"]) + int(rect["width"]), int(rect["top"]) + int(rect["height"]))
                    if rect else None
                )
                dx_timeout = 0 if (_last_frame_bytes and _last_frame_key == key) else 6
                dx_jpg, dx_meta = capture_jpeg_dxgi(
                    monitor_idx=mon_idx,
                    max_width=max_w,
                    quality=qual,
                    timeout_ms=dx_timeout,
                    target_rect=t_rect,
                    show_cursor=show_cursor,
                    cursor_drawer=_draw_cursor_on_dc,
                )
                if dx_jpg:
                    if not rect:
                        rect = {"left": 0, "top": 0, "width": dx_meta.get("srcWidth", 0), "height": dx_meta.get("srcHeight", 0)}
                    meta = {
                        "backend": "dxgi",
                        "monitor": mon_idx,
                        "monLeft": int(rect.get("left", 0)),
                        "monTop": int(rect.get("top", 0)),
                        "monWidth": int(rect.get("width", dx_meta.get("srcWidth", 0))),
                        "monHeight": int(rect.get("height", dx_meta.get("srcHeight", 0))),
                        "outWidth": int(dx_meta.get("width", 0)),
                        "outHeight": int(dx_meta.get("height", 0)),
                        "bytes": len(dx_jpg),
                        "captureMs": int(round(float(dx_meta.get("captureMs", 0)))),
                        "reused": bool(dx_meta.get("reused", False)),
                    }
                    _last_frame_key = key
                    _last_frame_ts = time.monotonic()
                    _last_frame_bytes = dx_jpg
                    _last_frame_meta = meta
                    return dx_jpg, dict(meta)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at screen_stream.py:507: %s", type(_exc).__name__, _exc)

        if not _ensure_gdiplus():
            return None, {"error": "gdiplus_init_failed"}

        t0 = time.perf_counter()
        if mon_idx < 0:
            rect = get_virtual_desktop_rect()
        else:
            mons = list_monitors()
            if mon_idx >= len(mons):
                mon_idx = 0
            rect = mons[mon_idx]

        src_l = int(rect["left"])
        src_t = int(rect["top"])
        src_w = max(1, int(rect["width"]))
        src_h = max(1, int(rect["height"]))

        if src_w > max_w:
            scale = max_w / float(src_w)
            out_w = max(2, int(round(src_w * scale)) & ~1)
            out_h = max(2, int(round(src_h * scale)) & ~1)
        else:
            out_w = src_w
            out_h = src_h

        global _gdi_hdc_mem
        hdc_screen = None
        old_bmp = None
        gp_bmp = ctypes.c_void_p(0)
        istream = ctypes.c_void_p(0)
        jpeg_bytes: Optional[bytes] = None
        err = ""
        try:
            # Win32 GetDC(None) is thread-affine; acquire/release per call so exited
            # ThreadingHTTPServer worker threads never leave a dead HDC in cache.
            hdc_screen = user32.GetDC(None)
            if not hdc_screen:
                return None, {"error": "get_dc_failed"}
            if not _gdi_hdc_mem:
                _release_gdi_cache()
                _gdi_hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
                if not _gdi_hdc_mem:
                    _release_gdi_cache()
                    return None, {"error": "create_dc_failed"}

            size_key = (out_w, out_h)
            hbmp = _gdi_hbmp_cache.get(size_key)
            if not hbmp:
                while len(_gdi_hbmp_cache) >= _GDI_HBMP_CACHE_MAX:
                    oldest_key = next(iter(_gdi_hbmp_cache))
                    old_cached = _gdi_hbmp_cache.pop(oldest_key, None)
                    if old_cached:
                        try:
                            gdi32.DeleteObject(old_cached)
                        except Exception as _exc:
                            _mc_logger.debug("suppressed %s at screen_stream.py:564: %s", type(_exc).__name__, _exc)
                hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, out_w, out_h)
                if not hbmp:
                    _release_gdi_cache()
                    return None, {"error": "create_bitmap_failed"}
                _gdi_hbmp_cache[size_key] = hbmp

            hdc_mem = _gdi_hdc_mem
            old_bmp = gdi32.SelectObject(hdc_mem, hbmp)

            if out_w == src_w and out_h == src_h:
                ok_blt = gdi32.BitBlt(
                    hdc_mem, 0, 0, out_w, out_h,
                    hdc_screen, src_l, src_t, SRCCOPY,
                )
            else:
                # Use COLORONCOLOR for real-time low-latency downscaling (avoids HALFTONE ~130ms CPU stall)
                gdi32.SetStretchBltMode(hdc_mem, COLORONCOLOR)
                ok_blt = gdi32.StretchBlt(
                    hdc_mem, 0, 0, out_w, out_h,
                    hdc_screen, src_l, src_t, src_w, src_h, SRCCOPY,
                )
            if not ok_blt:
                _release_gdi_cache()
                return None, {"error": "bitblt_failed"}

            if show_cursor:
                try:
                    _draw_cursor_on_dc(hdc_mem, src_l, src_t, src_w, src_h, out_w, out_h)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at screen_stream.py:594: %s", type(_exc).__name__, _exc)

            # Deselect bitmap before handing HBITMAP to GDI+
            gdi32.SelectObject(hdc_mem, old_bmp)
            old_bmp = None

            st = gdiplus.GdipCreateBitmapFromHBITMAP(hbmp, None, ctypes.byref(gp_bmp))
            if st != 0 or not gp_bmp.value:
                return None, {"error": f"gdip_bitmap_failed_{st}"}

            hr = ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(istream))
            if hr != 0 or not istream.value:
                return None, {"error": f"create_stream_failed_{hr}"}

            q_val = wt.ULONG(qual)
            enc_params = EncoderParameters()
            enc_params.Count = 1
            enc_params.Parameter[0].Guid = GUID_ENCODER_QUALITY
            enc_params.Parameter[0].NumberOfValues = 1
            enc_params.Parameter[0].Type = 4  # EncoderParameterValueTypeLong
            enc_params.Parameter[0].Value = ctypes.addressof(q_val)

            st_save = gdiplus.GdipSaveImageToStream(
                gp_bmp, istream, ctypes.byref(CLSID_JPEG), ctypes.byref(enc_params)
            )
            if st_save != 0:
                return None, {"error": f"gdip_save_failed_{st_save}"}

            hglobal = wt.HGLOBAL(0)
            hr_h = ole32.GetHGlobalFromStream(istream, ctypes.byref(hglobal))
            if hr_h != 0 or not hglobal.value:
                return None, {"error": "get_hglobal_failed"}

            sz = int(kernel32.GlobalSize(hglobal))
            if sz <= 0:
                return None, {"error": "empty_jpeg_stream"}
            ptr = kernel32.GlobalLock(hglobal)
            if not ptr:
                return None, {"error": "global_lock_failed"}
            try:
                jpeg_bytes = ctypes.string_at(ptr, sz)
            finally:
                kernel32.GlobalUnlock(hglobal)
        except Exception as e:
            err = str(e)
            jpeg_bytes = None
            _release_gdi_cache()
        finally:
            if istream.value:
                _com_release(istream)
            if gp_bmp.value:
                gdiplus.GdipDisposeImage(gp_bmp)
            if old_bmp and _gdi_hdc_mem:
                gdi32.SelectObject(_gdi_hdc_mem, old_bmp)
            if hdc_screen:
                user32.ReleaseDC(None, hdc_screen)

        if not jpeg_bytes:
            return None, {"error": err or "capture_failed"}

        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        meta = {
            "monitor": mon_idx,
            "monLeft": src_l,
            "monTop": src_t,
            "monWidth": src_w,
            "monHeight": src_h,
            "outWidth": out_w,
            "outHeight": out_h,
            "bytes": len(jpeg_bytes),
            "captureMs": elapsed_ms,
        }
        _last_frame_key = key
        _last_frame_ts = time.monotonic()
        _last_frame_bytes = jpeg_bytes
        _last_frame_meta = meta
        return jpeg_bytes, dict(meta)
