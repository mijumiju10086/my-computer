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


def _find_open_tag_end(html: str, start: int) -> int:
    """Return index of closing `>` for an HTML opening tag, ignoring quoted attributes."""
    n = len(html)
    quote: str | None = None
    pos = start
    while pos < n:
        ch = html[pos]
        if quote is not None:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == ">":
            return pos
        pos += 1
    return -1


def _find_script_close_end(lower: str, start: int) -> int:
    """Locate end index (past `>`) of HTML5 closing `</script...>` tag."""
    n = len(lower)
    pos = start
    while pos < n:
        idx = lower.find("</script", pos)
        if idx == -1:
            return -1
        after = idx + 8
        if after < n and lower[after] not in " \t\r\n\f/>":
            pos = after
            continue
        gt = lower.find(">", after)
        if gt == -1:
            return -1
        return gt + 1
    return -1


def inject_script_nonces(html: str, nonce: str) -> str:
    """Inject CSP nonce only into real HTML <script> opening tags.

    Aligns with HTML5 tokenization: skips `<!-- ... -->` comments outside
    scripts, respects quoted attributes in opening tags, and locates closing
    script tags using the `</script[\\t\\n\\f\\r />]` boundary rule.
    """
    out: list[str] = []
    pos = 0
    n = len(html)
    lower = html.lower()
    while pos < n:
        next_comment = lower.find("<!--", pos)
        next_script = lower.find("<script", pos)
        if next_script == -1:
            out.append(html[pos:])
            break
        if next_comment != -1 and next_comment < next_script:
            comment_end = lower.find("-->", next_comment + 4)
            if comment_end == -1:
                out.append(html[pos:])
                break
            out.append(html[pos : comment_end + 3])
            pos = comment_end + 3
            continue
        after = next_script + 7
        if after < n and html[after] not in " \t\r\n\f>/":
            out.append(html[pos:after])
            pos = after
            continue
        gt = _find_open_tag_end(html, after)
        if gt == -1:
            out.append(html[pos:])
            break
        open_tag = html[next_script : gt + 1]
        out.append(html[pos:next_script])
        out.append(_SCRIPT_TAG_RE.sub(lambda m: f'<script nonce="{nonce}"{m.group(1)}>', open_tag, count=1))
        pos = gt + 1

        close_end = _find_script_close_end(lower, pos)
        if close_end == -1:
            out.append(html[pos:])
            break
        out.append(html[pos:close_end])
        pos = close_end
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
