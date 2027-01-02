"""
In-Memory Clipboard History & Quick Image-to-Clipboard Bridge for My Computer (v2.2.0).

Privacy & Safety Guarantees:
- 100% in-memory ring buffer (default 20 items, zero disk persistence, cleared on exit).
- Strict payload & dimension limits (max 4 MiB per image, max 4096x4096 pixels).
- Deduplicates consecutive identical entries by SHA-256 digest.
- Supports writing PNG/JPEG images directly to Windows clipboard (CF_DIB) via GDI+.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import platform
import struct
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

IS_WINDOWS: bool = platform.system() == "Windows"

DEFAULT_MAX_ITEMS: int = 20
MAX_TEXT_CHARS: int = 100_000
MAX_IMAGE_BYTES: int = 4 * 1024 * 1024
MAX_IMAGE_DIM: int = 4096

CF_DIB = 8
GMEM_MOVEABLE = 0x0002

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"

_CLIP_GDIP_LOCK = threading.Lock()
_CLIP_GDIP_TOKEN = ctypes.c_size_t(0)
_CLIP_GDIP_READY: bool = False


def detect_image_mime_and_dims(data: bytes) -> Tuple[Optional[str], int, int]:
    if not data or len(data) < 16:
        return None, 0, 0
    if data.startswith(PNG_MAGIC) and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return "image/png", int(w), int(h)
    if data.startswith(JPEG_MAGIC):
        idx = 2
        n = len(data)
        while idx + 4 <= n:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", data[idx:idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if idx + 7 <= n:
                    h, w = struct.unpack(">HH", data[idx + 3:idx + 7])
                    return "image/jpeg", int(w), int(h)
                break
            idx += seg_len
        return "image/jpeg", 0, 0
    return None, 0, 0


def set_windows_clipboard_image_bytes(image_bytes: bytes) -> Tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "非 Windows 平台，无法写入系统图片剪贴板"

    mime, w, h = detect_image_mime_and_dims(image_bytes)
    if not mime:
        return False, "仅支持 PNG 或 JPEG 图片"
    if len(image_bytes) > MAX_IMAGE_BYTES:
        return False, "图片超过 4MB 上限"
    if w <= 0 or h <= 0 or w > MAX_IMAGE_DIM or h > MAX_IMAGE_DIM:
        return False, f"图片分辨率非法或超过 {MAX_IMAGE_DIM}x{MAX_IMAGE_DIM} 上限"

    try:
        gdiplus = ctypes.WinDLL("gdiplus")
        ole32 = ctypes.WinDLL("ole32")
        kernel32 = ctypes.WinDLL("kernel32")
        user32 = ctypes.WinDLL("user32")
        gdi32 = ctypes.WinDLL("gdi32")

        class GdiplusStartupInput(ctypes.Structure):
            _fields_ = [
                ("GdiplusVersion", ctypes.c_uint32),
                ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", ctypes.c_int32),
                ("SuppressExternalCodecs", ctypes.c_int32),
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

        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint32, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p

        ole32.CreateStreamOnHGlobal.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        ole32.CreateStreamOnHGlobal.restype = ctypes.c_long

        gdiplus.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(GdiplusStartupInput), ctypes.c_void_p]
        gdiplus.GdiplusStartup.restype = ctypes.c_int
        gdiplus.GdipCreateBitmapFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        gdiplus.GdipCreateBitmapFromStream.restype = ctypes.c_int
        gdiplus.GdipGetImageWidth.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        gdiplus.GdipGetImageWidth.restype = ctypes.c_int
        gdiplus.GdipGetImageHeight.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        gdiplus.GdipGetImageHeight.restype = ctypes.c_int
        gdiplus.GdipCreateHBITMAPFromBitmap.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32]
        gdiplus.GdipCreateHBITMAPFromBitmap.restype = ctypes.c_int
        gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]
        gdiplus.GdipDisposeImage.restype = ctypes.c_int

        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.SetClipboardData.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int

        gdi32.GetDIBits.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = ctypes.c_int

        global _CLIP_GDIP_READY
        with _CLIP_GDIP_LOCK:
            if not _CLIP_GDIP_READY:
                si = GdiplusStartupInput(1, None, 0, 0)
                if gdiplus.GdiplusStartup(ctypes.byref(_CLIP_GDIP_TOKEN), ctypes.byref(si), None) != 0:
                    return False, "GDI+ 启动失败"
                _CLIP_GDIP_READY = True

        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(image_bytes))
        if not hmem:
            return False, "内存分配失败"
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False, "锁定内存失败"
        ctypes.memmove(ptr, image_bytes, len(image_bytes))
        kernel32.GlobalUnlock(hmem)

        stream = ctypes.c_void_p()
        if ole32.CreateStreamOnHGlobal(hmem, 1, ctypes.byref(stream)) != 0:
            kernel32.GlobalFree(hmem)
            return False, "创建内存流失败"

        gp_bmp = ctypes.c_void_p()
        hbmp = ctypes.c_void_p()
        try:
            if gdiplus.GdipCreateBitmapFromStream(stream, ctypes.byref(gp_bmp)) != 0:
                return False, "图片解码失败"
            img_w = ctypes.c_uint32(0)
            img_h = ctypes.c_uint32(0)
            gdiplus.GdipGetImageWidth(gp_bmp, ctypes.byref(img_w))
            gdiplus.GdipGetImageHeight(gp_bmp, ctypes.byref(img_h))
            if img_w.value <= 0 or img_h.value <= 0 or img_w.value > MAX_IMAGE_DIM or img_h.value > MAX_IMAGE_DIM:
                return False, "图片尺寸非法或超限"

            if gdiplus.GdipCreateHBITMAPFromBitmap(gp_bmp, ctypes.byref(hbmp), 0xFFFFFFFF) != 0:
                return False, "转换位图失败"

            stride = ((int(img_w.value) * 32 + 31) // 32) * 4
            pixel_bytes = stride * int(img_h.value)
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = int(img_w.value)
            bmi.biHeight = int(img_h.value)
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0
            bmi.biSizeImage = pixel_bytes

            total_dib = ctypes.sizeof(BITMAPINFOHEADER) + pixel_bytes
            hdib = kernel32.GlobalAlloc(GMEM_MOVEABLE, total_dib)
            if not hdib:
                return False, "DIB 内存分配失败"

            hdib_owned = True
            try:
                dib_ptr = kernel32.GlobalLock(hdib)
                if not dib_ptr:
                    return False, "锁定 DIB 内存失败"
                try:
                    ctypes.memmove(dib_ptr, ctypes.byref(bmi), ctypes.sizeof(BITMAPINFOHEADER))
                    hdc = user32.GetDC(None)
                    if not hdc:
                        return False, "获取屏幕 DC 失败"
                    try:
                        rows = gdi32.GetDIBits(
                            hdc, hbmp, 0, int(img_h.value),
                            ctypes.c_void_p(dib_ptr + ctypes.sizeof(BITMAPINFOHEADER)),
                            ctypes.byref(bmi), 0,
                        )
                    finally:
                        user32.ReleaseDC(None, hdc)
                finally:
                    kernel32.GlobalUnlock(hdib)

                if rows <= 0:
                    return False, "读取 DIB 像素失败"

                if not user32.OpenClipboard(None):
                    return False, "系统剪贴板正被其他程序占用"
                try:
                    user32.EmptyClipboard()
                    if not user32.SetClipboardData(CF_DIB, hdib):
                        return False, "写入剪贴板失败"
                    hdib_owned = False
                    return True, f"已写入系统剪贴板 ({img_w.value}x{img_h.value})"
                finally:
                    user32.CloseClipboard()
            finally:
                if hdib_owned:
                    kernel32.GlobalFree(hdib)
        finally:
            if hbmp and hbmp.value:
                gdi32.DeleteObject(hbmp)
            if gp_bmp and gp_bmp.value:
                gdiplus.GdipDisposeImage(gp_bmp)
            if stream and stream.value:
                vtbl = ctypes.cast(stream, ctypes.POINTER(ctypes.c_void_p)).contents.value
                rel_addr = ctypes.cast(vtbl + 2 * ctypes.sizeof(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)).contents.value
                ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(rel_addr)(stream)
    except Exception as exc:
        return False, f"写入图片剪贴板异常: {exc}"


class ClipboardHistoryStore:
    def __init__(self, max_items: int = DEFAULT_MAX_ITEMS, max_total_bytes: int = 32 * 1024 * 1024) -> None:
        self._lock = threading.Lock()
        self._max_items = max(5, min(50, int(max_items)))
        self._max_total_bytes = max(MAX_IMAGE_BYTES, int(max_total_bytes))
        self._items: Deque[Dict[str, Any]] = deque(maxlen=self._max_items)
        self._blobs: Dict[str, bytes] = {}

    def _evict_orphan_blobs_unlocked(self) -> None:
        active_ids = {item["id"] for item in self._items}
        for stale in [k for k in self._blobs if k not in active_ids]:
            self._blobs.pop(stale, None)
        total_bytes = sum(len(b) for b in self._blobs.values())
        while total_bytes > self._max_total_bytes and len(self._blobs) > 1:
            evicted = False
            for idx in range(len(self._items) - 1, -1, -1):
                it = self._items[idx]
                if it.get("kind") == "image" and it["id"] in self._blobs:
                    blob = self._blobs.pop(it["id"], b"")
                    total_bytes -= len(blob)
                    del self._items[idx]
                    evicted = True
                    break
            if not evicted:
                break

    def push_text(self, text: str, source: str = "pc") -> Optional[Dict[str, Any]]:
        if not isinstance(text, str):
            return None
        cleaned = text[:MAX_TEXT_CHARS]
        if not cleaned.strip():
            return None
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        with self._lock:
            if self._items and self._items[0].get("sha256") == digest and self._items[0].get("kind") == "text":
                return dict(self._items[0])
            entry = {
                "id": uuid.uuid4().hex[:12],
                "kind": "text",
                "source": source,
                "preview": cleaned[:160],
                "text": cleaned,
                "chars": len(cleaned),
                "sha256": digest,
                "createdAt": int(time.time() * 1000),
            }
            self._items.appendleft(entry)
            self._evict_orphan_blobs_unlocked()
            return dict(entry)

    def push_image(
        self,
        image_bytes: bytes,
        source: str = "tablet",
        filename: str = "",
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        if not image_bytes:
            return None, "图片内容为空"
        if len(image_bytes) > MAX_IMAGE_BYTES:
            return None, "图片超过 4MB 上限"
        mime, w, h = detect_image_mime_and_dims(image_bytes)
        if not mime:
            return None, "仅支持 PNG 或 JPEG 格式"
        if w <= 0 or h <= 0 or w > MAX_IMAGE_DIM or h > MAX_IMAGE_DIM:
            return None, f"图片分辨率非法或超过 {MAX_IMAGE_DIM}x{MAX_IMAGE_DIM}"

        digest = hashlib.sha256(image_bytes).hexdigest()
        with self._lock:
            if self._items and self._items[0].get("sha256") == digest and self._items[0].get("kind") == "image":
                return dict(self._items[0]), "ok"
            item_id = uuid.uuid4().hex[:12]
            entry = {
                "id": item_id,
                "kind": "image",
                "source": source,
                "mime": mime,
                "width": w,
                "height": h,
                "bytes": len(image_bytes),
                "filename": (filename or f"clip_{item_id}.{'png' if mime == 'image/png' else 'jpg'}")[:80],
                "sha256": digest,
                "createdAt": int(time.time() * 1000),
            }
            self._items.appendleft(entry)
            self._blobs[item_id] = bytes(image_bytes)
            self._evict_orphan_blobs_unlocked()
            return dict(entry), "ok"

    def list_items(self, include_text: bool = True) -> List[Dict[str, Any]]:
        with self._lock:
            out: List[Dict[str, Any]] = []
            for item in self._items:
                rec = dict(item)
                if not include_text and rec.get("kind") == "text":
                    rec.pop("text", None)
                out.append(rec)
            return out

    def get_item(self, item_id: str) -> Tuple[Optional[Dict[str, Any]], Optional[bytes]]:
        with self._lock:
            for item in self._items:
                if item["id"] == item_id:
                    return dict(item), self._blobs.get(item_id)
            return None, None

    def apply_item(
        self,
        item_id: str,
        set_text_fn: Optional[Callable[[str], bool]] = None,
        set_image_fn: Optional[Callable[[bytes], Tuple[bool, str]]] = None,
    ) -> Dict[str, Any]:
        entry, blob = self.get_item(item_id)
        if not entry:
            return {"ok": False, "error": "该剪贴板历史条目已过期或不存在"}
        if entry["kind"] == "text":
            if set_text_fn is None:
                return {"ok": False, "error": "未配置文本剪贴板写入器"}
            ok = bool(set_text_fn(entry["text"]))
            return {"ok": ok, "kind": "text", "id": item_id}
        if entry["kind"] == "image":
            if not blob:
                return {"ok": False, "error": "图片数据已释放"}
            fn = set_image_fn or set_windows_clipboard_image_bytes
            ok, msg = fn(blob)
            return {"ok": ok, "kind": "image", "id": item_id, "message": msg}
        return {"ok": False, "error": "未知剪贴板类型"}

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._blobs.clear()

    @staticmethod
    def decode_base64_image(b64_str: str) -> bytes:
        raw = (b64_str or "").strip()
        if "," in raw and raw.startswith("data:image/"):
            raw = raw.split(",", 1)[1]
        return base64.b64decode(raw, validate=True)
