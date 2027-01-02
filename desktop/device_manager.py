"""
Paired Device Manager & Live Transport Tracker for My Computer (v2.2.0).

Tracks paired tablets/phones, custom user aliases, active transport channel
('wifi' | 'usb' | 'bluetooth'), last-seen timestamp, and instant token revocation/kick.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import ipaddress
import threading
import time
from typing import Any, Callable, Dict, List, Optional

VALID_TRANSPORTS = ("wifi", "usb", "bluetooth", "unknown")


def infer_transport_from_ip(remote_ip: str, hint: str = "") -> str:
    h = (hint or "").strip().lower()
    if h in VALID_TRANSPORTS:
        return h
    ip = (remote_ip or "").strip()
    if ip in ("127.0.0.1", "::1", "localhost"):
        return "usb"
    try:
        addr = ipaddress.ip_address(ip)
        if addr.is_private:
            return "wifi"
    except ValueError as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return "unknown"


class DeviceManager:
    MAX_DEVICES = 64
    MAX_REVOKED_IDS = 256

    def __init__(self, on_revoke: Optional[Callable[[str], None]] = None) -> None:
        self._lock = threading.Lock()
        self._devices: Dict[str, Dict[str, Any]] = {}
        self._revoked_ids: Dict[str, None] = {}
        self._on_revoke = on_revoke

    def register_or_touch(
        self,
        device_id: str,
        name: str = "",
        device_type: str = "tablet",
        remote_ip: str = "",
        transport: str = "",
        allow_unrevoke: bool = False,
    ) -> Dict[str, Any]:
        did = (device_id or "").strip()[:64]
        if not did:
            raise ValueError("device_id is required")
        now_ms = int(time.time() * 1000)
        resolved_transport = infer_transport_from_ip(remote_ip, transport)
        with self._lock:
            if did in self._revoked_ids:
                if not allow_unrevoke:
                    return {"deviceId": did, "revoked": True}
                self._revoked_ids.pop(did, None)
            existing = self._devices.get(did)
            if existing:
                if name and not existing.get("alias"):
                    existing["name"] = name[:64]
                if remote_ip:
                    existing["remoteIp"] = remote_ip[:64]
                if resolved_transport != "unknown":
                    existing["transport"] = resolved_transport
                existing["lastSeen"] = now_ms
                existing["revoked"] = False
                return dict(existing)

            rec = {
                "deviceId": did,
                "name": (name or did)[:64],
                "alias": "",
                "deviceType": (device_type or "tablet")[:24],
                "transport": resolved_transport,
                "remoteIp": (remote_ip or "")[:64],
                "pairedAt": now_ms,
                "lastSeen": now_ms,
                "revoked": False,
            }
            if len(self._devices) >= self.MAX_DEVICES:
                oldest_did = min(self._devices, key=lambda k: self._devices[k].get("lastSeen", 0))
                self._devices.pop(oldest_did, None)
            self._devices[did] = rec
            return dict(rec)

    def rename_device(self, device_id: str, alias: str) -> Dict[str, Any]:
        did = (device_id or "").strip()
        clean_alias = (alias or "").strip()[:48]
        with self._lock:
            rec = self._devices.get(did)
            if not rec:
                return {"ok": False, "error": "设备不存在"}
            rec["alias"] = clean_alias
            return {"ok": True, "device": dict(rec)}

    def revoke_device(self, device_id: str) -> Dict[str, Any]:
        did = (device_id or "").strip()[:64]
        if not did:
            return {"ok": False, "error": "设备不存在或已解绑"}
        with self._lock:
            rec = self._devices.pop(did, None)
            self._revoked_ids.pop(did, None)
            self._revoked_ids[did] = None
            while len(self._revoked_ids) > self.MAX_REVOKED_IDS:
                self._revoked_ids.pop(next(iter(self._revoked_ids)), None)
        if self._on_revoke is not None:
            try:
                self._on_revoke(did)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        if not rec:
            return {"ok": False, "error": "设备不存在或已解绑"}
        return {"ok": True, "revokedDeviceId": did}

    def is_revoked(self, device_id: str) -> bool:
        with self._lock:
            return (device_id or "").strip() in self._revoked_ids

    def list_devices(self, active_window_sec: int = 30) -> List[Dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        cutoff = now_ms - max(5, int(active_window_sec)) * 1000
        with self._lock:
            items = []
            for rec in self._devices.values():
                item = dict(rec)
                item["displayName"] = rec["alias"] or rec["name"]
                item["online"] = rec["lastSeen"] >= cutoff
                items.append(item)
        items.sort(key=lambda d: (not d["online"], -d["lastSeen"]))
        return items
