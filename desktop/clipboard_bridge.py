"""
Native high-speed cross-platform clipboard bridge for PivotLink.
- On Windows: uses Win32 ctypes (CF_UNICODETEXT + CF_HDROP + GetClipboardSequenceNumber)
  -> Zero subprocess overhead (<0.2ms), 100% native UTF-16LE (zero Chinese mojibake!),
     and supports detecting copied files in Windows Explorer (Ctrl+C on files).
- On macOS / Linux: falls back to pbcopy/pbpaste or wl-copy/xclip with explicit UTF-8.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import platform
import struct
import subprocess
import threading
import time
from typing import Callable, List, Optional, Tuple

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    shell32 = ctypes.windll.shell32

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

    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalUnlock.restype = wt.BOOL
    kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
    kernel32.GlobalFree.restype = wt.HGLOBAL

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
    except Exception:
        pass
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
    except Exception:
        pass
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
            except Exception:
                pass
