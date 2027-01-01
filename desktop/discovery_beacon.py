"""
Resilient UDP LAN discovery beacon (proto=2 HMAC-SHA256 with v1 backwards compatibility).

Extracted from win_net_utils.py (R05 modularization) with structured logging and
exception-resilient retry loop (R01) so transient socket/network errors never
silently kill the background beacon thread.
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional

log = logging.getLogger("mycomputer.discovery_beacon")


def _run_beacon_cycle(
    app_version: str,
    discovery_port: int,
    sign_fn: Callable[..., Dict[str, Any]],
    stop_event: Optional[threading.Event] = None,
) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sock.bind(("0.0.0.0", discovery_port))
        except OSError as exc:
            log.warning("UDP discovery port %d bind failed (%s), falling back to ephemeral port", discovery_port, exc)
            sock.bind(("0.0.0.0", 0))
        sock.settimeout(2.5)
        hostname = socket.gethostname() or "Windows PC"
        while stop_event is None or not stop_event.is_set():
            lan_ip = ""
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
            if lan_ip and lan_ip != "127.0.0.1":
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
                    if msg.startswith(b"MYCOMPUTER_DISCOVER") and lan_ip and lan_ip != "127.0.0.1":
                        parts_m = msg.split(None, 1)
                        if msg.startswith(b"MYCOMPUTER_DISCOVER_V2") and len(parts_m) == 2:
                            probe_nonce = parts_m[1].decode("utf-8", errors="ignore").strip()[:32]
                            reply_dict = dict(base_payload)
                            reply_dict.update(
                                sign_fn("mycomputer_pc", app_version, lan_ip, tport, nonce=probe_nonce or None)
                            )
                            sock.sendto(json.dumps(reply_dict, ensure_ascii=False).encode("utf-8"), addr)
                        else:
                            sock.sendto(payload, addr)
                except socket.timeout:
                    break
                except OSError as exc:
                    log.debug("UDP discovery recv/send error: %s", exc)
                    break
    finally:
        try:
            sock.close()
        except Exception:
            pass


def start_pc_discovery_beacon(
    app_version: str,
    discovery_port: int = 19812,
    sign_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    stop_event: Optional[threading.Event] = None,
    retry_delay_s: float = 2.0,
) -> threading.Thread:
    """Start the resilient daemon thread broadcasting PC presence on UDP 19812."""
    if sign_fn is None:
        from win_net_utils import sign_discovery_payload
        sign_fn = sign_discovery_payload

    def _worker() -> None:
        while stop_event is None or not stop_event.is_set():
            try:
                _run_beacon_cycle(app_version, discovery_port, sign_fn, stop_event=stop_event)
            except Exception as exc:
                log.warning("UDP discovery beacon cycle failed, retrying in %.1fs: %s", retry_delay_s, exc)
                if stop_event is not None:
                    if stop_event.wait(retry_delay_s):
                        break
                else:
                    time.sleep(retry_delay_s)

    th = threading.Thread(target=_worker, name="PcDiscoveryBeacon", daemon=True)
    th.start()
    return th
