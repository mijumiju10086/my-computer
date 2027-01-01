"""Per-request CSP nonce & HTML template caching helpers for desktop console."""

from __future__ import annotations

import gzip
import os
import secrets
import threading
from html.parser import HTMLParser
from typing import Any, Dict, List, Tuple

from http_utils import GzipFileCache

_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_CACHE: Dict[str, Any] = {"key": None, "template": "", "positions": ()}


def build_console_csp(nonce: str) -> str:
    return (
        "default-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; "
        f"script-src 'nonce-{nonce}'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    )


class _ScriptNonceFinder(HTMLParser):
    """HTML5-aligned parser locating inline <script> opening tags lacking src/nonce."""

    CDATA_CONTENT_ELEMENTS = (
        "script",
        "style",
        "textarea",
        "title",
        "xmp",
        "noembed",
        "noframes",
        "iframe",
    )

    def __init__(self, line_offsets: List[int]) -> None:
        super().__init__(convert_charrefs=False)
        self._line_offsets = line_offsets
        self._in_plaintext = False
        self.insert_positions: List[int] = []

    def _record_script_tag(self, tag: str, attrs: List[Tuple[str, str | None]]) -> None:
        if self._in_plaintext:
            return
        t = tag.lower()
        if t == "plaintext":
            self._in_plaintext = True
            return
        if t != "script":
            return
        names = {k.lower() for k, _ in attrs}
        if "src" in names or "nonce" in names:
            return
        if not self.get_starttag_text():
            return
        lineno, col = self.getpos()
        start = self._line_offsets[lineno - 1] + col
        self.insert_positions.append(start + 7)  # right after "<script"

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str | None]]) -> None:
        self._record_script_tag(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, str | None]]) -> None:
        self._record_script_tag(tag, attrs)


def _compute_script_insert_positions(html: str) -> Tuple[int, ...]:
    offsets = [0]
    for idx, ch in enumerate(html):
        if ch == "\n":
            offsets.append(idx + 1)
    parser = _ScriptNonceFinder(offsets)
    parser.feed(html)
    parser.close()
    return tuple(parser.insert_positions)


def _apply_script_nonces(html: str, positions: Tuple[int, ...], nonce: str) -> str:
    if not positions:
        return html
    attr = f' nonce="{nonce}"'
    out: List[str] = []
    prev = 0
    for pos in positions:
        out.append(html[prev:pos])
        out.append(attr)
        prev = pos
    out.append(html[prev:])
    return "".join(out)


def inject_script_nonces(html: str, nonce: str) -> str:
    """Inject CSP nonce only into real HTML inline <script> opening tags.

    Uses Python's stdlib ``HTMLParser`` with raw-text/RCDATA handling for
    ``script``, ``style``, ``textarea``, ``title``, ``xmp``, ``noembed``,
    ``noframes``, and ``iframe`` (plus stops scanning after ``<plaintext>``),
    preserving all original markup byte-for-byte outside the inserted
    ``nonce="..."`` attribute.
    """
    return _apply_script_nonces(html, _compute_script_insert_positions(html), nonce)


def _load_index_template(ui_file: str, local_token: str) -> Tuple[str, Tuple[int, ...]]:
    try:
        st = os.stat(ui_file)
        cache_key = (ui_file, st.st_mtime_ns, st.st_size, local_token)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _INDEX_CACHE_LOCK:
            if _INDEX_CACHE["key"] == cache_key:
                return _INDEX_CACHE["template"], _INDEX_CACHE["positions"]

    with open(ui_file, "r", encoding="utf-8") as f:
        html = f.read()
    meta_tag = f'<meta name="local-token" content="{local_token}">'
    if '<meta charset="UTF-8">' in html:
        html = html.replace('<meta charset="UTF-8">', f'<meta charset="UTF-8">\n{meta_tag}', 1)
    else:
        html = meta_tag + html
    positions = _compute_script_insert_positions(html)

    if cache_key is not None:
        with _INDEX_CACHE_LOCK:
            _INDEX_CACHE["key"] = cache_key
            _INDEX_CACHE["template"] = html
            _INDEX_CACHE["positions"] = positions
    return html, positions


def render_index_html(ui_file: str, local_token: str, accept_encoding: str) -> Tuple[bytes, bool, str]:
    """Render console index.html with a fresh per-request script nonce and optional fast gzip."""
    nonce = secrets.token_urlsafe(16)
    template, positions = _load_index_template(ui_file, local_token)
    html = _apply_script_nonces(template, positions, nonce)
    raw = html.encode("utf-8")
    if GzipFileCache.accepts_gzip(accept_encoding):
        return gzip.compress(raw, compresslevel=1), True, nonce
    return raw, False, nonce
