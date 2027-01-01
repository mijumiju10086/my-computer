"""
DXGI Desktop Duplication Hardware Screen Capture for My Computer (v2.2.0).

Zero third-party dependencies (pure ctypes + Windows system DLLs: d3d11, dxgi, gdi32, gdiplus, ole32).
Designed as a drop-in high-speed capture engine for desktop/screen_stream.py:
- Reads directly from DWM desktop swapchain surface asynchronously (target 8-15 ms/frame).
- Reuses cached JPEG on DXGI_ERROR_WAIT_TIMEOUT (0 ms CPU when screen is static).
- Auto-recovers on DXGI_ERROR_ACCESS_LOST (UAC / display mode switch / lock screen).
- Gracefully reports unavailable on non-Windows, RDP, or unsupported GPU sessions so
  screen_stream.py seamlessly falls back to GDI StretchBlt.
- Strictly silent: zero audio APIs.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import atexit
import ctypes
import platform
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

IS_WINDOWS: bool = platform.system() == "Windows"

DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_ERROR_DEVICE_REMOVED = 0x887A0005
DXGI_ERROR_DEVICE_RESET = 0x887A0007
DXGI_ERROR_UNSUPPORTED = 0x887A0004
DXGI_ERROR_NOT_FOUND = 0x887A0002
E_ACCESSDENIED = 0x80070005

D3D_DRIVER_TYPE_HARDWARE = 1
D3D11_SDK_VERSION = 7
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
HALFTONE = 4
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def make_guid(guid_str: str) -> GUID:
    u = uuid.UUID(guid_str)
    g = GUID()
    ctypes.memmove(ctypes.byref(g), u.bytes_le, 16)
    return g


IID_IDXGIDevice = make_guid("54ec77fa-1377-44e6-8c32-88fd5f44c84c")
IID_IDXGIOutput1 = make_guid("00cddea8-939b-4b83-a340-a685226666cc")
IID_ID3D11Texture2D = make_guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")
CLSID_JPEG_ENCODER = make_guid("557cf401-1a04-11d3-9a73-0000f81ef32e")
ENCODER_QUALITY_GUID = make_guid("1d5be4b5-fa4a-452d-9cdd-5db35105e7eb")


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [
        ("DeviceName", ctypes.c_wchar * 32),
        ("DesktopCoordinates", RECT),
        ("AttachedToDesktop", ctypes.c_int32),
        ("Rotation", ctypes.c_uint32),
        ("Monitor", ctypes.c_void_p),
    ]


class DXGI_OUTDUPL_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint32),
        ("Height", ctypes.c_uint32),
        ("RefreshNum", ctypes.c_uint32),
        ("RefreshDen", ctypes.c_uint32),
        ("Format", ctypes.c_uint32),
        ("ScanlineOrdering", ctypes.c_uint32),
        ("Scaling", ctypes.c_uint32),
        ("Rotation", ctypes.c_uint32),
        ("DesktopImageInSystemMemory", ctypes.c_int32),
    ]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint32),
        ("Height", ctypes.c_uint32),
        ("MipLevels", ctypes.c_uint32),
        ("ArraySize", ctypes.c_uint32),
        ("Format", ctypes.c_uint32),
        ("SampleCount", ctypes.c_uint32),
        ("SampleQuality", ctypes.c_uint32),
        ("Usage", ctypes.c_uint32),
        ("BindFlags", ctypes.c_uint32),
        ("CPUAccessFlags", ctypes.c_uint32),
        ("MiscFlags", ctypes.c_uint32),
    ]


class DXGI_OUTDUPL_POINTER_POSITION(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int32),
        ("y", ctypes.c_int32),
        ("Visible", ctypes.c_int32),
    ]


class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_int64),
        ("LastMouseUpdateTime", ctypes.c_int64),
        ("AccumulatedFrames", ctypes.c_uint32),
        ("RectsCoalesced", ctypes.c_int32),
        ("ProtectedContentMaskedOut", ctypes.c_int32),
        ("PointerPosition", DXGI_OUTDUPL_POINTER_POSITION),
        ("TotalMetadataBufferSize", ctypes.c_uint32),
        ("PointerShapeBufferSize", ctypes.c_uint32),
    ]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", ctypes.c_uint32),
        ("DepthPitch", ctypes.c_uint32),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int32),
        ("SuppressExternalCodecs", ctypes.c_int32),
    ]


class EncoderParameter(ctypes.Structure):
    _fields_ = [
        ("Guid", GUID),
        ("NumberOfValues", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("Value", ctypes.c_void_p),
    ]


class EncoderParameters(ctypes.Structure):
    _fields_ = [
        ("Count", ctypes.c_uint32),
        ("Parameter", EncoderParameter * 1),
    ]


def _com_vcall(obj: ctypes.c_void_p, idx: int, restype: Any, *argtypes: Any) -> Any:
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_addr = ctypes.cast(
        vtbl + idx * ctypes.sizeof(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ).contents.value
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)


def _com_release(obj: Optional[ctypes.c_void_p]) -> None:
    if obj and getattr(obj, "value", None):
        try:
            _com_vcall(obj, 2, ctypes.c_uint32)(obj)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at dxgi_capture.py:199: %s", type(_exc).__name__, _exc)


def _hr_u32(hr: int) -> int:
    return int(hr) & 0xFFFFFFFF


class _CursorPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _CursorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("hCursor", ctypes.c_void_p),
        ("ptScreenPos", _CursorPoint),
    ]


class DxgiDuplicator:
    """Thread-safe DXGI Desktop Duplication capturer with GDI+ JPEG encoder."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._monitor_idx: int = -1
        self._target_rect: Optional[Tuple[int, int, int, int]] = None
        self._mon_rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self._dev: Optional[ctypes.c_void_p] = None
        self._ctx: Optional[ctypes.c_void_p] = None
        self._dupl: Optional[ctypes.c_void_p] = None
        self._staging: Optional[ctypes.c_void_p] = None
        self._src_w: int = 0
        self._src_h: int = 0
        self._hdc_screen: Optional[int] = None
        self._hdc_mem: Optional[int] = None
        self._hbmp: Optional[int] = None
        self._hbmp_size: Tuple[int, int] = (0, 0)
        self._gdip_token = ctypes.c_size_t(0)
        self._gdip_ready: bool = False
        self._last_jpeg: Optional[bytes] = None
        self._last_meta: Dict[str, Any] = {}
        self._last_key: Tuple[int, int, int, bool] = (-1, 0, 0, False)
        self._last_cursor_state: Optional[Tuple[int, int, int, int]] = None
        self._staging_valid: bool = False
        self._last_error: str = ""
        self._dlls_loaded: bool = False
        self._d3d11: Any = None
        self._gdi32: Any = None
        self._user32: Any = None
        self._gdiplus: Any = None
        self._ole32: Any = None
        self._kernel32: Any = None
        atexit.register(self.close)

    def _ensure_dlls(self) -> bool:
        if not IS_WINDOWS:
            self._last_error = "DXGI only supported on Windows"
            return False
        if self._dlls_loaded:
            return True
        try:
            self._d3d11 = ctypes.WinDLL("d3d11")
            self._gdi32 = ctypes.WinDLL("gdi32")
            self._user32 = ctypes.WinDLL("user32")
            self._gdiplus = ctypes.WinDLL("gdiplus")
            self._ole32 = ctypes.WinDLL("ole32")
            self._kernel32 = ctypes.WinDLL("kernel32")

            self._d3d11.D3D11CreateDevice.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            self._d3d11.D3D11CreateDevice.restype = ctypes.c_long

            self._user32.GetDC.argtypes = [ctypes.c_void_p]
            self._user32.GetDC.restype = ctypes.c_void_p
            self._user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self._user32.ReleaseDC.restype = ctypes.c_int
            self._user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CursorInfo)]
            self._user32.GetCursorInfo.restype = ctypes.c_int

            self._gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
            self._gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
            self._gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
            self._gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
            self._gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self._gdi32.SelectObject.restype = ctypes.c_void_p
            self._gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
            self._gdi32.DeleteObject.restype = ctypes.c_int
            self._gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
            self._gdi32.DeleteDC.restype = ctypes.c_int
            self._gdi32.SetStretchBltMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._gdi32.SetStretchBltMode.restype = ctypes.c_int
            self._gdi32.StretchDIBits.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
            ]
            self._gdi32.StretchDIBits.restype = ctypes.c_int
            self._gdi32.BitBlt.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32,
            ]
            self._gdi32.BitBlt.restype = ctypes.c_int

            self._gdiplus.GdiplusStartup.argtypes = [
                ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(GdiplusStartupInput), ctypes.c_void_p
            ]
            self._gdiplus.GdiplusStartup.restype = ctypes.c_int
            self._gdiplus.GdipCreateBitmapFromHBITMAP.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            ]
            self._gdiplus.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
            self._gdiplus.GdipSaveImageToStream.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(EncoderParameters)
            ]
            self._gdiplus.GdipSaveImageToStream.restype = ctypes.c_int
            self._gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]
            self._gdiplus.GdipDisposeImage.restype = ctypes.c_int

            self._ole32.CreateStreamOnHGlobal.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
            ]
            self._ole32.CreateStreamOnHGlobal.restype = ctypes.c_long
            self._ole32.GetHGlobalFromStream.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            ]
            self._ole32.GetHGlobalFromStream.restype = ctypes.c_long

            self._kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
            self._kernel32.GlobalSize.restype = ctypes.c_size_t
            self._kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            self._kernel32.GlobalLock.restype = ctypes.c_void_p
            self._kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            self._kernel32.GlobalUnlock.restype = ctypes.c_int

            if not self._gdip_ready:
                si = GdiplusStartupInput(1, None, 0, 0)
                rc = self._gdiplus.GdiplusStartup(
                    ctypes.byref(self._gdip_token), ctypes.byref(si), None
                )
                if rc != 0:
                    self._last_error = f"GdiplusStartup failed: {rc}"
                    return False
                self._gdip_ready = True

            self._dlls_loaded = True
            return True
        except Exception as exc:
            self._last_error = f"DLL init failed: {exc}"
            return False

    def _release_d3d_unlocked(self) -> None:
        _com_release(self._staging)
        _com_release(self._dupl)
        _com_release(self._ctx)
        _com_release(self._dev)
        self._staging = None
        self._dupl = None
        self._ctx = None
        self._dev = None
        self._monitor_idx = -1
        self._target_rect = None
        self._mon_rect = (0, 0, 0, 0)
        self._src_w = 0
        self._src_h = 0
        self._staging_valid = False
        if hasattr(self, "_static_jpeg_cache"):
            self._static_jpeg_cache.clear()
        if hasattr(self, "_clean_sizes"):
            self._clean_sizes.clear()

    def _release_gdi_unlocked(self) -> None:
        if not self._dlls_loaded:
            return
        try:
            pool = getattr(self, "_hbmp_pool", None)
            if isinstance(pool, dict):
                for bmp, bmp_clean in list(pool.values()):
                    if bmp:
                        self._gdi32.DeleteObject(bmp)
                    if bmp_clean:
                        self._gdi32.DeleteObject(bmp_clean)
                pool.clear()
            else:
                if getattr(self, "_hbmp_clean", None):
                    self._gdi32.DeleteObject(self._hbmp_clean)
                if self._hbmp:
                    self._gdi32.DeleteObject(self._hbmp)
            self._hbmp = None
            self._hbmp_clean = None
            if getattr(self, "_hdc_clean", None):
                self._gdi32.DeleteDC(self._hdc_clean)
                self._hdc_clean = None
            if self._hdc_mem:
                self._gdi32.DeleteDC(self._hdc_mem)
                self._hdc_mem = None
            if self._hdc_screen:
                self._user32.ReleaseDC(None, self._hdc_screen)
                self._hdc_screen = None
            self._hbmp_size = (0, 0)
            self._has_clean_frame = False
            if hasattr(self, "_clean_sizes"):
                self._clean_sizes.clear()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at dxgi_capture.py:409: %s", type(_exc).__name__, _exc)

    def close(self) -> None:
        with self._lock:
            self._release_d3d_unlocked()
            self._release_gdi_unlocked()

    def _init_monitor_unlocked(
        self,
        monitor_idx: int,
        target_rect: Optional[Tuple[int, int, int, int]] = None,
    ) -> bool:
        if (
            self._dupl is not None
            and self._monitor_idx == monitor_idx
            and self._target_rect == target_rect
        ):
            return True
        self._release_d3d_unlocked()
        if not self._ensure_dlls():
            return False

        dev = ctypes.c_void_p()
        ctx = ctypes.c_void_p()
        fl = ctypes.c_uint32()
        hr = self._d3d11.D3D11CreateDevice(
            None, D3D_DRIVER_TYPE_HARDWARE, None, 0, None, 0, D3D11_SDK_VERSION,
            ctypes.byref(dev), ctypes.byref(fl), ctypes.byref(ctx),
        )
        if hr != 0:
            self._last_error = f"D3D11CreateDevice hr=0x{_hr_u32(hr):08X}"
            return False

        dxgi_dev = ctypes.c_void_p()
        adapter = ctypes.c_void_p()
        output = ctypes.c_void_p()
        output1 = ctypes.c_void_p()
        dupl = ctypes.c_void_p()
        staging = ctypes.c_void_p()
        try:
            hr = _com_vcall(
                dev, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
            )(dev, ctypes.byref(IID_IDXGIDevice), ctypes.byref(dxgi_dev))
            if hr != 0:
                self._last_error = f"QI IDXGIDevice hr=0x{_hr_u32(hr):08X}"
                return False

            hr = _com_vcall(dxgi_dev, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                dxgi_dev, ctypes.byref(adapter)
            )
            if hr != 0:
                self._last_error = f"GetAdapter hr=0x{_hr_u32(hr):08X}"
                return False

            enum_fn = _com_vcall(
                adapter, 7, ctypes.c_long, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)
            )
            matched_output = ctypes.c_void_p()
            matched_rect: Optional[Tuple[int, int, int, int]] = None
            attached_idx = 0
            fallback_output = ctypes.c_void_p()
            fallback_rect: Optional[Tuple[int, int, int, int]] = None
            for oi in range(16):
                cand = ctypes.c_void_p()
                hr_e = enum_fn(adapter, oi, ctypes.byref(cand))
                if hr_e != 0 or not cand.value:
                    break
                odesc = DXGI_OUTPUT_DESC()
                hr_d = _com_vcall(
                    cand, 7, ctypes.c_long, ctypes.POINTER(DXGI_OUTPUT_DESC)
                )(cand, ctypes.byref(odesc))
                if hr_d == 0:
                    rc = odesc.DesktopCoordinates
                    orect = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                    if target_rect is not None and orect == target_rect:
                        matched_output = cand
                        matched_rect = orect
                        break
                    if odesc.AttachedToDesktop:
                        if attached_idx == int(monitor_idx) and not fallback_output.value:
                            fallback_output = cand
                            fallback_rect = orect
                            cand = ctypes.c_void_p()
                        attached_idx += 1
                _com_release(cand)
            if matched_output.value:
                _com_release(fallback_output)
                output = matched_output
                self._mon_rect = (
                    matched_rect[0], matched_rect[1],
                    matched_rect[2] - matched_rect[0], matched_rect[3] - matched_rect[1],
                )
            elif fallback_output.value and target_rect is None:
                output = fallback_output
                self._mon_rect = (
                    fallback_rect[0], fallback_rect[1],
                    fallback_rect[2] - fallback_rect[0], fallback_rect[3] - fallback_rect[1],
                )
            else:
                _com_release(fallback_output)
                self._last_error = f"EnumOutputs({monitor_idx}, rect={target_rect}) not found"
                return False
            self._target_rect = target_rect

            hr = _com_vcall(
                output, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
            )(output, ctypes.byref(IID_IDXGIOutput1), ctypes.byref(output1))
            if hr != 0:
                self._last_error = f"QI IDXGIOutput1 hr=0x{_hr_u32(hr):08X}"
                return False

            hr = _com_vcall(
                output1, 22, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(output1, dev, ctypes.byref(dupl))
            if hr != 0:
                self._last_error = f"DuplicateOutput hr=0x{_hr_u32(hr):08X}"
                return False

            desc = DXGI_OUTDUPL_DESC()
            _com_vcall(dupl, 7, None, ctypes.POINTER(DXGI_OUTDUPL_DESC))(
                dupl, ctypes.byref(desc)
            )

            tdesc = D3D11_TEXTURE2D_DESC(
                desc.Width, desc.Height, 1, 1, desc.Format, 1, 0,
                D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0,
            )
            hr = _com_vcall(
                dev, 5, ctypes.c_long,
                ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            )(dev, ctypes.byref(tdesc), None, ctypes.byref(staging))
            if hr != 0:
                self._last_error = f"CreateTexture2D hr=0x{_hr_u32(hr):08X}"
                return False

            self._dev = dev
            self._ctx = ctx
            self._dupl = dupl
            self._staging = staging
            self._monitor_idx = int(monitor_idx)
            self._src_w = int(desc.Width)
            self._src_h = int(desc.Height)
            self._last_error = ""
            dev = ctx = dupl = staging = None  # type: ignore[assignment]
            return True
        finally:
            _com_release(output1)
            _com_release(output)
            _com_release(adapter)
            _com_release(dxgi_dev)
            _com_release(staging)
            _com_release(dupl)
            _com_release(ctx)
            _com_release(dev)

    def _ensure_gdi_surface_unlocked(self, dst_w: int, dst_h: int) -> bool:
        pool = getattr(self, "_hbmp_pool", None)
        if pool is None:
            pool = {}
            self._hbmp_pool = pool
        size_key = (dst_w, dst_h)
        need_dc = self._hdc_mem is None or getattr(self, "_hdc_clean", None) is None
        cached_pair = pool.get(size_key)
        if not need_dc and cached_pair is not None:
            if self._hbmp_size != size_key:
                self._hbmp, self._hbmp_clean = cached_pair
                self._hbmp_size = size_key
                self._has_clean_frame = False
            return bool(self._hdc_mem and self._hbmp and self._hdc_clean and self._hbmp_clean)
        # Win32 GetDC(None) is thread-affine: when a ThreadingHTTPServer worker exits,
        # its cached screen HDC is invalidated by Windows. Always acquire/release on
        # the current thread when creating compatible DCs or bitmaps.
        hdc_screen = self._user32.GetDC(None)
        if not hdc_screen:
            return False
        try:
            if self._hdc_mem is None:
                self._hdc_mem = self._gdi32.CreateCompatibleDC(hdc_screen)
            if getattr(self, "_hdc_clean", None) is None:
                self._hdc_clean = self._gdi32.CreateCompatibleDC(hdc_screen)
            if cached_pair is None:
                while len(pool) >= 4:
                    oldest_k = next(iter(pool))
                    old_b, old_bc = pool.pop(oldest_k)
                    if old_b:
                        self._gdi32.DeleteObject(old_b)
                    if old_bc:
                        self._gdi32.DeleteObject(old_bc)
                new_b = self._gdi32.CreateCompatibleBitmap(hdc_screen, dst_w, dst_h)
                new_bc = self._gdi32.CreateCompatibleBitmap(hdc_screen, dst_w, dst_h)
                if new_b and new_bc:
                    pool[size_key] = (new_b, new_bc)
                    self._hbmp = new_b
                    self._hbmp_clean = new_bc
                    self._hbmp_size = size_key
                else:
                    if new_b:
                        self._gdi32.DeleteObject(new_b)
                    if new_bc:
                        self._gdi32.DeleteObject(new_bc)
                    self._hbmp = None
                    self._hbmp_clean = None
                    self._hbmp_size = None
                self._has_clean_frame = False
            else:
                self._hbmp, self._hbmp_clean = cached_pair
                self._hbmp_size = size_key
                self._has_clean_frame = False
        finally:
            self._user32.ReleaseDC(None, hdc_screen)
        return bool(self._hdc_mem and self._hbmp and self._hdc_clean and self._hbmp_clean)

    def _cursor_state_unlocked(self) -> Optional[Tuple[int, int, int, int]]:
        try:
            ci = _CursorInfo()
            ci.cbSize = ctypes.sizeof(_CursorInfo)
            if self._user32 and self._user32.GetCursorInfo(ctypes.byref(ci)):
                return (
                    int(ci.flags),
                    int(ci.hCursor or 0),
                    int(ci.ptScreenPos.x),
                    int(ci.ptScreenPos.y),
                )
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at dxgi_capture.py:633: %s", type(_exc).__name__, _exc)
        return None

    def _encode_from_staging_unlocked(
        self,
        dst_w: int,
        dst_h: int,
        quality: int,
        show_cursor: bool,
        cursor_drawer: Any,
        cache_key: Any,
        t0: float,
        reused: bool = False,
    ) -> Tuple[Optional[bytes], Dict[str, Any]]:
        mapped = D3D11_MAPPED_SUBRESOURCE()
        hr_map = _com_vcall(
            self._ctx, 14, ctypes.c_long,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE),
        )(self._ctx, self._staging, 0, D3D11_MAP_READ, 0, ctypes.byref(mapped))
        if hr_map != 0 or not mapped.pData:
            return None, {"backend": "dxgi", "error": f"Map hr=0x{_hr_u32(hr_map):08X}"}
        try:
            if not self._ensure_gdi_surface_unlocked(dst_w, dst_h):
                return None, {"backend": "dxgi", "error": "gdi_surface_failed"}

            row_pixels = max(self._src_w, int(mapped.RowPitch) // 4)
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = row_pixels
            bmi.biHeight = -self._src_h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0

            old_clean = self._gdi32.SelectObject(self._hdc_clean, self._hbmp_clean)
            try:
                # COLORONCOLOR (3) avoids Win32 GDI HALFTONE's ~130-240ms CPU stall on hi-DPI downscales
                self._gdi32.SetStretchBltMode(self._hdc_clean, 3)
                self._gdi32.StretchDIBits(
                    self._hdc_clean,
                    0, 0, dst_w, dst_h,
                    0, 0, self._src_w, self._src_h,
                    mapped.pData, ctypes.byref(bmi), DIB_RGB_COLORS, SRCCOPY,
                )
                self._has_clean_frame = True
                clean_sizes = getattr(self, "_clean_sizes", None)
                if clean_sizes is None:
                    clean_sizes = set()
                    self._clean_sizes = clean_sizes
                clean_sizes.add((dst_w, dst_h))
            finally:
                if old_clean:
                    self._gdi32.SelectObject(self._hdc_clean, old_clean)
        finally:
            _com_vcall(self._ctx, 15, None, ctypes.c_void_p, ctypes.c_uint32)(
                self._ctx, self._staging, 0
            )

        cur_state = self._cursor_state_unlocked() if show_cursor else None
        jpg = self._compose_cursor_and_encode_unlocked(
            dst_w, dst_h, quality, show_cursor, cursor_drawer
        )
        if not jpg:
            return None, {"backend": "dxgi", "error": "jpeg_encode_failed"}

        meta = {
            "backend": "dxgi",
            "width": dst_w,
            "height": dst_h,
            "srcWidth": self._src_w,
            "srcHeight": self._src_h,
            "bytes": len(jpg),
            "reused": bool(reused),
            "captureMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        self._last_jpeg = jpg
        self._last_meta = meta
        self._last_key = cache_key
        self._last_cursor_state = cur_state
        return jpg, meta

    def _compose_cursor_and_encode_unlocked(
        self, dst_w: int, dst_h: int, quality: int, show_cursor: bool, cursor_drawer: Any
    ) -> Optional[bytes]:
        old_dst = self._gdi32.SelectObject(self._hdc_mem, self._hbmp)
        old_src = self._gdi32.SelectObject(self._hdc_clean, self._hbmp_clean)
        try:
            self._gdi32.BitBlt(
                self._hdc_mem, 0, 0, dst_w, dst_h,
                self._hdc_clean, 0, 0, SRCCOPY,
            )
            if show_cursor and callable(cursor_drawer):
                try:
                    ml, mt, mw, mh = self._mon_rect
                    if mw <= 0 or mh <= 0:
                        ml, mt, mw, mh = 0, 0, self._src_w, self._src_h
                    cursor_drawer(self._hdc_mem, ml, mt, mw, mh, dst_w, dst_h)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at dxgi_capture.py:732: %s", type(_exc).__name__, _exc)
        finally:
            if old_src:
                self._gdi32.SelectObject(self._hdc_clean, old_src)
            if old_dst:
                self._gdi32.SelectObject(self._hdc_mem, old_dst)
        return self._encode_hbmp_jpeg_unlocked(quality)

    def _encode_hbmp_jpeg_unlocked(self, quality: int) -> Optional[bytes]:
        gp_bmp = ctypes.c_void_p()
        if self._gdiplus.GdipCreateBitmapFromHBITMAP(self._hbmp, None, ctypes.byref(gp_bmp)) != 0:
            return None
        stream = ctypes.c_void_p()
        try:
            if self._ole32.CreateStreamOnHGlobal(None, 1, ctypes.byref(stream)) != 0:
                return None
            q_val = ctypes.c_uint32(max(20, min(95, int(quality))))
            ep = EncoderParameters()
            ep.Count = 1
            ep.Parameter[0].Guid = ENCODER_QUALITY_GUID
            ep.Parameter[0].NumberOfValues = 1
            ep.Parameter[0].Type = 4
            ep.Parameter[0].Value = ctypes.addressof(q_val)
            rc = self._gdiplus.GdipSaveImageToStream(
                gp_bmp, stream, ctypes.byref(CLSID_JPEG_ENCODER), ctypes.byref(ep)
            )
            if rc != 0:
                return None
            hglobal = ctypes.c_void_p()
            if self._ole32.GetHGlobalFromStream(stream, ctypes.byref(hglobal)) != 0:
                return None
            size = int(self._kernel32.GlobalSize(hglobal))
            if size <= 0:
                return None
            ptr = self._kernel32.GlobalLock(hglobal)
            if not ptr:
                return None
            try:
                return ctypes.string_at(ptr, size)
            finally:
                self._kernel32.GlobalUnlock(hglobal)
        finally:
            _com_release(stream)
            self._gdiplus.GdipDisposeImage(gp_bmp)

    def is_available(self, monitor_idx: int = 0) -> Tuple[bool, str]:
        if not IS_WINDOWS:
            return False, "非 Windows 平台，自动使用 GDI 回退"
        with self._lock:
            ok = self._init_monitor_unlocked(monitor_idx)
            return ok, ("DXGI 硬件抓屏可用" if ok else (self._last_error or "DXGI 初始化失败"))

    def capture_jpeg(
        self,
        monitor_idx: int = 0,
        max_width: int = 1280,
        quality: int = 65,
        timeout_ms: int = 16,
        target_rect: Optional[Tuple[int, int, int, int]] = None,
        show_cursor: bool = False,
        cursor_drawer: Any = None,
    ) -> Tuple[Optional[bytes], Dict[str, Any]]:
        if not IS_WINDOWS:
            return None, {"backend": "dxgi", "error": "not_windows"}

        with self._lock:
            t0 = time.perf_counter()
            if not self._init_monitor_unlocked(monitor_idx, target_rect=target_rect):
                return None, {"backend": "dxgi", "error": self._last_error}

            scale = min(1.0, float(max_width) / float(max(1, self._src_w)))
            dst_w = max(160, int(round(self._src_w * scale)))
            dst_h = max(90, int(round(self._src_h * scale)))
            cache_key = (int(monitor_idx), target_rect, dst_w, int(quality), bool(show_cursor))

            def _reuse_static_frame() -> Optional[Tuple[bytes, Dict[str, Any]]]:
                scache = getattr(self, "_static_jpeg_cache", None)
                if scache is None:
                    scache = {}
                    self._static_jpeg_cache = scache
                clean_sizes = getattr(self, "_clean_sizes", None)
                if clean_sizes is None:
                    clean_sizes = set()
                    self._clean_sizes = clean_sizes
                size_key = (dst_w, dst_h)
                pool = getattr(self, "_hbmp_pool", None)
                if isinstance(pool, dict) and size_key in pool:
                    self._hbmp, self._hbmp_clean = pool[size_key]
                    self._hbmp_size = size_key
                    self._has_clean_frame = size_key in clean_sizes

                if self._last_key != cache_key:
                    cached_entry = scache.get(cache_key)
                    if cached_entry is not None:
                        c_jpg, c_meta, c_cur = cached_entry
                        cur_now = self._cursor_state_unlocked() if show_cursor else None
                        if (not show_cursor) or (cur_now is not None and cur_now == c_cur):
                            meta_out = dict(c_meta)
                            meta_out["reused"] = True
                            meta_out["cursorRedrawn"] = False
                            meta_out["captureMs"] = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._last_jpeg = c_jpg
                            self._last_meta = meta_out
                            self._last_key = cache_key
                            self._last_cursor_state = cur_now
                            return c_jpg, meta_out
                        # Cursor moved since this resolution was cached: redraw live cursor on clean surface
                        if (
                            show_cursor
                            and callable(cursor_drawer)
                            and self._has_clean_frame
                            and self._hbmp_size == size_key
                            and self._hdc_mem is not None
                            and self._hdc_clean is not None
                        ):
                            jpg_cur = self._compose_cursor_and_encode_unlocked(
                                dst_w, dst_h, quality, True, cursor_drawer
                            )
                            if jpg_cur:
                                meta_out = dict(c_meta)
                                meta_out["bytes"] = len(jpg_cur)
                                meta_out["reused"] = True
                                meta_out["cursorRedrawn"] = True
                                meta_out["captureMs"] = round((time.perf_counter() - t0) * 1000.0, 2)
                                self._last_jpeg = jpg_cur
                                self._last_meta = meta_out
                                self._last_key = cache_key
                                self._last_cursor_state = cur_now
                                scache[cache_key] = (jpg_cur, dict(meta_out), cur_now)
                                return jpg_cur, meta_out
                    # Resolution/quality/cursor changed on a static desktop: re-encode directly from GPU staging
                    # instead of falling back to slow GDI StretchBlt (cuts p95 tail latency by ~3-4x).
                    if self._staging is not None and self._staging_valid:
                        jpg_st, meta_st = self._encode_from_staging_unlocked(
                            dst_w, dst_h, quality, show_cursor, cursor_drawer, cache_key, t0, reused=True
                        )
                        if jpg_st:
                            if len(scache) >= 4 and cache_key not in scache:
                                scache.pop(next(iter(scache)), None)
                            scache[cache_key] = (jpg_st, dict(meta_st), self._last_cursor_state)
                            return jpg_st, meta_st
                    return None
                if show_cursor and callable(cursor_drawer):
                    cur_state = self._cursor_state_unlocked()
                    if (
                        self._last_jpeg is not None
                        and cur_state is not None
                        and cur_state == self._last_cursor_state
                    ):
                        meta = dict(self._last_meta)
                        meta["reused"] = True
                        meta["cursorRedrawn"] = False
                        meta["captureMs"] = round((time.perf_counter() - t0) * 1000.0, 2)
                        return self._last_jpeg, meta
                    if (
                        getattr(self, "_has_clean_frame", False)
                        and self._hbmp_size == size_key
                        and self._hdc_mem is not None
                        and self._hdc_clean is not None
                    ):
                        jpg_cur = self._compose_cursor_and_encode_unlocked(
                            dst_w, dst_h, quality, True, cursor_drawer
                        )
                        if jpg_cur:
                            meta = dict(self._last_meta)
                            meta["bytes"] = len(jpg_cur)
                            meta["reused"] = True
                            meta["cursorRedrawn"] = True
                            meta["captureMs"] = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._last_jpeg = jpg_cur
                            self._last_meta = meta
                            self._last_cursor_state = cur_state
                            scache[cache_key] = (jpg_cur, dict(meta), cur_state)
                            return jpg_cur, meta
                    # Clean surface missing for moved cursor: re-encode from staging rather than returning stale cursor
                    if self._staging is not None and self._staging_valid:
                        jpg_st, meta_st = self._encode_from_staging_unlocked(
                            dst_w, dst_h, quality, show_cursor, cursor_drawer, cache_key, t0, reused=True
                        )
                        if jpg_st:
                            scache[cache_key] = (jpg_st, dict(meta_st), self._last_cursor_state)
                            return jpg_st, meta_st
                if self._last_jpeg is not None:
                    meta = dict(self._last_meta)
                    meta["reused"] = True
                    meta["captureMs"] = round((time.perf_counter() - t0) * 1000.0, 2)
                    return self._last_jpeg, meta
                return None

            finfo = DXGI_OUTDUPL_FRAME_INFO()
            res = ctypes.c_void_p()
            acquire_fn = _com_vcall(
                self._dupl, 8, ctypes.c_long,
                ctypes.c_uint32, ctypes.POINTER(DXGI_OUTDUPL_FRAME_INFO), ctypes.POINTER(ctypes.c_void_p),
            )
            # Zero-wait AcquireNextFrame whenever GPU staging already holds a valid desktop frame:
            # grabs any new present immediately (<0.5ms) and avoids 15.6ms Windows timer sleep on static switches.
            eff_timeout = 0 if (self._staging is not None and self._staging_valid) else int(timeout_ms)
            hr = acquire_fn(self._dupl, eff_timeout, ctypes.byref(finfo), ctypes.byref(res))
            u32 = _hr_u32(hr)

            if u32 == DXGI_ERROR_WAIT_TIMEOUT:
                reused = _reuse_static_frame()
                if reused is not None:
                    return reused
                return None, {"backend": "dxgi", "error": "wait_timeout_no_cache"}

            if u32 in (DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_DEVICE_REMOVED, DXGI_ERROR_DEVICE_RESET):
                self._release_d3d_unlocked()
                err_name = {
                    DXGI_ERROR_ACCESS_LOST: "DXGI_ERROR_ACCESS_LOST",
                    DXGI_ERROR_DEVICE_REMOVED: "DXGI_ERROR_DEVICE_REMOVED",
                    DXGI_ERROR_DEVICE_RESET: "DXGI_ERROR_DEVICE_RESET",
                }[u32]
                self._last_error = err_name
                return None, {"backend": "dxgi", "error": err_name.lower()}

            if hr != 0:
                self._release_d3d_unlocked()
                self._last_error = f"AcquireNextFrame hr=0x{u32:08X}"
                return None, {"backend": "dxgi", "error": self._last_error}

            # Cursor-only update (LastPresentTime == 0): redraw latest live cursor onto clean desktop cache
            if int(finfo.LastPresentTime) == 0:
                _com_release(res)
                try:
                    _com_vcall(self._dupl, 14, ctypes.c_long)(self._dupl)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at dxgi_capture.py:960: %s", type(_exc).__name__, _exc)
                reused = _reuse_static_frame()
                if reused is not None:
                    return reused
                return None, {"backend": "dxgi", "error": "no_present_yet"}

            tex = ctypes.c_void_p()
            try:
                hr_qi = _com_vcall(
                    res, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
                )(res, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(tex))
                if hr_qi != 0:
                    return None, {"backend": "dxgi", "error": f"QI Texture2D hr=0x{_hr_u32(hr_qi):08X}"}

                _com_vcall(self._ctx, 47, None, ctypes.c_void_p, ctypes.c_void_p)(
                    self._ctx, self._staging, tex
                )
                self._staging_valid = True
                if hasattr(self, "_static_jpeg_cache"):
                    self._static_jpeg_cache.clear()
                if hasattr(self, "_clean_sizes"):
                    self._clean_sizes.clear()
                jpg_new, meta_new = self._encode_from_staging_unlocked(
                    dst_w, dst_h, quality, show_cursor, cursor_drawer, cache_key, t0, reused=False
                )
                if jpg_new:
                    scache = getattr(self, "_static_jpeg_cache", None)
                    if scache is None:
                        scache = {}
                        self._static_jpeg_cache = scache
                    scache[cache_key] = (jpg_new, dict(meta_new), self._last_cursor_state)
                return jpg_new, meta_new
            finally:
                _com_release(tex)
                _com_release(res)
                try:
                    _com_vcall(self._dupl, 14, ctypes.c_long)(self._dupl)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at dxgi_capture.py:998: %s", type(_exc).__name__, _exc)

    def warmup(
        self,
        monitor_idx: int = 0,
        max_width: int = 1280,
        quality: int = 70,
        target_rect: Optional[Tuple[int, int, int, int]] = None,
        show_cursor: bool = True,
    ) -> bool:
        """Pre-initialize D3D11/DXGI/GDI+ and populate staging texture to eliminate cold-start frame spikes."""
        if not IS_WINDOWS:
            return False
        try:
            jpg, _ = self.capture_jpeg(
                monitor_idx=monitor_idx,
                max_width=max_width,
                quality=quality,
                timeout_ms=25,
                target_rect=target_rect,
                show_cursor=show_cursor,
            )
            return bool(jpg or self._dupl is not None)
        except Exception:
            return False


_DEFAULT_DUPLICATOR = DxgiDuplicator()


def is_dxgi_available(monitor_idx: int = 0) -> Tuple[bool, str]:
    return _DEFAULT_DUPLICATOR.is_available(monitor_idx)


def warmup_dxgi(
    monitor_idx: int = 0,
    max_width: int = 1280,
    quality: int = 70,
    target_rect: Optional[Tuple[int, int, int, int]] = None,
    show_cursor: bool = True,
) -> bool:
    return _DEFAULT_DUPLICATOR.warmup(
        monitor_idx=monitor_idx,
        max_width=max_width,
        quality=quality,
        target_rect=target_rect,
        show_cursor=show_cursor,
    )


def capture_jpeg_dxgi(
    monitor_idx: int = 0,
    max_width: int = 1280,
    quality: int = 65,
    timeout_ms: int = 16,
    target_rect: Optional[Tuple[int, int, int, int]] = None,
    show_cursor: bool = False,
    cursor_drawer: Any = None,
) -> Tuple[Optional[bytes], Dict[str, Any]]:
    return _DEFAULT_DUPLICATOR.capture_jpeg(
        monitor_idx=monitor_idx,
        max_width=max_width,
        quality=quality,
        timeout_ms=timeout_ms,
        target_rect=target_rect,
        show_cursor=show_cursor,
        cursor_drawer=cursor_drawer,
    )
