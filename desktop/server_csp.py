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
_SCRIPT_BLOCK_RE = re.compile(
    r"(<script(?P<attrs>[^>]*)>)(?P<body>.*?)(</script\s*>)",
    re.IGNORECASE | re.DOTALL,
)

_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_CACHE: Dict[str, Any] = {"key": None, "template": ""}


def build_console_csp(nonce: str) -> str:
    return (
        "default-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; "
        f"script-src 'nonce-{nonce}'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    )


def inject_script_nonces(html: str, nonce: str) -> str:
    """Inject CSP nonce only into real HTML <script> opening tags, never inside JS strings/comments."""
    def _repl(match: re.Match[str]) -> str:
        open_tag = match.group(1)
        body = match.group("body")
        close_tag = match.group(4)
        new_open = _SCRIPT_TAG_RE.sub(lambda m: f'<script nonce="{nonce}"{m.group(1)}>', open_tag, count=1)
        return new_open + body + close_tag

    return _SCRIPT_BLOCK_RE.sub(_repl, html)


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
    """Render console index.html with a fresh per-request script nonce and optional fast gzip."""
    nonce = secrets.token_urlsafe(16)
    template = _load_index_template(ui_file, local_token)
    html = inject_script_nonces(template, nonce)
    raw = html.encode("utf-8")
    if GzipFileCache.accepts_gzip(accept_encoding):
        return gzip.compress(raw, compresslevel=1), True, nonce
    return raw, False, nonce
