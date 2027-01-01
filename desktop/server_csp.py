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


def inject_script_nonces(html: str, nonce: str) -> str:
    """Inject CSP nonce only into real HTML <script> opening tags.

    Uses a lightweight JS-aware state scan so `<script>` or `</script><script>`
    sequences inside string literals or comments within an inline script body
    are never misclassified as HTML script tags.
    """
    out: list[str] = []
    pos = 0
    n = len(html)
    lower = html.lower()
    while pos < n:
        start = lower.find("<script", pos)
        if start == -1:
            out.append(html[pos:])
            break
        # Ensure tag boundary after `<script`
        after = start + 7
        if after < n and html[after] not in " \t\r\n>/":
            out.append(html[pos:after])
            pos = after
            continue
        gt = html.find(">", after)
        if gt == -1:
            out.append(html[pos:])
            break
        open_tag = html[start : gt + 1]
        out.append(html[pos:start])
        out.append(_SCRIPT_TAG_RE.sub(lambda m: f'<script nonce="{nonce}"{m.group(1)}>', open_tag, count=1))
        pos = gt + 1

        # Scan inside script body skipping single/double/template strings and JS comments
        body_start = pos
        in_str: str | None = None
        in_line_comment = False
        in_block_comment = False
        while pos < n:
            ch = html[pos]
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                pos += 1
                continue
            if in_block_comment:
                if ch == "*" and pos + 1 < n and html[pos + 1] == "/":
                    in_block_comment = False
                    pos += 2
                else:
                    pos += 1
                continue
            if in_str is not None:
                if ch == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if ch == in_str:
                    in_str = None
                pos += 1
                continue
            if ch == "/" and pos + 1 < n:
                nxt = html[pos + 1]
                if nxt == "/":
                    in_line_comment = True
                    pos += 2
                    continue
                if nxt == "*":
                    in_block_comment = True
                    pos += 2
                    continue
            if ch in ("'", '"', "`"):
                in_str = ch
                pos += 1
                continue
            if lower.startswith("</script", pos):
                end_gt = html.find(">", pos + 8)
                if end_gt != -1:
                    out.append(html[body_start : end_gt + 1])
                    pos = end_gt + 1
                    break
            pos += 1
        else:
            out.append(html[body_start:])
            break
    return "".join(out)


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
