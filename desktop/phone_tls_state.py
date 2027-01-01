"""Helpers for phone TLS pinning normalization, validation, and config persistence."""

from __future__ import annotations

import hmac
from typing import Any, Dict, Tuple


def normalize_tls_fingerprint(raw: Any) -> str:
    """Return canonical uppercase 64-hex SHA-256 fingerprint or empty string."""
    s = str(raw or "").strip().upper().replace(":", "").replace(" ", "")
    if len(s) != 64:
        return ""
    if not all(ch in "0123456789ABCDEF" for ch in s):
        return ""
    return s


def normalize_tls_port(raw: Any) -> int:
    """Validate and return a TCP port in 1..65535, or 0 when unset/invalid.

    For string inputs, raw length is capped at 16 characters before stripping
    to guard against oversized leading-zero/whitespace inputs.
    """
    if raw is None or isinstance(raw, (bool, float)):
        return 0
    if isinstance(raw, int):
        port = raw
    elif isinstance(raw, str):
        if len(raw) > 16:
            return 0
        s = raw.strip()
        if not s:
            return 0
        if not (s.isascii() and s.isdigit()):
            return 0
        s_nz = s.lstrip("0")
        if not s_nz or len(s_nz) > 5:
            return 0
        port = int(s_nz)
    else:
        return 0
    return port if 1 <= port <= 65535 else 0


def load_phone_tls_fields(cfg: Dict[str, Any]) -> Tuple[int, str, bool, str]:
    """Extract normalized (port, cert_sha256, locked, host) from config dict."""
    port = normalize_tls_port(cfg.get("phone_tls_port", 0))
    fp = normalize_tls_fingerprint(cfg.get("phone_tls_cert_sha256", ""))
    locked = bool(cfg.get("phone_tls_locked", False)) and port > 0 and bool(fp)
    host = str(cfg.get("phone_tls_host", "") or "").strip()
    return (port, fp, locked, host)


def dump_phone_tls_fields(port: int, cert_sha256: str, locked: bool, host: str) -> Dict[str, Any]:
    """Serialize phone TLS lock fields for config.json persistence."""
    norm_port = normalize_tls_port(port)
    norm_fp = normalize_tls_fingerprint(cert_sha256)
    return {
        "phone_tls_port": norm_port,
        "phone_tls_cert_sha256": norm_fp,
        "phone_tls_locked": bool(locked) and norm_port > 0 and bool(norm_fp),
        "phone_tls_host": str(host or "").strip(),
    }


def check_or_lock_phone_tls(
    cur_host: str,
    cur_port: int,
    cur_fp: str,
    cur_locked: bool,
    new_host: str,
    new_port: Any,
    new_fp: Any,
) -> Tuple[int, str, bool, str]:
    """Validate fingerprint consistency when locked and return updated tuple."""
    norm_host = str(new_host or "").strip()
    norm_port = normalize_tls_port(new_port)
    norm_fp = normalize_tls_fingerprint(new_fp)
    if norm_port <= 0 or not norm_fp:
        raise ValueError("invalid phone TLS port or fingerprint")

    existing_host = str(cur_host or "").strip()
    existing_fp = normalize_tls_fingerprint(cur_fp)
    if cur_locked and existing_fp and (not existing_host or existing_host == norm_host):
        if not hmac.compare_digest(existing_fp, norm_fp):
            raise ValueError("phone TLS certificate fingerprint changed after lock")
    return (norm_port, norm_fp, True, norm_host)
