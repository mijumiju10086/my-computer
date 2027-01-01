"""Shared HTTP hardening & performance utilities for My Computer desktop servers.

Provides:
- GzipFileCache: thread-safe mtime+size-keyed gzip compression cache for static HTML assets.
- SlidingWindowRateLimiter: per-IP sliding-window burst rate limiter for pairing endpoints.
- read_app_version: reads canonical APP_VERSION from desktop/server.py without circular imports.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import gzip
import os
import re
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional, Tuple


class GzipFileCache:
    """Caches raw and gzipped bytes of static files keyed by (mtime_ns, size)."""

    def __init__(self, compresslevel: int = 6, min_bytes: int = 1024, max_entries: int = 64) -> None:
        self._lock = threading.Lock()
        self._compresslevel = compresslevel
        self._min_bytes = min_bytes
        self._max_entries = max(1, int(max_entries))
        self._cache: Dict[str, Tuple[int, int, bytes, bytes]] = {}

    @staticmethod
    def accepts_gzip(accept_encoding: str) -> bool:
        if not accept_encoding:
            return False
        for part in accept_encoding.lower().split(","):
            token = part.strip().split(";")[0].strip()
            if token == "gzip":
                # Respect explicit q=0 / q=0.0 / q=0.000 rejection
                if re.search(r";\s*q\s*=\s*0+(?:\.0+)?(?:\s*;|$)", part):
                    return False
                return True
        return False

    def get(self, file_path: str, accept_encoding: str = "") -> Tuple[bytes, bool]:
        st = os.stat(file_path)
        key_mtime = st.st_mtime_ns
        key_size = st.st_size
        with self._lock:
            cached = self._cache.get(file_path)
            if cached and cached[0] == key_mtime and cached[1] == key_size:
                raw_bytes, gz_bytes = cached[2], cached[3]
            else:
                raw_bytes, gz_bytes = None, None
        if raw_bytes is None:
            with open(file_path, "rb") as f:
                raw_bytes = f.read()
            if len(raw_bytes) >= self._min_bytes:
                gz_bytes = gzip.compress(raw_bytes, compresslevel=self._compresslevel)
            else:
                gz_bytes = b""
            with self._lock:
                if len(self._cache) >= self._max_entries and file_path not in self._cache:
                    oldest_key = next(iter(self._cache))
                    self._cache.pop(oldest_key, None)
                self._cache[file_path] = (key_mtime, key_size, raw_bytes, gz_bytes)

        if gz_bytes and self.accepts_gzip(accept_encoding):
            return gz_bytes, True
        return raw_bytes, False


class SlidingWindowRateLimiter:
    """Thread-safe per-IP sliding-window rate limiter."""

    def __init__(self, max_requests: int = 12, window_sec: float = 60.0) -> None:
        self._lock = threading.Lock()
        self._max_requests = max(1, int(max_requests))
        self._window_sec = max(1.0, float(window_sec))
        self._hits: Dict[str, Deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> Tuple[bool, int]:
        ts = time.monotonic() if now is None else float(now)
        k = (key or "global").strip() or "global"
        cutoff = ts - self._window_sec
        with self._lock:
            if len(self._hits) > 512:
                stale = [
                    hk for hk, hq in self._hits.items()
                    if not hq or hq[-1] <= cutoff
                ]
                for hk in stale:
                    self._hits.pop(hk, None)
            q = self._hits.get(k)
            if q is None:
                q = deque()
                self._hits[k] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self._max_requests:
                retry_after = max(1, int(self._window_sec - (ts - q[0])) + 1)
                return False, retry_after
            q.append(ts)
            return True, 0

    def reset(self, key: str) -> None:
        k = (key or "global").strip() or "global"
        with self._lock:
            self._hits.pop(k, None)


def read_app_version(desktop_dir: str, default: str = "2.2.4") -> str:
    server_py = os.path.join(desktop_dir, "server.py")
    try:
        with open(server_py, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(8192)
        m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', head)
        if m:
            return m.group(1)
    except OSError as _exc:
        _mc_logger.debug("suppressed %s at http_utils.py:118: %s", type(_exc).__name__, _exc)
    return default


def parse_strict_content_length(
    headers: Any,
    max_bytes: int,
    allow_empty: bool = False,
) -> Tuple[Optional[int], Optional[str]]:
    """Strictly validate Transfer-Encoding and Content-Length headers.

    Returns (length, error_code):
      - error_code is None on success (length is int >= 0).
      - error_code in ("chunked", "duplicate", "missing", "invalid", "too_large") on failure.
    """
    te_vals = headers.get_all("Transfer-Encoding") if hasattr(headers, "get_all") else None
    if te_vals is not None:
        if any(str(v or "").strip() for v in te_vals):
            return None, "chunked"
    elif str(headers.get("Transfer-Encoding") or "").strip():
        return None, "chunked"

    cl_vals = headers.get_all("Content-Length") if hasattr(headers, "get_all") else None
    if cl_vals is None:
        raw_cl = headers.get("Content-Length")
        cl_vals = [] if raw_cl is None else [raw_cl]
    if len(cl_vals) > 1:
        return None, "duplicate"
    if not cl_vals:
        return (0, None) if allow_empty else (None, "missing")
    cl_s = "" if cl_vals[0] is None else str(cl_vals[0]).strip()
    if cl_s == "":
        return None, "invalid"
    if not (cl_s.isascii() and cl_s.isdigit()):
        return None, "invalid"
    if len(cl_s) > 16:
        return None, "too_large"
    length = int(cl_s, 10)
    if length > max_bytes:
        return None, "too_large"
    return length, None
