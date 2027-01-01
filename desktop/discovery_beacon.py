"""
Resilient UDP LAN discovery beacon (proto=2 HMAC-SHA256 with v1 backwards compatibility).

Extracted from win_net_utils.py (R05 modularization) with structured logging,
exception-resilient exponential backoff retry loop (R01/M2), strict v2 nonce
whitelist, and per-IP probe rate limiting (L4).
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import json
import logging
import math
import re
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple, Union

log = logging.getLogger("mycomputer.discovery_beacon")

_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_RATE_WINDOW_S: float = 1.0
_RATE_MAX_PER_IP: int = 5
_RATE_MAX_TRACKED_IPS: int = 256


def _is_finite_number(value: Any) -> bool:
    """Return True only for exact built-in int/float (excluding bool/subclasses) that are finite."""
    if type(value) is int:
        try:
            return math.isfinite(value)
        except OverflowError:
            return False
    if type(value) is float:
        return math.isfinite(value)
    return False


def _is_within_window(
    now_ts: Union[int, float],
    start_ts: Union[int, float],
    window_s: Union[int, float],
) -> bool:
    """Return True if now_ts - start_ts < window_s without raising OverflowError.

    Mixed int/float subtraction raises OverflowError when an int exceeds float
    range (int-int is arbitrary precision; float-float yields +/-inf). On
    OverflowError, falls back to ``now_ts < start_ts`` (forward jump ->
    expired/False, rollback -> kept/True).
    """
    try:
        delta = now_ts - start_ts
    except OverflowError:
        return now_ts < start_ts
    return delta < window_s


class _ProbeRateLimiter:
    def __init__(
        self,
        window_s: Union[int, float] = _RATE_WINDOW_S,
        max_per_ip: int = _RATE_MAX_PER_IP,
        max_tracked_ips: int = _RATE_MAX_TRACKED_IPS,
    ) -> None:
        self.window_s = window_s
        self.max_per_ip = max_per_ip
        self.max_tracked_ips = max_tracked_ips
        self._hits: Dict[str, Tuple[Union[int, float], int]] = {}

    def allow(self, ip: str, now: Optional[Union[int, float]] = None) -> bool:
        """Check per-IP quota. Strictly requires exact built-in int limits and int/float window_s/now."""
        if (
            type(self.max_tracked_ips) is not int
            or type(self.max_per_ip) is not int
            or self.max_tracked_ips <= 0
            or self.max_per_ip <= 0
            or not _is_finite_number(self.window_s)
            or self.window_s <= 0
        ):
            return False
        ts = time.monotonic() if now is None else now
        if not _is_finite_number(ts):
            return False
        if ip not in self._hits and len(self._hits) >= self.max_tracked_ips:
            self._hits = {k: v for k, v in self._hits.items() if _is_within_window(ts, v[0], self.window_s)}
            if len(self._hits) >= self.max_tracked_ips:
                return False
        rec = self._hits.get(ip)
        if rec is None or not _is_within_window(ts, rec[0], self.window_s):
            self._hits[ip] = (ts, 1)
            return True
        start_ts, count = rec
        if count >= self.max_per_ip:
            return False
        self._hits[ip] = (start_ts, count + 1)
        return True


def _sanitize_nonce(raw: bytes) -> Optional[str]:
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    if _NONCE_RE.fullmatch(text):
        return text
    return None


def _run_beacon_cycle(
    app_version: str,
    discovery_port: int,
    sign_fn: Callable[..., Dict[str, Any]],
    stop_event: Optional[threading.Event] = None,
    bind_host: str = "0.0.0.0",
    lan_ip_override: Optional[str] = None,
    tablet_port_override: Optional[int] = None,
    ready_event: Optional[threading.Event] = None,
    bound_port_out: Optional[list] = None,
) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ephemeral_fallback = False
    limiter = _ProbeRateLimiter()
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sock.bind((bind_host, discovery_port))
        except OSError as exc:
            ephemeral_fallback = True
            log.warning("UDP discovery port %d bind failed (%s), falling back to ephemeral port", discovery_port, exc)
            sock.bind((bind_host, 0))
        if bound_port_out is not None:
            bound_port_out.append(sock.getsockname()[1])
        if ready_event is not None:
            ready_event.set()
        sock.settimeout(0.5 if stop_event is not None else 2.5)
        hostname = socket.gethostname() or "Windows PC"
        rebind_deadline = time.monotonic() + 15.0 if ephemeral_fallback and discovery_port > 0 else float("inf")
        while stop_event is None or not stop_event.is_set():
            if ephemeral_fallback and time.monotonic() >= rebind_deadline:
                # Re-attempt binding the canonical discovery port periodically.
                break
            lan_ip = ""
            if lan_ip_override is not None:
                lan_ip = lan_ip_override
                tport = int(tablet_port_override or 19801)
            else:
                try:
                    from tablet_server import detect_pc_lan_ip, TABLET_PORT
                    lan_ip = detect_pc_lan_ip()
                    tport = TABLET_PORT
                except Exception as exc:
                    log.debug("detect_pc_lan_ip fallback to port 19801: %s", exc)
                    tport = 19801
            base_payload: Dict[str, Any] = {
                "service": "mycomputer_pc",
                "version": app_version,
                "pcName": hostname,
                "host": lan_ip,
                "port": tport,
            }
            base_payload.update(sign_fn("mycomputer_pc", app_version, lan_ip, tport))
            payload = json.dumps(base_payload, ensure_ascii=False).encode("utf-8")
            if lan_ip and lan_ip != "127.0.0.1" and lan_ip_override is None:
                targets = [("255.255.255.255", discovery_port)]
                parts = lan_ip.split(".")
                if len(parts) == 4:
                    targets.append((f"{parts[0]}.{parts[1]}.{parts[2]}.255", discovery_port))
                for tgt in targets:
                    try:
                        sock.sendto(payload, tgt)
                    except OSError as exc:
                        log.debug("UDP discovery broadcast to %s failed: %s", tgt, exc)
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline and (stop_event is None or not stop_event.is_set()):
                try:
                    data, addr = sock.recvfrom(512)
                    msg = data.strip()
                    if not (msg.startswith(b"MYCOMPUTER_DISCOVER") and lan_ip and (lan_ip != "127.0.0.1" or lan_ip_override is not None)):
                        continue
                    if not limiter.allow(addr[0]):
                        continue
                    parts_m = msg.split(None, 1)
                    if msg.startswith(b"MYCOMPUTER_DISCOVER_V2") and len(parts_m) == 2:
                        probe_nonce = _sanitize_nonce(parts_m[1])
                        if probe_nonce is None:
                            log.debug("Ignoring malformed discovery v2 nonce from %s", addr[0])
                            continue
                        reply_dict = dict(base_payload)
                        reply_dict.update(
                            sign_fn("mycomputer_pc", app_version, lan_ip, tport, nonce=probe_nonce)
                        )
                        sock.sendto(json.dumps(reply_dict, ensure_ascii=False).encode("utf-8"), addr)
                    else:
                        sock.sendto(payload, addr)
                except socket.timeout:
                    continue
                except OSError as exc:
                    log.debug("UDP discovery recv/send error: %s", exc)
                    break
    finally:
        try:
            sock.close()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at discovery_beacon.py:204: %s", type(_exc).__name__, _exc)


def start_pc_discovery_beacon(
    app_version: str,
    discovery_port: int = 19812,
    sign_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    stop_event: Optional[threading.Event] = None,
    retry_delay_s: float = 2.0,
    max_backoff_s: float = 30.0,
) -> threading.Thread:
    """Start the resilient daemon thread broadcasting PC presence on UDP 19812."""
    if sign_fn is None:
        from win_net_utils import sign_discovery_payload
        sign_fn = sign_discovery_payload

    def _worker() -> None:
        consecutive_failures = 0
        while stop_event is None or not stop_event.is_set():
            try:
                _run_beacon_cycle(app_version, discovery_port, sign_fn, stop_event=stop_event)
                consecutive_failures = 0
            except Exception as exc:
                consecutive_failures += 1
                delay = min(max_backoff_s, retry_delay_s * (2 ** min(consecutive_failures - 1, 5)))
                log.warning(
                    "UDP discovery beacon cycle failed (attempt %d), retrying in %.2fs: %s",
                    consecutive_failures,
                    delay,
                    exc,
                )
                if stop_event is not None:
                    if stop_event.wait(delay):
                        break
                else:
                    time.sleep(delay)

    th = threading.Thread(target=_worker, name="PcDiscoveryBeacon", daemon=True)
    th.start()
    return th
