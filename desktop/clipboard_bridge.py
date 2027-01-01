"""
Native high-speed cross-platform clipboard bridge for PivotLink.
- On Windows: uses Win32 ctypes (CF_UNICODETEXT + CF_HDROP + GetClipboardSequenceNumber)
  -> Zero subprocess overhead (<0.2ms), 100% native UTF-16LE (zero Chinese mojibake!),
     and supports detecting copied files in Windows Explorer (Ctrl+C on files).
- On macOS / Linux: falls back to pbcopy/pbpaste or wl-copy/xclip with explicit UTF-8.
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import ctypes
import ctypes.wintypes as wt
import os
import platform
import struct
import subprocess
import threading
import time
import zlib
from typing import Callable, List, Optional, Tuple

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    shell32 = ctypes.windll.shell32

    CF_DIB = 8
    CF_UNICODETEXT = 13
    CF_HDROP = 15
    GMEM_MOVEABLE = 0x0002

    user32.OpenClipboard.argtypes = [wt.HWND]
    user32.OpenClipboard.restype = wt.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wt.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wt.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    user32.IsClipboardFormatAvailable.restype = wt.BOOL
    user32.GetClipboardData.argtypes = [wt.UINT]
    user32.GetClipboardData.restype = wt.HANDLE
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.SetClipboardData.restype = wt.HANDLE
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wt.DWORD
    user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wt.UINT

    CF_PNG = int(user32.RegisterClipboardFormatW("PNG") or 0)

    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalUnlock.restype = wt.BOOL
    kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
    kernel32.GlobalFree.restype = wt.HGLOBAL
    kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
    shell32.DragQueryFileW.restype = wt.UINT


def _win_open_clipboard(retries: int = 8) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.015)
    return False


def get_clipboard_text() -> str:
    if IS_WINDOWS:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        if not _win_open_clipboard():
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            p = subprocess.run(["pbpaste"], capture_output=True, text=True, encoding="utf-8", timeout=3)
            return p.stdout if p.returncode == 0 else ""
        for cmd in (["wl-paste", "-n"], ["xclip", "-o", "-selection", "clipboard"]):
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=3)
                if p.returncode == 0:
                    return p.stdout
            except FileNotFoundError:
                continue
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at clipboard_bridge.py:107: %s", type(_exc).__name__, _exc)
    return ""


def get_clipboard_files() -> List[str]:
    """Return list of local file paths currently copied in Windows Explorer (CF_HDROP)."""
    if not IS_WINDOWS:
        return []
    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    if not _win_open_clipboard():
        return []
    try:
        hdrop = user32.GetClipboardData(CF_HDROP)
        if not hdrop:
            return []
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths: List[str] = []
        for i in range(count):
            length = shell32.DragQueryFileW(hdrop, i, None, 0)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                shell32.DragQueryFileW(hdrop, i, buf, length + 1)
                p = buf.value
                if os.path.isfile(p):
                    paths.append(p)
        return paths
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    if IS_WINDOWS:
        data = text.encode("utf-16-le") + b"\x00\x00"
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not _win_open_clipboard():
            kernel32.GlobalFree(hmem)
            return False
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                kernel32.GlobalFree(hmem)
                return False
            return True
        finally:
            user32.CloseClipboard()

    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            p = subprocess.run(["pbcopy"], input=text, text=True, encoding="utf-8", timeout=3)
            return p.returncode == 0
        for cmd in (["wl-copy"], ["xclip", "-i", "-selection", "clipboard"]):
            try:
                p = subprocess.run(cmd, input=text, text=True, encoding="utf-8", timeout=3)
                if p.returncode == 0:
                    return True
            except FileNotFoundError:
                continue
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at clipboard_bridge.py:177: %s", type(_exc).__name__, _exc)
    return False


def set_clipboard_files(paths: List[str]) -> bool:
    """Put local file path(s) onto Windows clipboard as CF_HDROP (paste directly into Explorer or other apps)."""
    valid = [os.path.abspath(p) for p in paths if os.path.exists(p)]
    if not valid or not IS_WINDOWS:
        return False
    # DROPFILES struct (20 bytes): pFiles=20, pt=(0,0), fNC=0, fWide=1 (UTF-16LE)
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    body = ("\0".join(valid) + "\0\0").encode("utf-16le")
    payload = header + body
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, payload, len(payload))
    finally:
        kernel32.GlobalUnlock(hmem)
    if not _win_open_clipboard():
        kernel32.GlobalFree(hmem)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_HDROP, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _dib_to_png(dib: bytes) -> bytes:
    """Pure-Python converter from Win32 CF_DIB (24-bit BGR or 32-bit BGRA/BGRX) to standard PNG."""
    if len(dib) < 40:
        return b""
    hdr_size, width, raw_height, _planes, bpp, comp = struct.unpack_from("<IiiHHI", dib, 0)
    if width <= 0 or width > 8192 or raw_height == 0 or abs(raw_height) > 8192:
        return b""
    if bpp not in (24, 32) or comp not in (0, 3):
        return b""
    height = abs(raw_height)
    top_down = raw_height < 0
    clr_used = struct.unpack_from("<I", dib, 32)[0]
    offset = hdr_size + (12 if comp == 3 and hdr_size == 40 else 0) + (clr_used * 4)
    if offset >= len(dib):
        return b""
    stride = ((width * bpp + 31) // 32) * 4
    if offset + stride * height > len(dib):
        return b""

    rows = bytearray()
    is_32 = bpp == 32
    for y in range(height):
        src_y = y if top_down else (height - 1 - y)
        row_start = offset + src_y * stride
        rows.append(0)  # PNG filter type 0 (None)
        if is_32:
            raw_row = dib[row_start : row_start + width * 4]
            # Convert BGRA -> RGB (opaque) for universal compatibility across Windows screenshots
            out = bytearray(width * 3)
            out[0::3] = raw_row[2::4]
            out[1::3] = raw_row[1::4]
            out[2::3] = raw_row[0::4]
            rows.extend(out)
        else:
            raw_row = dib[row_start : row_start + width * 3]
            out = bytearray(width * 3)
            out[0::3] = raw_row[2::3]
            out[1::3] = raw_row[1::3]
            out[2::3] = raw_row[0::3]
            rows.extend(out)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    idat = zlib.compress(bytes(rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _png_to_dib(png: bytes) -> bytes:
    """Pure-Python converter from standard non-interlaced 8-bit PNG (or validated BMP) to 32-bit bottom-up Win32 CF_DIB."""
    MAX_PIXELS = 16_000_000
    MAX_RAW_BYTES = 64 * 1024 * 1024
    if png.startswith(b"BM") and len(png) >= 54:
        try:
            _sig, bf_size, _r1, _r2, bf_off = struct.unpack_from("<2sIHHI", png, 0)
            bi_size, bw, bh, _planes, bbpp, bcomp = struct.unpack_from("<IiiHHI", png, 14)
            if (
                bi_size >= 40
                and 0 < bw <= 8192
                and 0 < abs(bh) <= 8192
                and bw * abs(bh) <= MAX_PIXELS
                and bbpp in (24, 32)
                and bcomp in (0, 3)
                and 54 <= bf_off < len(png)
                and bf_size <= len(png)
            ):
                stride = ((bw * bbpp + 31) // 32) * 4
                if bf_off + stride * abs(bh) <= len(png):
                    return png[14:]
        except struct.error as _exc:
            _mc_logger.debug("suppressed %s at clipboard_bridge.py:297: %s", type(_exc).__name__, _exc)
        return b""
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        return b""
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: List[bytes] = []
    idat_total = 0
    while pos + 8 <= len(png):
        length, ctype = struct.unpack_from(">I4s", png, pos)
        pos += 8
        if pos + length + 4 > len(png):
            return b""
        cdata = png[pos : pos + length]
        pos += length + 4
        if ctype == b"IHDR" and length >= 13:
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack_from(">IIBBBBB", cdata, 0)
        elif ctype == b"IDAT":
            idat_total += length
            if idat_total > 12 * 1024 * 1024:
                return b""
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            break
    if (
        width <= 0
        or height <= 0
        or width > 8192
        or height > 8192
        or width * height > MAX_PIXELS
        or bit_depth != 8
        or interlace != 0
        or color_type not in (0, 2, 4, 6)
        or not idat_parts
    ):
        return b""
    bpp_map = {0: 1, 2: 3, 4: 2, 6: 4}
    bpp = bpp_map[color_type]
    row_bytes = width * bpp
    expected_raw = height * (row_bytes + 1)
    if expected_raw <= 0 or expected_raw > MAX_RAW_BYTES:
        return b""
    try:
        dec = zlib.decompressobj()
        raw = dec.decompress(b"".join(idat_parts), expected_raw + 1)
        if not dec.eof or len(raw) != expected_raw:
            return b""
    except zlib.error:
        return b""

    # Unfilter PNG scanlines
    decoded = [bytearray(row_bytes) for _ in range(height)]
    prev = bytearray(row_bytes)
    idx = 0
    for y in range(height):
        ftype = raw[idx]
        idx += 1
        cur = decoded[y]
        for x in range(row_bytes):
            val = raw[idx + x]
            a = cur[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if ftype == 0:
                cur[x] = val
            elif ftype == 1:
                cur[x] = (val + a) & 0xFF
            elif ftype == 2:
                cur[x] = (val + b) & 0xFF
            elif ftype == 3:
                cur[x] = (val + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                cur[x] = (val + _paeth(a, b, c)) & 0xFF
            else:
                return b""
        idx += row_bytes
        prev = cur

    # Build 32-bit BGRA bottom-up BITMAPINFOHEADER DIB
    pixel_size = width * height * 4
    header = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 0, pixel_size, 2835, 2835, 0, 0)
    out = bytearray(header)
    for y in range(height - 1, -1, -1):
        src = decoded[y]
        row_out = bytearray(width * 4)
        if color_type == 6:  # RGBA
            row_out[0::4] = src[2::4]
            row_out[1::4] = src[1::4]
            row_out[2::4] = src[0::4]
            row_out[3::4] = src[3::4]
        elif color_type == 2:  # RGB
            row_out[0::4] = src[2::3]
            row_out[1::4] = src[1::3]
            row_out[2::4] = src[0::3]
            row_out[3::4] = b"\xff" * width
        elif color_type == 4:  # Gray + Alpha
            row_out[0::4] = src[0::2]
            row_out[1::4] = src[0::2]
            row_out[2::4] = src[0::2]
            row_out[3::4] = src[1::2]
        else:  # Grayscale
            row_out[0::4] = src
            row_out[1::4] = src
            row_out[2::4] = src
            row_out[3::4] = b"\xff" * width
        out.extend(row_out)
    return bytes(out)


def get_clipboard_image_png() -> bytes:
    """Read current Windows clipboard image as PNG bytes (supports native PNG or CF_DIB)."""
    if not IS_WINDOWS:
        return b""
    has_png = CF_PNG > 0 and bool(user32.IsClipboardFormatAvailable(CF_PNG))
    has_dib = bool(user32.IsClipboardFormatAvailable(CF_DIB))
    if not has_png and not has_dib:
        return b""
    if not _win_open_clipboard():
        return b""
    try:
        if has_png:
            h = user32.GetClipboardData(CF_PNG)
            if h:
                sz = int(kernel32.GlobalSize(h) or 0)
                ptr = kernel32.GlobalLock(h)
                if ptr and 8 < sz <= 16 * 1024 * 1024:
                    try:
                        data = ctypes.string_at(ptr, sz)
                        if data.startswith(b"\x89PNG\r\n\x1a\n"):
                            return data
                    finally:
                        kernel32.GlobalUnlock(h)
                elif ptr:
                    kernel32.GlobalUnlock(h)
        if has_dib:
            h = user32.GetClipboardData(CF_DIB)
            if h:
                sz = int(kernel32.GlobalSize(h) or 0)
                ptr = kernel32.GlobalLock(h)
                if ptr and 40 < sz <= 64 * 1024 * 1024:
                    try:
                        dib = ctypes.string_at(ptr, sz)
                        return _dib_to_png(dib)
                    finally:
                        kernel32.GlobalUnlock(h)
                elif ptr:
                    kernel32.GlobalUnlock(h)
        return b""
    except Exception:
        return b""
    finally:
        user32.CloseClipboard()


def set_clipboard_image_png(png_bytes: bytes) -> bool:
    """Write PNG (or BMP) image bytes onto Windows clipboard as CF_DIB (and PNG format)."""
    if not IS_WINDOWS or not png_bytes or len(png_bytes) > 12 * 1024 * 1024:
        return False
    dib = _png_to_dib(png_bytes)
    if not dib:
        return False

    def _alloc(data: bytes):
        hm = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hm:
            return None
        ptr = kernel32.GlobalLock(hm)
        if not ptr:
            kernel32.GlobalFree(hm)
            return None
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(hm)
        return hm

    h_dib = _alloc(dib)
    if not h_dib:
        return False
    h_png = _alloc(png_bytes) if (CF_PNG > 0 and png_bytes.startswith(b"\x89PNG\r\n\x1a\n")) else None
    if not _win_open_clipboard():
        kernel32.GlobalFree(h_dib)
        if h_png:
            kernel32.GlobalFree(h_png)
        return False
    try:
        user32.EmptyClipboard()
        ok = bool(user32.SetClipboardData(CF_DIB, h_dib))
        if not ok:
            kernel32.GlobalFree(h_dib)
        if h_png:
            if not user32.SetClipboardData(CF_PNG, h_png):
                kernel32.GlobalFree(h_png)
        return ok
    finally:
        user32.CloseClipboard()


class ClipboardWatcher:
    """Fast low-CPU watcher for both copied text and copied files with echo suppression."""

    def __init__(
        self,
        on_local_text: Callable[[str], None],
        on_local_files: Optional[Callable[[List[str]], None]] = None,
        interval: float = 0.35,
    ) -> None:
        self.on_local_text = on_local_text
        self.on_local_files = on_local_files
        self.interval = interval
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_text = ""
        self._last_files: Tuple[str, ...] = ()
        self._last_seq = 0

    def note_remote_text(self, text: str) -> None:
        with self._lock:
            self._last_text = text

    def note_remote_files(self, paths: List[str]) -> None:
        norm = tuple(os.path.abspath(p) for p in paths if p)
        with self._lock:
            self._last_files = norm
            self._last_text = ""

    def update_win_seq(self) -> None:
        if IS_WINDOWS:
            with self._lock:
                self._last_seq = int(user32.GetClipboardSequenceNumber())

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        with self._lock:
            self._last_text = get_clipboard_text()
            self._last_files = tuple(get_clipboard_files())
            if IS_WINDOWS:
                self._last_seq = int(user32.GetClipboardSequenceNumber())
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        while self._running:
            time.sleep(self.interval)
            try:
                if IS_WINDOWS:
                    seq = int(user32.GetClipboardSequenceNumber())
                    with self._lock:
                        if seq == self._last_seq:
                            continue
                        self._last_seq = seq

                files = tuple(get_clipboard_files())
                if files:
                    with self._lock:
                        files_changed = files != self._last_files
                        if files_changed:
                            self._last_files = files
                            self._last_text = ""
                    if files_changed and self.on_local_files:
                        self.on_local_files(list(files))
                    continue

                cur = get_clipboard_text()
                with self._lock:
                    text_changed = bool(cur) and cur != self._last_text
                    if text_changed:
                        self._last_text = cur
                        self._last_files = ()
                if text_changed:
                    self.on_local_text(cur)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at clipboard_bridge.py:575: %s", type(_exc).__name__, _exc)
