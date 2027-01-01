"""Per-request CSP nonce & HTML template caching helpers for desktop console."""

from __future__ import annotations

import gzip
import os
import re
import secrets
import threading
from typing import Any, Dict, Tuple

from http_utils import GzipFileCache

_SCRIPT_TAG_RE = re.compile(r"<script(?![^>]*\bsrc=)(?![^>]*\bnonce=)([^>]*)>", re.IGNORECASE)

_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_CACHE: Dict[str, Any] = {"key": None, "template": ""}


def build_console_csp(nonce: str) -> str:
    return (
        "default-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; "
        f"script-src 'nonce-{nonce}'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    )


def _load_index_template(ui_file: str, local_token: str) -> str:
    try:
        st = os.stat(ui_file)
        cache_key = (ui_file, st.st_mtime_ns, st.st_size, local_token)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _INDEX_CACHE_LOCK:
            if _INDEX_CACHE["key"] == cache_key:
                return _INDEX_CACHE["template"]

    with open(ui_file, "r", encoding="utf-8") as f:
        html = f.read()
    meta_tag = f'<meta name="local-token" content="{local_token}">'
    if '<meta charset="UTF-8">' in html:
        html = html.replace('<meta charset="UTF-8">', f'<meta charset="UTF-8">\n{meta_tag}', 1)
    else:
        html = meta_tag + html

    if cache_key is not None:
        with _INDEX_CACHE_LOCK:
            _INDEX_CACHE["key"] = cache_key
            _INDEX_CACHE["template"] = html
    return html


def render_index_html(ui_file: str, local_token: str, accept_encoding: str) -> Tuple[bytes, bool, str]:
    """Render console index.html with a fresh per-request script nonce and optional gzip."""
    nonce = secrets.token_urlsafe(16)
    template = _load_index_template(ui_file, local_token)
    html = _SCRIPT_TAG_RE.sub(lambda m: f'<script nonce="{nonce}"{m.group(1)}>', template)
    raw = html.encode("utf-8")
    if GzipFileCache.accepts_gzip(accept_encoding):
        return gzip.compress(raw, compresslevel=6), True, nonce
    return raw, False, nonce
