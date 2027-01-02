"""
My Computer — Android Tablet / Cross-Platform LAN Companion Server (Port 19801).
Provides a full-screen PWA for Android tablets (Top Virtual PC Keyboard + Bottom Large
Precision Touchpad, Xbox 360 Virtual Gamepad, Clipboard Sync, File Upload, Settings & Privacy)
with one-time 6-digit PIN authentication and persistent SHA-256 trusted device tokens.

v1.6.1 Fixes:
- HTTP/1.1 persistent keep-alive connections (eliminates TCP TIME_WAIT exhaustion on 8ms mouse moves).
- Full CORS + Private Network Access (Access-Control-Allow-Private-Network: true, Access-Control-Max-Age: 86400).
- /api/cmd supports single command OR batched {"cmds": [...]} and returns uipiBlocked diagnostic.
- /api/pair_harmony default phonePort fixed from 19788 -> 19810 (matches HarmonyOS LinkServer).
- /api/upload filename sanitization + automatic collision deduplication.
- Safe HTTP/1.1 body draining on early 401 POST responses.
"""
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import gzip
import hashlib
import hmac
import http.server
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import socket
import socketserver
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from clipboard_bridge import (
    get_clipboard_image_png,
    get_clipboard_text,
    set_clipboard_image_png,
    set_clipboard_text,
)
from bg_theme import BG_PRESETS, load_bg_theme, save_bg_theme
from clipboard_history import (
    ClipboardHistoryStore,
    MAX_IMAGE_BYTES,
    detect_image_mime_and_dims,
    set_windows_clipboard_image_bytes,
)
from device_manager import DeviceManager
from diagnostics import run_diagnostics
from pc_control import execute_pc_command, get_last_uipi_blocked
from screen_stream import (
    capture_jpeg,
    get_virtual_desktop_rect,
    issue_screen_ticket,
    list_monitors,
    resolve_screen_ticket_peer,
    revoke_screen_tickets_for_peer,
    verify_screen_ticket,
)
from http_utils import (
    GzipFileCache,
    SlidingWindowRateLimiter,
    parse_strict_content_length,
    read_app_version,
)
from tls_cert import build_tls_server_context, ensure_lan_tls_cert
from usb_tunnel import UsbTunnelManager, detect_virtual_displays
from vdd_manager import (
    enable_extend_display,
    get_vdd_status,
    install_vdd_uac,
    notify_extended_stream_state,
    restore_single_display,
    set_auto_restore,
    start_vdd_disconnect_watchdog,
    touch_extended_activity,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SERVER_VERSION = read_app_version(BASE_DIR)
_HTML_GZIP_CACHE = GzipFileCache(compresslevel=6, min_bytes=1024)
_HTML_SPLIT_CACHE_LOCK = threading.Lock()
_HTML_SPLIT_CACHE: Dict[str, Tuple[int, int, bytes, bytes]] = {}
_HTML_SPLIT_CACHE_MAX_ENTRIES = 16
_SCRIPT_TAG_RE = re.compile(rb"<script(?:\s[^>]*)?>", re.IGNORECASE)


def _render_html_with_script_nonce(path: str, csp_nonce: str) -> bytes:
    """Inject a per-response CSP nonce into the single <script> tag using an fstat-keyed byte cache."""
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        key_mtime = st.st_mtime_ns
        key_size = st.st_size
        with _HTML_SPLIT_CACHE_LOCK:
            cached = _HTML_SPLIT_CACHE.get(path)
            if cached is not None and cached[0] == key_mtime and cached[1] == key_size:
                prefix, suffix = cached[2], cached[3]
            else:
                raw = f.read()
                matches = list(_SCRIPT_TAG_RE.finditer(raw))
                if len(matches) != 1:
                    raise ValueError(
                        f"Expected exactly 1 <script> tag in {path}, found {len(matches)}"
                    )
                if matches[0].group(0) != b"<script>":
                    raise ValueError(
                        f"Expected lowercase attribute-free <script> tag in {path}, "
                        f"got {matches[0].group(0)!r}"
                    )
                m = matches[0]
                prefix = raw[:m.start()]
                suffix = raw[m.end():]
                if len(_HTML_SPLIT_CACHE) >= _HTML_SPLIT_CACHE_MAX_ENTRIES and path not in _HTML_SPLIT_CACHE:
                    oldest_key = next(iter(_HTML_SPLIT_CACHE))
                    _HTML_SPLIT_CACHE.pop(oldest_key, None)
                _HTML_SPLIT_CACHE[path] = (key_mtime, key_size, prefix, suffix)
    tag = f'<script nonce="{csp_nonce}">'.encode("utf-8")
    return prefix + tag + suffix
PAIR_RATE_LIMITER = SlidingWindowRateLimiter(max_requests=12, window_sec=60.0)
APK_RATE_LIMITER = SlidingWindowRateLimiter(max_requests=10, window_sec=60.0)


def _resolve_apk_path() -> str:
    root_dir = os.path.dirname(BASE_DIR)
    for cand in (
        os.path.join(BASE_DIR, "ui", "MyComputerTablet.apk"),
        os.path.join(root_dir, "android_tablet", "build", "MyComputerTablet.apk"),
        os.path.join(root_dir, "MyComputerTablet.apk"),
    ):
        if os.path.isfile(cand):
            return cand
    return ""
TABLET_UI_FILE = os.path.join(BASE_DIR, "ui", "tablet.html")
TABLET_CSS_FILE = os.path.join(BASE_DIR, "ui", "tablet.css")
_UI_ICON_FILE = os.path.join(BASE_DIR, "ui", "icon.png")
_LEGACY_ICON_FILE = os.path.abspath(
    os.path.join(BASE_DIR, "..", "harmony", "AppScope", "resources", "base", "media", "app_icon.png")
)
ICON_FILE = _UI_ICON_FILE if os.path.isfile(_UI_ICON_FILE) else _LEGACY_ICON_FILE
_LOCAL_APPDATA = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
DATA_DIR = os.environ.get("MYCOMPUTER_DATA_DIR") or os.path.join(_LOCAL_APPDATA, "MyComputer")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    import tempfile
    DATA_DIR = os.path.join(tempfile.gettempdir(), "MyComputer")
    os.makedirs(DATA_DIR, exist_ok=True)
PEERS_FILE = os.path.join(DATA_DIR, "tablet_peers.json")
_old_peers_path = os.path.join(BASE_DIR, "tablet_peers.json")
if os.path.isfile(_old_peers_path) and not os.path.isfile(PEERS_FILE):
    try:
        with open(_old_peers_path, "rb") as _src, open(PEERS_FILE, "wb") as _dst:
            _dst.write(_src.read())
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
RECEIVED_DIR = os.path.join(DATA_DIR, "received_files")
try:
    os.makedirs(RECEIVED_DIR, exist_ok=True)
except OSError:
    import tempfile
    RECEIVED_DIR = os.path.join(tempfile.gettempdir(), "MyComputer", "received_files")
    os.makedirs(RECEIVED_DIR, exist_ok=True)
ON_TABLET_CLIPBOARD = None
_FILE_SOURCES_LOCK = threading.Lock()


def _file_sources_path() -> str:
    return os.path.join(RECEIVED_DIR, ".file_sources.json")


def load_file_sources() -> Dict[str, Dict[str, Any]]:
    with _FILE_SOURCES_LOCK:
        p = _file_sources_path()
        if not os.path.isfile(p):
            return {}
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def record_file_source(filename: str, device_id: str, device_name: str, device_type: str = "tablet") -> None:
    if not filename:
        return
    with _FILE_SOURCES_LOCK:
        p = _file_sources_path()
        data: Dict[str, Any] = {}
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    data = raw
            except Exception:
                data = {}
        # Prune stale entries for files that no longer exist in RECEIVED_DIR
        stale_keys = [k for k in data.keys() if not os.path.isfile(os.path.join(RECEIVED_DIR, os.path.basename(k)))]
        for k in stale_keys:
            data.pop(k, None)
        data[os.path.basename(filename)] = {
            "deviceId": str(device_id or ""),
            "deviceName": str(device_name or "平板"),
            "deviceType": str(device_type or "tablet"),
            "uploadedAt": int(time.time()),
        }
        tmp = f"{p}.{secrets.token_hex(3)}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        except OSError:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


def _resolve_peer_name(peer_id: str) -> str:
    if not peer_id:
        return "平板"
    try:
        for p in TABLET_PEERS.list_public():
            if p.get("id") == peer_id:
                return str(p.get("alias") or p.get("name") or "平板")
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return "平板"
ON_AUDIT_EVENT = None
ON_HARMONY_REVOKED = None
CLIPBOARD_HISTORY = ClipboardHistoryStore(max_items=20)
USB_TUNNEL = UsbTunnelManager()
DEVICE_MANAGER = DeviceManager()
BT_STATUS_PROVIDER = None

MAX_STREAM_CLIENTS = 3
_ACTIVE_STREAMS_LOCK = threading.Lock()
_ACTIVE_STREAMS: Dict[str, Tuple[str, threading.Event, threading.Event, Any]] = {}


def _notify_screen_dirty() -> None:
    """Wake all active MJPEG stream threads immediately after input events so next frame ships with 0ms wait."""
    with _ACTIVE_STREAMS_LOCK:
        for _okey, _stop_ev, dirty_ev, _conn in _ACTIVE_STREAMS.values():
            dirty_ev.set()

_VDD_CACHE_LOCK = threading.Lock()
_VDD_CACHE_TS: float = 0.0
_VDD_CACHE_DATA: Optional[Dict[str, Any]] = None
_VDD_CACHE_TTL_SEC: float = 20.0


def _get_cached_virtual_displays(force_refresh: bool = False) -> Dict[str, Any]:
    global _VDD_CACHE_TS, _VDD_CACHE_DATA
    now = time.monotonic()
    with _VDD_CACHE_LOCK:
        if not force_refresh and _VDD_CACHE_DATA is not None and (now - _VDD_CACHE_TS) < _VDD_CACHE_TTL_SEC:
            return dict(_VDD_CACHE_DATA)
    try:
        info = detect_virtual_displays()
    except Exception:
        info = {"hasVirtualDisplay": False, "virtualAdapters": [], "guide": ""}
    with _VDD_CACHE_LOCK:
        _VDD_CACHE_TS = time.monotonic()
        _VDD_CACHE_DATA = dict(info)
    return dict(info)


def _is_allowed_cors_origin(origin: str) -> bool:
    o = str(origin or "").strip()
    if not o:
        return False
    if o.startswith("file://"):
        return True
    try:
        u = urllib.parse.urlparse(o)
        if u.scheme not in ("http", "https"):
            return False
        host = (u.hostname or "").strip().lower()
        if not host:
            return False
        if host in ("localhost", "127.0.0.1", "::1"):
            return True
        return _is_private_or_loopback_ip(host)
    except Exception:
        return False


def _audit_action(action: str, peer_id: str, client_ip: str, detail: str = "") -> None:
    if callable(ON_AUDIT_EVENT):
        try:
            ON_AUDIT_EVENT(action, peer_id, client_ip, detail)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
    "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
}


def _is_private_or_loopback_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(ip_str or "").strip())
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


_UPLOAD_PATH_LOCK = threading.Lock()
_IN_FLIGHT_UPLOAD_PATHS: set[str] = set()


_UPLOAD_SEM = threading.BoundedSemaphore(4)
_UPLOAD_FREE_MARGIN_BYTES = 64 * 1024 * 1024


def _release_upload_path(dest: str) -> None:
    if not dest:
        return
    key = os.path.normcase(os.path.abspath(dest))
    with _UPLOAD_PATH_LOCK:
        _IN_FLIGHT_UPLOAD_PATHS.discard(key)


def _safe_unique_upload_path(target_dir: str, raw_name: str, reserve: bool = False) -> tuple[str, str]:
    base = os.path.basename(str(raw_name or "").replace("\\", "/"))
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).replace("..", "_").strip(" .")
    if not cleaned:
        cleaned = f"tablet_{int(time.time())}.bin"
    if len(cleaned) > 180:
        stem_cut, ext_cut = os.path.splitext(cleaned)
        cleaned = stem_cut[: max(1, 180 - len(ext_cut))] + ext_cut
    first_part = cleaned.split(".")[0].lower()
    if first_part in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    stem, ext = os.path.splitext(cleaned)
    with _UPLOAD_PATH_LOCK:
        candidate = cleaned
        idx = 1
        while True:
            full_path = os.path.join(target_dir, candidate)
            norm_key = os.path.normcase(os.path.abspath(full_path))
            if not os.path.exists(full_path) and not os.path.islink(full_path) and norm_key not in _IN_FLIGHT_UPLOAD_PATHS:
                if reserve:
                    _IN_FLIGHT_UPLOAD_PATHS.add(norm_key)
                return full_path, candidate
            candidate = f"{stem}_{idx}{ext}"
            idx += 1


def detect_pc_lan_ip() -> str:
    # Prefer local private non-loopback IPv4 interfaces without probing public DNS (zero external traffic).
    candidates: List[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                candidates.append(ip)
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    for ip in candidates:
        try:
            if ipaddress.ip_address(ip).is_private:
                return ip
        except ValueError as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    if candidates:
        return candidates[0]
    # Fallback: local RFC1918 route table lookup (never sends packets on UDP connect)
    for probe in ("192.168.0.1", "10.255.255.255"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((probe, 1))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127."):
                    return ip
            finally:
                s.close()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return "127.0.0.1"


class TabletPeerStore:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._peers: List[Dict[str, Any]] = []
        self.pin: str = ""
        self._failed_pin_count: int = 0
        self._pin_locked_until: float = 0.0
        self._failed_by_ip: Dict[str, int] = {}
        self._locked_until_by_ip: Dict[str, float] = {}
        self._last_pin_error: str = ""
        self._telemetry: Dict[str, Dict[str, Any]] = {}
        self._rotate_pin()
        self._load()

    def _rotate_pin(self) -> None:
        self.pin = f"{secrets.randbelow(900000) + 100000}"

    def _load(self) -> None:
        try:
            if os.path.exists(self._path):
                with open(self._path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self._peers = data
        except Exception:
            self._peers = []

    def _save(self) -> None:
        tmp = f"{self._path}.tmp.{os.getpid()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._peers, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def resolve_peer_id(self, token: str) -> str:
        if not token:
            return ""
        h = _sha256(token)
        now = int(time.time())
        with self._lock:
            for p in self._peers:
                stored_h = str(p.get("tokenHash") or "")
                if stored_h and hmac.compare_digest(stored_h, h):
                    p["lastSeen"] = now
                    return str(p.get("id") or "")
            return ""

    def verify_token(self, token: str) -> bool:
        return bool(self.resolve_peer_id(token))

    def _check_pin_locked(self, pin: str, client_ip: str = "global") -> Tuple[bool, str]:
        now = time.time()
        if len(self._locked_until_by_ip) > 512:
            for k in [k for k, t in self._locked_until_by_ip.items() if t <= now]:
                self._locked_until_by_ip.pop(k, None)
                self._failed_by_ip.pop(k, None)
        if len(self._failed_by_ip) > 512:
            for k in list(self._failed_by_ip.keys()):
                if self._locked_until_by_ip.get(k, 0.0) <= now:
                    self._failed_by_ip.pop(k, None)
        ip_key = client_ip or "global"
        ip_lock = self._locked_until_by_ip.get(ip_key, 0.0)
        if now < ip_lock:
            rem = int(ip_lock - now) + 1
            msg = f"配对码错误次数过多，请 {rem} 秒后重试"
            self._last_pin_error = msg
            return False, msg
        if now < self._pin_locked_until:
            rem = int(self._pin_locked_until - now) + 1
            msg = f"配对码错误次数过多，请 {rem} 秒后重试"
            self._last_pin_error = msg
            return False, msg
        cand = (pin or "").strip()
        if not cand or not hmac.compare_digest(cand, self.pin):
            cnt = self._failed_by_ip.get(ip_key, 0) + 1
            self._failed_by_ip[ip_key] = cnt
            self._failed_pin_count += 1
            triggered_global = self._failed_pin_count >= 5
            triggered_ip = cnt >= 5
            if triggered_ip:
                self._failed_by_ip[ip_key] = 0
                self._locked_until_by_ip[ip_key] = now + 60.0
            if triggered_global:
                self._failed_pin_count = 0
                self._pin_locked_until = now + 60.0
                self._rotate_pin()
            if triggered_global or triggered_ip:
                msg = "配对码连续错误 5 次，已刷新配对码并锁定 60 秒"
                self._last_pin_error = msg
                return False, msg
            msg = "配对码错误，请核对电脑端显示的 6 位数字"
            self._last_pin_error = msg
            return False, msg
        self._failed_by_ip[ip_key] = 0
        self._locked_until_by_ip.pop(ip_key, None)
        self._failed_pin_count = 0
        self._pin_locked_until = 0.0
        self._last_pin_error = ""
        return True, ""

    def pair_with_id_result(
        self, pin: str, device_name: str, client_ip: str = "global", client_id: str = ""
    ) -> Tuple[Optional[str], str, str]:
        replaced_ids: List[str] = []
        with self._lock:
            ok, err_msg = self._check_pin_locked(pin, client_ip=client_ip)
            if not ok:
                return None, "", err_msg
            token = secrets.token_hex(24)
            peer_id = f"tab_{secrets.token_hex(4)}"
            now = int(time.time())
            clean_name = re.sub(r"[<>\"'&\x00-\x1f\x7f]", "", (device_name or "Android 平板"))[:48].strip() or "Android 平板"
            clean_cid = re.sub(r"[^A-Za-z0-9_.:-]", "", str(client_id or "").strip())[:64]
            # Deduplicate only the same persistent clientId (avoid kicking another same-model device).
            # Legacy clients without clientId only deduplicate legacy peers lacking clientId with the same name.
            norm_key = clean_name.lower()
            kept: List[Dict[str, Any]] = []
            for p in self._peers:
                existing_cid = str(p.get("clientId", "")).strip()
                if clean_cid:
                    is_dup = (existing_cid == clean_cid)
                else:
                    is_dup = (not existing_cid) and (str(p.get("name", "")).strip().lower() == norm_key)
                if is_dup:
                    old_id = str(p.get("id", "")).strip()
                    if old_id:
                        replaced_ids.append(old_id)
                else:
                    kept.append(p)
            peer_rec: Dict[str, Any] = {
                "id": peer_id,
                "name": clean_name,
                "tokenHash": _sha256(token),
                "pairedAt": now,
                "lastSeen": now,
            }
            if clean_cid:
                peer_rec["clientId"] = clean_cid
            kept.append(peer_rec)
            if len(kept) > 12:
                for evicted in kept[:-12]:
                    ev_id = str(evicted.get("id", "")).strip()
                    if ev_id:
                        replaced_ids.append(ev_id)
            self._peers = kept[-12:]
            self._save()
            self._rotate_pin()
        for old_id in replaced_ids:
            try:
                DEVICE_MANAGER.revoke_device(old_id)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            try:
                revoke_screen_tickets_for_peer(old_id)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        return token, peer_id, ""

    def pair_with_id(self, pin: str, device_name: str, client_ip: str = "global", client_id: str = "") -> Tuple[Optional[str], str]:
        token, peer_id, _ = self.pair_with_id_result(pin, device_name, client_ip=client_ip, client_id=client_id)
        return token, peer_id

    def pair(self, pin: str, device_name: str, client_ip: str = "global", client_id: str = "") -> Optional[str]:
        token, _ = self.pair_with_id(pin, device_name, client_ip=client_ip, client_id=client_id)
        return token

    def rotate_pin(self) -> str:
        with self._lock:
            self._failed_pin_count = 0
            self._pin_locked_until = 0.0
            self._failed_by_ip.clear()
            self._locked_until_by_ip.clear()
            self._rotate_pin()
            return self.pin

    def verify_and_consume_pin_ex(self, pin: str, client_ip: str = "global") -> Tuple[bool, str]:
        with self._lock:
            ok, err_msg = self._check_pin_locked(pin, client_ip=client_ip)
            if not ok:
                return False, err_msg
            self._rotate_pin()
            return True, ""

    def verify_and_consume_pin(self, pin: str, client_ip: str = "global") -> bool:
        ok, _ = self.verify_and_consume_pin_ex(pin, client_ip=client_ip)
        return ok

    def last_pin_error(self) -> str:
        with self._lock:
            return self._last_pin_error or "配对码错误，请核对电脑端显示的 6 位数字"

    def update_telemetry(
        self,
        peer_id: str,
        ip: str = "",
        latency_ms: Optional[float] = None,
        battery: Optional[int] = None,
        charging: Optional[bool] = None,
    ) -> None:
        pid = str(peer_id or "").strip()
        if not pid:
            return
        clean_ip = str(ip or "").strip()
        if clean_ip.startswith("::ffff:"):
            clean_ip = clean_ip[7:]
        with self._lock:
            rec = self._telemetry.setdefault(pid, {})
            if clean_ip:
                prev_ip = str(rec.get("ip") or "")
                if clean_ip not in ("127.0.0.1", "::1") or not prev_ip:
                    rec["ip"] = clean_ip
            if latency_ms is not None and math.isfinite(latency_ms) and 0.0 <= latency_ms <= 60000.0:
                rec["latencyMs"] = round(float(latency_ms), 1)
            if battery is not None and 0 <= int(battery) <= 100:
                rec["battery"] = int(battery)
            if charging is not None:
                rec["charging"] = bool(charging)

    def list_public(self) -> List[Dict[str, Any]]:
        now = int(time.time())
        with self._lock:
            out: List[Dict[str, Any]] = []
            for p in self._peers:
                pid = str(p.get("id") or "")
                name = str(p.get("name") or "Android 设备")
                alias = str(p.get("alias") or "").strip()
                online = (now - int(p.get("lastSeen", 0))) <= 90
                telem = self._telemetry.get(pid) or {}
                ip_val = str(telem.get("ip") or p.get("ip") or "")
                out.append(
                    {
                        "id": pid,
                        "name": name,
                        "alias": alias,
                        "displayName": alias or name,
                        "pairedAt": p.get("pairedAt", 0),
                        "lastSeen": p.get("lastSeen", 0),
                        "online": online,
                        "ip": ip_val,
                        "latencyMs": telem.get("latencyMs") if online else None,
                        "battery": telem.get("battery") if online else None,
                        "charging": bool(telem.get("charging", False)) if online else False,
                    }
                )
            return out

    def rename(self, peer_id: str, alias: str) -> Dict[str, Any]:
        pid = str(peer_id or "").strip()
        clean_alias = re.sub(r"[<>\"'&\x00-\x1f\x7f]", "", str(alias or ""))[:48].strip()
        with self._lock:
            for p in self._peers:
                if str(p.get("id") or "") == pid:
                    p["alias"] = clean_alias
                    self._save()
                    name = str(p.get("name") or "Android 设备")
                    return {
                        "ok": True,
                        "deviceId": pid,
                        "name": name,
                        "alias": clean_alias,
                        "displayName": clean_alias or name,
                    }
        return {"ok": False, "error": "peer not found"}

    def revoke(self, peer_id: str) -> bool:
        with self._lock:
            before = len(self._peers)
            self._peers = [p for p in self._peers if p.get("id") != peer_id]
            if len(self._peers) != before:
                self._save()
                return True
            return False


TABLET_PEERS = TabletPeerStore(PEERS_FILE)
_PEER_TOUCH_LOCK = threading.Lock()
_PEER_TOUCH_TS: Dict[str, float] = {}


def _sync_devices_from_peers() -> None:
    try:
        for item in TABLET_PEERS.list_public():
            pid = str(item.get("id") or "").strip()
            if not pid:
                continue
            DEVICE_MANAGER.register_or_touch(
                device_id=pid,
                name=str(item.get("name") or pid),
                device_type="tablet",
                remote_ip="",
            )
            if item.get("alias"):
                DEVICE_MANAGER.rename_device(pid, str(item.get("alias")))
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


_sync_devices_from_peers()
TABLET_PORT = int(os.environ.get("PIVOTLINK_TABLET_PORT", "19801"))
TABLET_HTTPS_PORT = int(os.environ.get("PIVOTLINK_TABLET_HTTPS_PORT", "19802"))
TLS_ENABLED: bool = False
TLS_FINGERPRINT: str = ""
ON_HARMONY_PAIRED = None
HARMONY_TOKEN_VERIFIER = None


class _ThreadedLANServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    _MAX_ACTIVE_CONNS = 64
    _MAX_CONNS_PER_IP = 16

    def __init__(self, server_address, RequestHandlerClass):
        self._conn_sem = threading.BoundedSemaphore(self._MAX_ACTIVE_CONNS)
        self._ip_lock = threading.Lock()
        self._ip_counts: Dict[str, int] = {}
        super().__init__(server_address, RequestHandlerClass)

    def _close_rejected(self, request) -> None:
        try:
            self.shutdown_request(request)
        except Exception:
            try:
                request.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _release_conn_slot(self, ip: str) -> None:
        if ip:
            with self._ip_lock:
                nxt = self._ip_counts.get(ip, 1) - 1
                if nxt <= 0:
                    self._ip_counts.pop(ip, None)
                else:
                    self._ip_counts[ip] = nxt
        self._conn_sem.release()

    def process_request(self, request, client_address):
        ip = client_address[0] if isinstance(client_address, tuple) and client_address else ""
        if not self._conn_sem.acquire(blocking=False):
            self._close_rejected(request)
            return
        with self._ip_lock:
            cur = self._ip_counts.get(ip, 0)
            if ip and cur >= self._MAX_CONNS_PER_IP:
                self._conn_sem.release()
                self._close_rejected(request)
                return
            if ip:
                self._ip_counts[ip] = cur + 1
        try:
            super().process_request(request, client_address)
        except Exception:
            self._release_conn_slot(ip)
            raise

    def process_request_thread(self, request, client_address):
        ip = client_address[0] if isinstance(client_address, tuple) and client_address else ""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release_conn_slot(ip)


class TabletHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connection.settimeout(30.0)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_cors(self) -> None:
        origin = str(self.headers.get("Origin") or "").strip() if getattr(self, "headers", None) else ""
        if origin and _is_allowed_cors_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, X-Tablet-Token, X-MyComputer-Token, X-Screen-Ticket, "
                "X-Tablet-Latency-Ms, X-Tablet-Battery, X-Tablet-Charging",
            )
            self.send_header("Access-Control-Expose-Headers", "X-Screen-Meta")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status: int, data: Dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self, max_bytes: int = 2 * 1024 * 1024) -> Optional[Dict[str, Any]]:
        """Return {} for empty body, dict for valid JSON object, or None for invalid/chunked/duplicate/truncated/non-dict/oversized."""
        length, err = parse_strict_content_length(self.headers, max_bytes=max_bytes, allow_empty=True)
        if err is not None or length is None:
            self.close_connection = True
            return None
        if length == 0:
            return {}
        buf = self.rfile.read(length)
        if len(buf) != length:
            self.close_connection = True
            return None
        try:
            raw = buf.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not raw.strip():
            return {}
        try:
            obj = json.loads(raw)
        except Exception:
            return None
        return obj if isinstance(obj, dict) else None

    def _drain_small_body(self) -> None:
        length, err = parse_strict_content_length(self.headers, max_bytes=65536, allow_empty=True)
        if err is not None or length is None:
            self.close_connection = True
            return
        if length <= 0:
            return
        try:
            self.rfile.read(length)
        except Exception:
            self.close_connection = True

    def _authed_peer_id(
        self,
        screen_ticket_scope: Optional[str] = None,
        allow_screen_ticket: bool = False,
    ) -> str:
        tok = (
            self.headers.get("X-MyComputer-Token")
            or self.headers.get("X-Tablet-Token")
            or ""
        ).strip()
        pid = TABLET_PEERS.resolve_peer_id(tok)
        if not pid and tok and callable(HARMONY_TOKEN_VERIFIER):
            try:
                if HARMONY_TOKEN_VERIFIER(tok):
                    cip = str(self.client_address[0] if self.client_address else "").strip()
                    pid = f"harmony:{cip}" if cip else "harmony_paired"
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        req_scope = screen_ticket_scope or ("cmd" if allow_screen_ticket else None)
        if not pid and req_scope:
            stik = (self.headers.get("X-Screen-Ticket") or "").strip()
            if stik and verify_screen_ticket(stik, required_scope=req_scope):
                pid = resolve_screen_ticket_peer(stik, required_scope=req_scope) or "screen_ticket"
        if pid:
            if pid != "screen_ticket" and DEVICE_MANAGER.is_revoked(pid):
                return ""
            cip = str(self.client_address[0] if self.client_address else "").strip()
            if cip and not pid.startswith("harmony:") and pid not in ("harmony_paired", "screen_ticket"):
                TABLET_PEERS.update_telemetry(pid, ip=cip)
            now_m = time.monotonic()
            should_touch = False
            with _PEER_TOUCH_LOCK:
                last_m = _PEER_TOUCH_TS.get(pid, 0.0)
                if (now_m - last_m) >= 5.0:
                    _PEER_TOUCH_TS[pid] = now_m
                    should_touch = True
            if should_touch:
                try:
                    DEVICE_MANAGER.register_or_touch(device_id=pid, remote_ip=cip)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        return pid

    def _is_extended_display_forbidden(self, peer_id: str) -> bool:
        """Forbid virtual/extended display for harmony_phone and harmony_pc (2in1) clients (fail-closed)."""
        if not peer_id:
            return False
        if peer_id == "harmony_paired":
            return True
        try:
            for d in DEVICE_MANAGER.list_devices():
                if d.get("deviceId") == peer_id or d.get("id") == peer_id:
                    return str(d.get("deviceType") or "").lower() in ("harmony_phone", "harmony_pc")
            if peer_id.startswith("harmony:"):
                return True
        except Exception:
            if peer_id.startswith("harmony:"):
                return True
        return False

    def _authed(
        self,
        screen_ticket_scope: Optional[str] = None,
        allow_screen_ticket: bool = False,
    ) -> bool:
        return bool(
            self._authed_peer_id(
                screen_ticket_scope=screen_ticket_scope,
                allow_screen_ticket=allow_screen_ticket,
            )
        )

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/tablet", "/index.html"):
            if not os.path.exists(TABLET_UI_FILE):
                self._send_json(404, {"ok": False, "error": "tablet ui missing"})
                return
            csp_nonce = secrets.token_urlsafe(16)
            try:
                html_out = _render_html_with_script_nonce(TABLET_UI_FILE, csp_nonce)
            except FileNotFoundError:
                self._send_json(404, {"ok": False, "error": "tablet ui missing"})
                return
            except ValueError as exc:
                cip = str(self.client_address[0] if self.client_address else "")
                _audit_action("tablet_ui_template_invalid", "", cip, str(exc))
                try:
                    print(f"[tablet] error: {exc}", flush=True)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                self._send_json(500, {"ok": False, "error": "tablet ui template invalid"})
                return
            is_gz = False
            if GzipFileCache.accepts_gzip(self.headers.get("Accept-Encoding", "")):
                data = gzip.compress(html_out, compresslevel=1)
                is_gz = True
            else:
                data = html_out
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                f"script-src 'self' 'nonce-{csp_nonce}'; connect-src 'self' ws: wss:; frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("Vary", "Accept-Encoding")
            if is_gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/tablet.css":
            if not os.path.exists(TABLET_CSS_FILE):
                self._send_json(404, {"ok": False, "error": "tablet css missing"})
                return
            data, is_gz = _HTML_GZIP_CACHE.get(
                TABLET_CSS_FILE, self.headers.get("Accept-Encoding", "")
            )
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Vary", "Accept-Encoding")
            if is_gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/phone-mirror":
            qs = urllib.parse.parse_qs(parsed.query)
            ticket = (qs.get("ticket") or [""])[0].strip()
            raw_mode = (qs.get("mode") or ["fast"])[0].strip().lower()
            mode = raw_mode if raw_mode in ("turbo", "fast", "sharp") else "fast"
            native_dock = (qs.get("nativeDock") or ["0"])[0].strip() == "1"
            if not (ticket and verify_screen_ticket(ticket, required_scope="stream")):
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            raw_cmd_ticket = (qs.get("cmdTicket") or [""])[0].strip()
            cmd_ticket = raw_cmd_ticket if (raw_cmd_ticket and verify_screen_ticket(raw_cmd_ticket, required_scope="cmd")) else ""
            html_page = (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no'>"
                "<title>电脑镜像</title><style>"
                "*{box-sizing:border-box;-webkit-touch-callout:none;-webkit-user-select:none;user-select:none;}"
                "html,body{margin:0;padding:0;width:100%;height:100%;overflow:hidden;background:#000;touch-action:none;font-family:-apple-system,sans-serif;}"
                "#wrap{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;background:#000;overflow:hidden;}"
                "#scrCvs,#scr{width:100%;height:100%;object-fit:contain;display:block;pointer-events:none;transform-origin:center center;will-change:transform;}"
                "#scrCvs.cover,#scr.cover{object-fit:cover;}"
                "#scr{display:none;}"
                "#stat{position:fixed;left:12px;top:12px;padding:3px 9px;border-radius:999px;background:rgba(15,23,42,.62);"
                "color:#94a3b8;font-size:11px;font-variant-numeric:tabular-nums;pointer-events:none;z-index:20;backdrop-filter:blur(6px);}"
                "#hint{position:fixed;left:50%;top:14px;transform:translateX(-50%);padding:5px 12px;border-radius:999px;"
                "background:rgba(15,23,42,.82);color:#e2e8f0;font-size:12px;opacity:0;transition:opacity .22s;pointer-events:none;z-index:22;}"
                ".ripple{position:fixed;width:28px;height:28px;margin:-14px 0 0 -14px;border-radius:50%;border:2px solid rgba(56,189,248,.9);"
                "background:rgba(56,189,248,.22);pointer-events:none;z-index:21;animation:rip .36s ease-out forwards;}"
                "@keyframes rip{0%{transform:scale(.45);opacity:1;}100%{transform:scale(1.65);opacity:0;}}"
                "#dock{position:fixed;right:0;top:50%;transform:translateY(-50%);display:flex;flex-direction:column;align-items:stretch;gap:6px;"
                "padding:8px 6px 8px 8px;border-radius:16px 0 0 16px;background:rgba(15,23,42,.82);backdrop-filter:blur(8px);z-index:25;max-height:92vh;overflow-y:auto;}"
                "#dock.collapsed .ext{display:none;}"
                "#dock.native-hidden{display:none !important;}"
                ".btn{border:0;outline:0;height:28px;padding:0 10px;border-radius:12px;background:rgba(255,255,255,.12);color:#f1f5f9;"
                "font-size:12px;white-space:nowrap;flex-shrink:0;}"
                ".btn:active{background:rgba(56,189,248,.45);}"
                ".btn.on{background:#38bdf8;color:#0f172a;font-weight:600;}"
                "#kbBar{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);display:none;align-items:center;gap:6px;"
                "padding:6px 8px;border-radius:14px;background:rgba(15,23,42,.92);border:1px solid rgba(255,255,255,.16);z-index:30;width:min(520px,92vw);}"
                "#kbIn{flex:1;height:32px;border:0;outline:0;border-radius:8px;padding:0 10px;background:rgba(255,255,255,.12);color:#fff;font-size:13px;}"
                "</style></head><body><div id='wrap'><canvas id='scrCvs'></canvas><img id='scr' alt='PC Mirror'></div>"
                "<div id='stat'>连接中...</div><div id='hint'></div>"
                "<div id='kbBar'><input id='kbIn' type='text' placeholder='输入文字发送到电脑...' autocomplete='off'>"
                "<button class='btn on' id='kbSend'>发送</button><button class='btn' id='kbEnter'>回车</button>"
                "<button class='btn' id='kbBksp'>退格</button><button class='btn' id='kbClose'>收起</button></div>"
                f"<div id='dock' class='{'collapsed native-hidden' if native_dock else 'collapsed'}'>"
                "<button class='btn' id='btnToggle'>⋯ 更多</button>"
                "<button class='btn on ext' id='btnCtrlMode'>点触</button>"
                "<button class='btn ext' id='btnFit'>自适应</button>"
                "<button class='btn ext' id='btnRClick'>右键</button>"
                "<button class='btn ext' id='btnDblClick'>双击</button>"
                "<button class='btn ext' id='btnKb'>键盘</button>"
                "<button class='btn ext' id='btnWin'>Win</button>"
                "<button class='btn ext' id='btnAltTab'>切窗</button>"
                "<button class='btn ext' id='btnEsc'>Esc</button>"
                "<button class='btn ext' id='btnCopy'>复制</button>"
                "<button class='btn ext' id='btnPaste'>粘贴</button>"
                "<button class='btn ext' id='btnZoomReset' style='display:none'>1×</button>"
                "</div><script>"
                f"const TICKET={json.dumps(ticket)};"
                f"const CMD_TICKET={json.dumps(cmd_ticket)};"
                f"let curMode={json.dumps(mode)};"
                "let ctrlMode='direct',fitMode='contain',zoom=1,panX=0,panY=0,srcW=1920,srcH=1080;"
                "const cvs=document.getElementById('scrCvs'),ctx=cvs.getContext('2d',{alpha:false,desynchronized:true});"
                "const img=document.getElementById('scr'),wrap=document.getElementById('wrap'),hint=document.getElementById('hint'),stat=document.getElementById('stat');"
                "const dock=document.getElementById('dock'),kbBar=document.getElementById('kbBar'),kbIn=document.getElementById('kbIn');"
                "const btnCtrlMode=document.getElementById('btnCtrlMode'),btnFit=document.getElementById('btnFit'),btnZoomReset=document.getElementById('btnZoomReset'),btnToggle=document.getElementById('btnToggle');"
                "let hintTimer=null,streamAbort=null,streamGen=0,useCanvas=true,streamActive=false,manuallyStopped=false,lastFrameTs=0,fpsCount=0,fpsLastTs=Date.now(),decoding=false,pendingBlob=null;"
                "function showHint(t){hint.textContent=t;hint.style.opacity='1';clearTimeout(hintTimer);hintTimer=setTimeout(()=>{hint.style.opacity='0';},1400);}"
                "function spawnRipple(x,y){const el=document.createElement('div');el.className='ripple';el.style.left=x+'px';el.style.top=y+'px';document.body.appendChild(el);setTimeout(()=>el.remove(),380);}"
                "function activeEl(){return useCanvas?cvs:img;}"
                "function applyTransform(){if(zoom<=1.01){zoom=1;panX=0;panY=0;btnZoomReset.style.display='none';}else{const r=wrap.getBoundingClientRect();const maxX=r.width*(zoom-1)/2,maxY=r.height*(zoom-1)/2;panX=Math.max(-maxX,Math.min(maxX,panX));panY=Math.max(-maxY,Math.min(maxY,panY));btnZoomReset.style.display='inline-block';btnZoomReset.textContent=zoom.toFixed(1)+'×';}"
                "const tf='translate('+panX+'px,'+panY+'px) scale('+zoom+')';cvs.style.transform=tf;img.style.transform=tf;}"
                "function buildStreamUrl(m){const w=m==='sharp'?1920:(m==='turbo'?1024:1280),q=m==='sharp'?78:(m==='turbo'?46:58),f=m==='sharp'?25:(m==='turbo'?45:35);"
                "return '/api/screen/stream?ticket='+encodeURIComponent(TICKET)+'&monitor=0&width='+w+'&quality='+q+'&fps='+f+'&cursor=1&_t='+Date.now();}"
                "function recordFrame(){lastFrameTs=Date.now();fpsCount++;const now=Date.now();if(now-fpsLastTs>=1000){const fps=Math.round(fpsCount*1000/(now-fpsLastTs));stat.textContent=(useCanvas?'零缓冲 ':'MJPEG ')+fps+' fps';fpsCount=0;fpsLastTs=now;}}"
                "function paintBlob(blob){if(decoding){pendingBlob=blob;return;}decoding=true;"
                "createImageBitmap(blob).then(bmp=>{if(cvs.width!==bmp.width||cvs.height!==bmp.height){cvs.width=bmp.width;cvs.height=bmp.height;srcW=bmp.width;srcH=bmp.height;}"
                "ctx.drawImage(bmp,0,0);bmp.close();recordFrame();decoding=false;if(pendingBlob){const nxt=pendingBlob;pendingBlob=null;paintBlob(nxt);}})"
                ".catch(()=>{decoding=false;});}"
                "function stopStream(){streamGen++;streamActive=false;lastFrameTs=0;if(streamAbort){try{streamAbort.abort();}catch(_){}streamAbort=null;}img.src='';pendingBlob=null;}"
                "function fallbackMjpeg(gen){if(gen!==streamGen)return;useCanvas=false;cvs.style.display='none';img.style.display='block';img.src=buildStreamUrl(curMode);stat.textContent='MJPEG 流';}"
                "async function startStream(){stopStream();if(document.hidden||manuallyStopped)return;const gen=++streamGen;streamActive=true;lastFrameTs=Date.now();"
                "if(!window.ReadableStream||typeof createImageBitmap!=='function'){fallbackMjpeg(gen);return;}"
                "useCanvas=true;cvs.style.display='block';img.style.display='none';stat.textContent='连接中...';"
                "const ac=new AbortController();streamAbort=ac;"
                "try{const res=await fetch(buildStreamUrl(curMode),{signal:ac.signal,cache:'no-store'});if(res.status===401||res.status===403){stat.textContent='会话重连中...';return;}if(!res.ok||!res.body){fallbackMjpeg(gen);return;}"
                "const reader=res.body.getReader();let buf=new Uint8Array(0);const dec=new TextDecoder('ascii');"
                "const findSeq=(arr,seq,from)=>{for(let i=from;i<=arr.length-seq.length;i++){let ok=true;for(let j=0;j<seq.length;j++){if(arr[i+j]!==seq[j]){ok=false;break;}}if(ok)return i;}return -1;};"
                "const CRLF2=new Uint8Array([13,10,13,10]),SOI=new Uint8Array([0xff,0xd8]),EOI=new Uint8Array([0xff,0xd9]);"
                "while(gen===streamGen){const {value,done}=await reader.read();if(done||gen!==streamGen)break;if(!value||!value.length)continue;"
                "const next=new Uint8Array(buf.length+value.length);next.set(buf,0);next.set(value,buf.length);buf=next;"
                "if(buf.length>4*1024*1024){buf=new Uint8Array(0);continue;}"
                "let latestJpg=null;while(true){const hEnd=findSeq(buf,CRLF2,0);if(hEnd>=0&&hEnd<512){const hdr=dec.decode(buf.subarray(0,hEnd));const mLen=/Content-Length:\\s*(\\d+)/i.exec(hdr);"
                "if(mLen){const fLen=parseInt(mLen[1],10);const bodyStart=hEnd+4;if(buf.length<bodyStart+fLen){break;}latestJpg=buf.slice(bodyStart,bodyStart+fLen);buf=buf.subarray(bodyStart+fLen);continue;}}"
                "const s=findSeq(buf,SOI,0);if(s<0){if(buf.length>512)buf=buf.subarray(buf.length-512);break;}"
                "const e=findSeq(buf,EOI,s+2);if(e<0){if(s>0)buf=buf.subarray(s);break;}"
                "latestJpg=buf.slice(s,e+2);buf=buf.subarray(e+2);}if(latestJpg){paintBlob(new Blob([latestJpg],{type:'image/jpeg'}));}}"
                "}catch(err){if(gen===streamGen&&!document.hidden&&!manuallyStopped){setTimeout(()=>{if(gen===streamGen&&!manuallyStopped)startStream();},600);}}}"
                "window.setMirrorMode=function(m){manuallyStopped=false;curMode=(m==='sharp'?'sharp':(m==='turbo'?'turbo':'fast'));startStream();showHint(curMode==='sharp'?'清晰模式':(curMode==='turbo'?'极速模式':'流畅模式'));};"
                "img.onload=function(){srcW=img.naturalWidth||1920;srcH=img.naturalHeight||1080;recordFrame();};"
                "img.onerror=function(){setTimeout(()=>{if(!document.hidden&&!manuallyStopped&&!useCanvas&&img.getAttribute('src'))img.src=buildStreamUrl(curMode);},800);};"
                "setInterval(()=>{if(streamActive&&!manuallyStopped&&!document.hidden&&useCanvas&&lastFrameTs>0&&Date.now()-lastFrameTs>5000){startStream();}},1500);"
                "document.addEventListener('visibilitychange',()=>{if(document.hidden){stopStream();}else if(!manuallyStopped){startStream();}});"
                "window.stopScreen=function(){manuallyStopped=true;stopStream();};"
                "window.addEventListener('pagehide',()=>{stopStream();});"
                "startStream();"
                "const cmdQueue=[];let cmdInflight=false;"
                "function drainCmdQueue(){if(cmdInflight||!cmdQueue.length)return;cmdInflight=true;const payload=cmdQueue.shift();"
                "fetch('/api/cmd',{method:'POST',headers:{'Content-Type':'application/json','X-Screen-Ticket':CMD_TICKET},body:JSON.stringify(payload)})"
                ".catch(()=>{}).finally(()=>{cmdInflight=false;if(cmdQueue.length)drainCmdQueue();});}"
                "function sendCmd(payload){if(!payload||!CMD_TICKET)return;if(payload.type==='move'&&cmdQueue.length&&cmdQueue[cmdQueue.length-1].type==='move'){"
                "cmdQueue[cmdQueue.length-1].dx+=payload.dx;cmdQueue[cmdQueue.length-1].dy+=payload.dy;return;}"
                "cmdQueue.push(payload);drainCmdQueue();}"
                "function mapPoint(cx,cy){const r=wrap.getBoundingClientRect();const nw=srcW||1920,nh=srcH||1080;"
                "const baseScale=(fitMode==='cover'?Math.max(r.width/nw,r.height/nh):Math.min(r.width/nw,r.height/nh));"
                "const dw=nw*baseScale*zoom,dh=nh*baseScale*zoom;"
                "const ox=r.left+(r.width-dw)/2+panX,oy=r.top+(r.height-dh)/2+panY;"
                "const nx=Math.max(0,Math.min(1,(cx-ox)/Math.max(1,dw)));const ny=Math.max(0,Math.min(1,(cy-oy)/Math.max(1,dh)));return {nx,ny};}"
                "let dockLpTimer=null;const toggleDock=()=>{const c=dock.classList.toggle('collapsed');btnToggle.textContent=c?'⋯ 更多':'▸ 收起';};"
                "btnToggle.addEventListener('pointerdown',()=>{clearTimeout(dockLpTimer);dockLpTimer=setTimeout(()=>{dockLpTimer=null;toggleDock();},320);});"
                "const cancelDockLp=()=>{if(dockLpTimer){clearTimeout(dockLpTimer);dockLpTimer=null;}};"
                "btnToggle.addEventListener('pointerup',cancelDockLp);btnToggle.addEventListener('pointercancel',cancelDockLp);btnToggle.addEventListener('pointerleave',cancelDockLp);"
                "window.mirrorAction=function(a){if(a==='ctrlMode')btnCtrlMode.onclick();else if(a==='fit')btnFit.onclick();"
                "else if(a==='rclick')document.getElementById('btnRClick').onclick();else if(a==='dblclick')document.getElementById('btnDblClick').onclick();"
                "else if(a==='kb')document.getElementById('btnKb').onclick();else if(a==='win')document.getElementById('btnWin').onclick();"
                "else if(a==='alttab')document.getElementById('btnAltTab').onclick();else if(a==='esc')document.getElementById('btnEsc').onclick();"
                "else if(a==='copy')document.getElementById('btnCopy').onclick();else if(a==='paste')document.getElementById('btnPaste').onclick();"
                "else if(a==='zoomReset')btnZoomReset.onclick();};"
                "btnCtrlMode.onclick=()=>{ctrlMode=(ctrlMode==='direct'?'trackpad':'direct');btnCtrlMode.textContent=ctrlMode==='direct'?'点触':'光标';"
                "btnCtrlMode.classList.toggle('on',ctrlMode==='direct');showHint(ctrlMode==='direct'?'点触模式：点哪点哪':'光标模式：滑动精准移鼠');};"
                "btnFit.onclick=()=>{fitMode=(fitMode==='contain'?'cover':'contain');const isCov=fitMode==='cover';cvs.classList.toggle('cover',isCov);img.classList.toggle('cover',isCov);"
                "btnFit.textContent=isCov?'铺满':'自适应';btnFit.classList.toggle('on',isCov);showHint(isCov?'画面铺满屏幕':'画面完整自适应');};"
                "document.getElementById('btnRClick').onclick=()=>{sendCmd({type:'click',button:'right'});showHint('右键');};"
                "document.getElementById('btnDblClick').onclick=()=>{sendCmd({cmds:[{type:'click',button:'left'},{type:'click',button:'left'}]});showHint('双击');};"
                "document.getElementById('btnWin').onclick=()=>{sendCmd({type:'key',vk:91,mods:[]});showHint('Win 键');};"
                "document.getElementById('btnAltTab').onclick=()=>{sendCmd({type:'key',vk:9,mods:['alt']});showHint('Alt+Tab');};"
                "document.getElementById('btnEsc').onclick=()=>{sendCmd({type:'key',vk:27,mods:[]});showHint('Esc');};"
                "document.getElementById('btnCopy').onclick=()=>{sendCmd({type:'key',vk:67,mods:['ctrl']});showHint('Ctrl+C');};"
                "document.getElementById('btnPaste').onclick=()=>{sendCmd({type:'key',vk:86,mods:['ctrl']});showHint('Ctrl+V');};"
                "btnZoomReset.onclick=()=>{zoom=1;panX=0;panY=0;applyTransform();showHint('画面已复位');};"
                "document.getElementById('btnKb').onclick=()=>{const show=kbBar.style.display!=='flex';kbBar.style.display=show?'flex':'none';if(show)kbIn.focus();};"
                "document.getElementById('kbClose').onclick=()=>{kbBar.style.display='none';kbIn.blur();};"
                "document.getElementById('kbSend').onclick=()=>{const v=kbIn.value;if(v){sendCmd({type:'text',text:v});kbIn.value='';showHint('已发送文字');}};"
                "document.getElementById('kbEnter').onclick=()=>{sendCmd({type:'key',vk:13,mods:[]});};"
                "document.getElementById('kbBksp').onclick=()=>{sendCmd({type:'key',vk:8,mods:[]});};"
                "kbIn.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();document.getElementById('kbSend').click();}});"
                "let downPt=null,lastPt=null,dragging=false,moved=false,longTimer=null,lastMoveTs=0,rightFired=false;"
                "let pinchDist=null,pinchMid=null,twoStartTs=0,twoMoved=false,lastTapTs=0,scrollAcc=0;"
                "wrap.addEventListener('touchstart',e=>{e.preventDefault();if(e.touches.length===2){clearTimeout(longTimer);"
                "if(dragging){dragging=false;sendCmd({type:'mouse_btn',button:'left',state:'up'});}downPt=null;"
                "const t0=e.touches[0],t1=e.touches[1];pinchDist=Math.hypot(t1.clientX-t0.clientX,t1.clientY-t0.clientY);"
                "pinchMid={x:(t0.clientX+t1.clientX)/2,y:(t0.clientY+t1.clientY)/2};twoStartTs=Date.now();twoMoved=false;scrollAcc=0;return;}"
                "if(e.touches.length!==1)return;const t=e.touches[0];downPt={x:t.clientX,y:t.clientY,ts:Date.now()};lastPt={x:t.clientX,y:t.clientY};"
                "dragging=false;moved=false;rightFired=false;"
                "if(ctrlMode==='direct'){const p=mapPoint(t.clientX,t.clientY);sendCmd({type:'mouse_abs',nx:p.nx,ny:p.ny});"
                "clearTimeout(longTimer);longTimer=setTimeout(()=>{if(downPt&&!dragging&&!moved){rightFired=true;spawnRipple(t.clientX,t.clientY);sendCmd({type:'click',button:'right'});showHint('右键点击');}},430);}},{passive:false});"
                "wrap.addEventListener('touchmove',e=>{e.preventDefault();if(e.touches.length===2&&pinchDist!==null&&pinchMid!==null){"
                "const t0=e.touches[0],t1=e.touches[1];const d=Math.hypot(t1.clientX-t0.clientX,t1.clientY-t0.clientY);"
                "const mx=(t0.clientX+t1.clientX)/2,my=(t0.clientY+t1.clientY)/2;const dd=d-pinchDist;const dy=my-pinchMid.y;const dx=mx-pinchMid.x;"
                "if(Math.abs(dd)>14){twoMoved=true;zoom=Math.max(1,Math.min(3.5,zoom*(d/Math.max(1,pinchDist))));pinchDist=d;applyTransform();}"
                "else if(zoom>1.05&&(Math.abs(dx)>2||Math.abs(dy)>2)){twoMoved=true;panX+=dx;panY+=dy;applyTransform();}"
                "else if(zoom<=1.05){scrollAcc+=dy;if(Math.abs(scrollAcc)>=10){twoMoved=true;sendCmd({type:'scroll',delta:Math.round(scrollAcc*2.5)});scrollAcc=0;}}"
                "pinchMid={x:mx,y:my};return;}"
                "if(e.touches.length!==1||!downPt||rightFired)return;const t=e.touches[0];const dist=Math.hypot(t.clientX-downPt.x,t.clientY-downPt.y);"
                "if(dist>8)moved=true;"
                "if(ctrlMode==='trackpad'){const now=Date.now();if(now-lastMoveTs>=14){const dx=Math.round((t.clientX-lastPt.x)*1.95),dy=Math.round((t.clientY-lastPt.y)*1.95);"
                "if(dx!==0||dy!==0){sendCmd({type:'move',dx,dy});lastPt={x:t.clientX,y:t.clientY};lastMoveTs=now;}}return;}"
                "if(!dragging&&dist>10){clearTimeout(longTimer);dragging=true;sendCmd({type:'mouse_btn',button:'left',state:'down'});}"
                "if(dragging){const now=Date.now();if(now-lastMoveTs>=20){lastMoveTs=now;const p=mapPoint(t.clientX,t.clientY);sendCmd({type:'mouse_abs',nx:p.nx,ny:p.ny});}}},{passive:false});"
                "wrap.addEventListener('touchend',e=>{e.preventDefault();clearTimeout(longTimer);if(e.touches.length===0){"
                "if(pinchDist!==null){if(!twoMoved&&(Date.now()-twoStartTs)<260){sendCmd({type:'click',button:'right'});showHint('双指右键');}pinchDist=null;pinchMid=null;return;}"
                "if(dragging){dragging=false;sendCmd({type:'mouse_btn',button:'left',state:'up'});}"
                "else if(downPt&&!rightFired){const now=Date.now();"
                "if(ctrlMode==='trackpad'){if(!moved){sendCmd({type:'click',button:'left'});}}"
                "else{spawnRipple(downPt.x,downPt.y);const p=mapPoint(downPt.x,downPt.y);sendCmd({cmds:[{type:'mouse_abs',nx:p.nx,ny:p.ny},{type:'click',button:'left'}]});}"
                "lastTapTs=now;}downPt=null;lastPt=null;}},{passive:false});"
                "wrap.addEventListener('touchcancel',()=>{clearTimeout(longTimer);if(dragging){dragging=false;sendCmd({type:'mouse_btn',button:'left',state:'up'});}downPt=null;lastPt=null;pinchDist=null;pinchMid=null;});"
                "</script></body></html>"
            )
            csp_nonce = secrets.token_urlsafe(16)
            html_page = (
                html_page.replace("<script>", f'<script nonce="{csp_nonce}">', 1)
                .replace("<style>", f'<style nonce="{csp_nonce}">', 1)
                .encode("utf-8")
            )
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'nonce-{csp_nonce}'; "
                f"script-src 'self' 'nonce-{csp_nonce}'; connect-src 'self' ws: wss:; frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("Content-Length", str(len(html_page)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html_page)
            return

        if path == "/api/info":
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "mycomputer",
                    "serverVersion": SERVER_VERSION,
                    "pcName": socket.gethostname(),
                    "port": TABLET_PORT,
                    "httpsPort": TABLET_HTTPS_PORT,
                    "tlsEnabled": TLS_ENABLED,
                    "tlsFingerprint": TLS_FINGERPRINT,
                },
            )
            return

        if path == "/manifest.json":
            manifest = {
                "name": "My Computer",
                "short_name": "My Computer",
                "start_url": "/",
                "display": "fullscreen",
                "orientation": "landscape",
                "background_color": "#FCFCFD",
                "theme_color": "#16191E",
                "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png"}],
            }
            self._send_json(200, manifest)
            return

        if path == "/icon.png" and os.path.exists(ICON_FILE):
            with open(ICON_FILE, "rb") as f:
                data = f.read()
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/download_apk":
            client_ip = str(self.client_address[0] if self.client_address else "global")
            allowed, retry_after = APK_RATE_LIMITER.allow(client_ip)
            if not allowed:
                self._send_json(429, {"ok": False, "error": f"下载过于频繁，请 {retry_after} 秒后重试"})
                return
            apk_fp = _resolve_apk_path()
            if not apk_fp:
                self._send_json(404, {"ok": False, "error": "APK 尚未构建"})
                return
            size = os.path.getsize(apk_fp)
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Disposition", 'attachment; filename="MyComputerTablet.apk"')
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with open(apk_fp, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        if path == "/api/screen/stream":
            qs = urllib.parse.parse_qs(parsed.query)
            ticket = (qs.get("ticket") or [""])[0].strip() or (self.headers.get("X-Screen-Ticket") or "").strip()
            authed_peer = self._authed_peer_id(screen_ticket_scope="stream")
            authed_by_header = bool(authed_peer)
            authed_by_ticket = bool(ticket and verify_screen_ticket(ticket, required_scope="stream"))
            if not (authed_by_header or authed_by_ticket):
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            owner_key = (
                authed_peer
                or (resolve_screen_ticket_peer(ticket, required_scope="stream") if authed_by_ticket else "")
                or str(self.client_address[0] if self.client_address else "unknown")
            )
            try:
                req_mon = int((qs.get("monitor") or ["0"])[0])
            except (ValueError, TypeError):
                req_mon = 0
            if req_mon != 0 and self._is_extended_display_forbidden(owner_key):
                self._send_json(403, {"ok": False, "error": "extended display is disabled for this device type"})
                return
            stream_id = secrets.token_hex(8)
            stop_ev = threading.Event()
            dirty_ev = threading.Event()
            too_many = False
            with _ACTIVE_STREAMS_LOCK:
                for sid, (okey, old_ev, old_dirty, _old_conn) in list(_ACTIVE_STREAMS.items()):
                    if okey == owner_key:
                        old_ev.set()
                        old_dirty.set()
                        _ACTIVE_STREAMS.pop(sid, None)
                if len(_ACTIVE_STREAMS) >= MAX_STREAM_CLIENTS:
                    too_many = True
                else:
                    _ACTIVE_STREAMS[stream_id] = (owner_key, stop_ev, dirty_ev, self.connection)
            if too_many:
                self._send_json(
                    429,
                    {"ok": False, "error": "too many active screen streams", "maxStreams": MAX_STREAM_CLIENTS},
                )
                return
            try:
                try:
                    mon_idx = int((qs.get("monitor") or ["0"])[0])
                except (ValueError, TypeError):
                    mon_idx = 0
                try:
                    max_w = int((qs.get("width") or ["1280"])[0])
                except (ValueError, TypeError):
                    max_w = 1280
                try:
                    qual = int((qs.get("quality") or ["60"])[0])
                except (ValueError, TypeError):
                    qual = 60
                try:
                    fps_cap = max(5, min(60, int((qs.get("fps") or ["30"])[0])))
                except (ValueError, TypeError):
                    fps_cap = 30
                show_cursor = str((qs.get("cursor") or ["1"])[0]).strip().lower() not in ("0", "false", "no")
                min_interval = 1.0 / float(fps_cap)
                notify_extended_stream_state(mon_idx, True)
                boundary = "mycomputerframe"
                self.close_connection = True
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={boundary}")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.connection.settimeout(2.0)
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                        # 512KB buffer for 1920p hi-res frames (200-450KB), 256KB for standard modes
                        sndbuf = 524288 if max_w >= 1600 else 262144
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, sndbuf)
                    except OSError as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                    b_sep = f"--{boundary}\r\n".encode("ascii")
                    self.wfile.write(b_sep)
                    self.wfile.flush()
                    last_sent_ref: Any = None
                    last_send_ts = 0.0
                    dyn_qual = qual
                    slow_streak = 0
                    while not stop_ev.is_set():
                        if authed_by_ticket:
                            if not verify_screen_ticket(ticket, required_scope="stream"):
                                break
                        else:
                            if not self._authed(screen_ticket_scope="stream"):
                                break
                        was_dirty = dirty_ev.is_set()
                        if was_dirty:
                            dirty_ev.clear()
                        t0 = time.monotonic()
                        jpeg_bytes, meta = capture_jpeg(
                            monitor_idx=mon_idx,
                            max_width=max_w,
                            quality=dyn_qual,
                            show_cursor=show_cursor,
                            force_fresh=was_dirty,
                        )
                        write_ms = 0.0
                        if jpeg_bytes:
                            reused_same = (
                                not was_dirty
                                and bool(meta.get("reused"))
                                and jpeg_bytes is last_sent_ref
                                and (t0 - last_send_ts) < 0.8
                            )
                            if not reused_same:
                                if stop_ev.is_set():
                                    break
                                hdr = (
                                    f"Content-Type: image/jpeg\r\n"
                                    f"Content-Length: {len(jpeg_bytes)}\r\n\r\n"
                                ).encode("ascii")
                                tw0 = time.monotonic()
                                # Append closing --boundary immediately so WebView/Chromium paints Frame N without waiting for Frame N+1
                                self.wfile.write(hdr + jpeg_bytes + b"\r\n" + b_sep)
                                self.wfile.flush()
                                write_ms = (time.monotonic() - tw0) * 1000.0
                                last_sent_ref = jpeg_bytes
                                last_send_ts = time.monotonic()
                                # Fast Wi-Fi jitter congestion control: immediate step-down on >45ms spike, smooth backoff on 2x >25ms
                                if write_ms > 45.0:
                                    dyn_qual = max(32, dyn_qual - 8)
                                    slow_streak = 0
                                elif write_ms > 25.0:
                                    slow_streak += 1
                                    if slow_streak >= 2:
                                        dyn_qual = max(32, dyn_qual - 5)
                                        slow_streak = 0
                                else:
                                    slow_streak = 0
                                    if write_ms < 12.0 and dyn_qual < qual:
                                        dyn_qual = min(qual, dyn_qual + 2)
                        elapsed = time.monotonic() - t0
                        wait = min_interval - elapsed
                        if wait > 0.002 and not dirty_ev.is_set():
                            # Wake immediately on stop_ev or input-triggered dirty_ev
                            deadline = time.monotonic() + wait
                            while not stop_ev.is_set() and not dirty_ev.is_set():
                                rem = deadline - time.monotonic()
                                if rem <= 0.002:
                                    break
                                dirty_ev.wait(min(rem, 0.02))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError) as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            finally:
                try:
                    notify_extended_stream_state(mon_idx, False)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                with _ACTIVE_STREAMS_LOCK:
                    _ACTIVE_STREAMS.pop(stream_id, None)
            return

        if path == "/api/bg-theme":
            self._send_json(200, {"ok": True, "theme": load_bg_theme(), "presets": BG_PRESETS})
            return

        if not self._authed(screen_ticket_scope=("stream" if path == "/api/screen/frame" else None)):
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return

        if path == "/api/ping":
            pid = self._authed_peer_id()
            qs = urllib.parse.parse_qs(parsed.query)
            lat_raw = (qs.get("latencyMs") or [self.headers.get("X-Tablet-Latency-Ms") or ""])[0]
            bat_raw = (qs.get("battery") or [self.headers.get("X-Tablet-Battery") or ""])[0]
            chg_raw = (qs.get("charging") or [self.headers.get("X-Tablet-Charging") or ""])[0]
            lat_val: Optional[float] = None
            bat_val: Optional[int] = None
            chg_val: Optional[bool] = None
            try:
                if str(lat_raw).strip():
                    cand_lat = float(str(lat_raw).strip())
                    if math.isfinite(cand_lat) and 0.0 <= cand_lat <= 60000.0:
                        lat_val = cand_lat
            except ValueError:
                lat_val = None
            try:
                if str(bat_raw).strip():
                    bat_val = int(float(str(bat_raw).strip()))
            except ValueError:
                bat_val = None
            if str(chg_raw).strip().lower() in ("1", "true", "yes"):
                chg_val = True
            elif str(chg_raw).strip().lower() in ("0", "false", "no"):
                chg_val = False
            cip = str(self.client_address[0] if self.client_address else "").strip()
            if pid and not pid.startswith("harmony:") and pid != "harmony_paired":
                TABLET_PEERS.update_telemetry(pid, ip=cip, latency_ms=lat_val, battery=bat_val, charging=chg_val)
            self._send_json(
                200,
                {
                    "ok": True,
                    "serverVersion": SERVER_VERSION,
                    "pcName": socket.gethostname(),
                    "httpsPort": TABLET_HTTPS_PORT,
                    "tlsEnabled": TLS_ENABLED,
                    "tlsFingerprint": TLS_FINGERPRINT,
                    "bgTheme": load_bg_theme(),
                },
            )
            return

        if path == "/api/peers":
            caller_id = self._authed_peer_id()
            peers = [
                {**p, "isSelf": (str(p.get("id") or "") == caller_id)}
                for p in TABLET_PEERS.list_public()
            ]
            self._send_json(200, {"ok": True, "selfId": caller_id, "peers": peers})
            return

        if path == "/api/clipboard":
            cur_txt = get_clipboard_text() or ""
            if cur_txt:
                CLIPBOARD_HISTORY.push_text(cur_txt, source="pc")
            self._send_json(200, {"ok": True, "text": cur_txt})
            return

        if path == "/api/clipboard/history":
            cur_txt = get_clipboard_text() or ""
            if cur_txt:
                CLIPBOARD_HISTORY.push_text(cur_txt, source="pc")
            self._send_json(200, {"ok": True, "items": CLIPBOARD_HISTORY.list_items(include_text=True)})
            return

        if path == "/api/usb/status":
            self._send_json(200, USB_TUNNEL.status())
            return

        if path == "/api/screen/virtual-displays":
            if self._is_extended_display_forbidden(self._authed_peer_id()):
                self._send_json(403, {"ok": False, "error": "virtual display is disabled for this device type"})
                return
            self._send_json(200, {"ok": True, **detect_virtual_displays()})
            return

        if path == "/api/screen/vdd":
            if self._is_extended_display_forbidden(self._authed_peer_id()):
                self._send_json(403, {"ok": False, "error": "virtual display is disabled for this device type"})
                return
            self._send_json(200, get_vdd_status())
            return

        if path == "/api/devices":
            self._send_json(200, {"ok": True, "devices": DEVICE_MANAGER.list_devices(), "peers": TABLET_PEERS.list_public()})
            return

        if path == "/api/diagnostics":
            bt_st = None
            if callable(BT_STATUS_PROVIDER):
                try:
                    bt_st = BT_STATUS_PROVIDER()
                except Exception as exc:
                    bt_st = {"available": False, "error": str(exc)}
            self._send_json(200, run_diagnostics(bt_status=bt_st, usb_status=USB_TUNNEL.status()))
            return

        if path == "/api/clipboard/image":
            img = get_clipboard_image_png()
            if not img:
                self.send_response(204)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(img)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(img)
            return

        if path == "/api/files":
            items = []
            try:
                for fn in os.listdir(RECEIVED_DIR):
                    if fn.startswith(".") or fn.endswith(".part"):
                        continue
                    fp = os.path.join(RECEIVED_DIR, fn)
                    if os.path.isfile(fp) and not os.path.islink(fp):
                        st = os.stat(fp)
                        items.append({"name": fn, "size": st.st_size, "mtime": int(st.st_mtime)})
                items.sort(key=lambda x: x["mtime"], reverse=True)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            self._send_json(200, {"ok": True, "files": items[:30]})
            return

        if path == "/api/files/download":
            qs = urllib.parse.parse_qs(parsed.query)
            raw_name = (qs.get("name") or [""])[0]
            safe_name = os.path.basename(raw_name.replace("\\", "/")).strip()
            fp = os.path.join(RECEIVED_DIR, safe_name)
            base_real = os.path.realpath(RECEIVED_DIR)
            fp_real = os.path.realpath(fp)
            if (
                not safe_name
                or safe_name.startswith(".")
                or safe_name in (".", "..")
                or safe_name.endswith(".part")
                or os.path.islink(fp)
                or not fp_real.startswith(base_real + os.sep)
                or not os.path.isfile(fp)
            ):
                self._send_json(404, {"ok": False, "error": "file not found"})
                return
            size = os.path.getsize(fp)
            encoded = urllib.parse.quote(safe_name)
            ascii_fallback = re.sub(r"[^A-Za-z0-9._-]", "_", safe_name) or "download.bin"
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 524288)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            with open(fp, "rb") as f:
                while True:
                    chunk = f.read(524288)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        if path == "/api/screen/monitors":
            qs = urllib.parse.parse_qs(parsed.query)
            force_refresh = str((qs.get("refresh") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
            mons = list_monitors(force_refresh=force_refresh)
            virt = get_virtual_desktop_rect()
            vdd_info = _get_cached_virtual_displays(force_refresh=force_refresh)
            self._send_json(
                200,
                {
                    "ok": True,
                    "monitors": mons,
                    "virtual": virt,
                    "hasExtended": len(mons) > 1,
                    "virtualDisplay": vdd_info,
                },
            )
            return

        if path == "/api/screen/frame":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                mon_idx = int((qs.get("monitor") or ["0"])[0])
            except (ValueError, TypeError):
                mon_idx = 0
            frame_peer = self._authed_peer_id(screen_ticket_scope="stream")
            if mon_idx != 0 and self._is_extended_display_forbidden(frame_peer):
                self._send_json(403, {"ok": False, "error": "extended display is disabled for this device type"})
                return
            if mon_idx > 0:
                touch_extended_activity(mon_idx)
            try:
                max_w = int((qs.get("width") or ["1280"])[0])
            except (ValueError, TypeError):
                max_w = 1280
            try:
                qual = int((qs.get("quality") or ["65"])[0])
            except (ValueError, TypeError):
                qual = 65
            show_cursor = str((qs.get("cursor") or ["1"])[0]).strip().lower() not in ("0", "false", "no")
            jpeg_bytes, meta = capture_jpeg(
                monitor_idx=mon_idx,
                max_width=max_w,
                quality=qual,
                show_cursor=show_cursor,
            )
            if not jpeg_bytes:
                cip = str(self.client_address[0] if self.client_address else "")
                _audit_action("screen.capture_failed", frame_peer, cip, str(meta.get("error") or ""))
                self._send_json(500, {"ok": False, "error": "capture_failed"})
                return
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Screen-Meta", json.dumps(meta, separators=(",", ":")))
            self.end_headers()
            self.wfile.write(jpeg_bytes)
            return

        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/pair":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            client_ip = str(self.client_address[0] if self.client_address else "global")
            allowed, retry_after = PAIR_RATE_LIMITER.allow(client_ip)
            if not allowed:
                self._send_json(
                    429,
                    {"ok": False, "error": f"配对请求过于频繁，请 {retry_after} 秒后重试", "retryAfter": retry_after},
                )
                return
            client_id = str(body.get("clientId", "") or body.get("client_id", ""))
            token, peer_id, err_msg = TABLET_PEERS.pair_with_id_result(
                str(body.get("pin", "")),
                str(body.get("deviceName", "")),
                client_ip=client_ip,
                client_id=client_id,
            )
            if not token:
                status_code = 429 if ("锁定" in err_msg or "次数过多" in err_msg) else 403
                self._send_json(status_code, {"ok": False, "error": err_msg or "配对码错误，请核对电脑端显示的 6 位数字"})
                return
            PAIR_RATE_LIMITER.reset(client_ip)
            try:
                DEVICE_MANAGER.register_or_touch(
                    device_id=peer_id,
                    name=str(body.get("deviceName", "")) or "平板设备",
                    device_type=str(body.get("deviceType", "tablet")),
                    remote_ip=client_ip,
                    allow_unrevoke=True,
                )
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            self._send_json(
                200,
                {
                    "ok": True,
                    "token": token,
                    "deviceId": peer_id,
                    "serverVersion": SERVER_VERSION,
                    "pcName": socket.gethostname(),
                    "httpsPort": TABLET_HTTPS_PORT,
                    "tlsEnabled": TLS_ENABLED,
                    "tlsFingerprint": TLS_FINGERPRINT,
                },
            )
            return

        if path == "/api/pair_harmony":
            client_ip = str(self.client_address[0] if self.client_address else "").strip()
            allowed, retry_after = PAIR_RATE_LIMITER.allow(client_ip or "global")
            if not allowed:
                self.close_connection = True
                self._send_json(
                    429,
                    {"ok": False, "error": f"配对请求过于频繁，请 {retry_after} 秒后重试", "retryAfter": retry_after},
                )
                return
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            pin = str(body.get("pin", "")).strip()
            token = str(body.get("token", "")).strip()
            raw_dtype = str(body.get("deviceType", "")).strip().lower()
            if raw_dtype not in ("harmony_phone", "harmony_tablet", "harmony_pc"):
                raw_dtype = "harmony_phone"
            default_label = (
                "HarmonyOS 电脑" if raw_dtype == "harmony_pc"
                else ("HarmonyOS 平板" if raw_dtype == "harmony_tablet" else "HarmonyOS 手机")
            )
            device_name = str(body.get("deviceName", "")).strip() or default_label
            raw_ip = str(body.get("phoneIp", "")).strip()
            if raw_ip and raw_ip not in ("0.0.0.0", "127.0.0.1") and _is_private_or_loopback_ip(raw_ip):
                phone_ip = raw_ip
            else:
                phone_ip = client_ip
            try:
                phone_port = int(body.get("phonePort", 19810))
            except (ValueError, TypeError):
                phone_port = -1
            if (
                not re.fullmatch(r"[0-9a-fA-F]{32,128}", token)
                or not _is_private_or_loopback_ip(phone_ip)
                or not (1 <= phone_port <= 65535)
            ):
                self._send_json(400, {"ok": False, "error": "设备凭证、端口或局域网地址无效"})
                return
            pin_ok, err_msg = TABLET_PEERS.verify_and_consume_pin_ex(pin, client_ip=client_ip or "global")
            if not pin_ok:
                status_code = 429 if ("锁定" in err_msg or "次数过多" in err_msg) else 403
                self._send_json(status_code, {"ok": False, "error": err_msg or "配对码错误，请核对电脑端显示的 6 位数字"})
                return
            PAIR_RATE_LIMITER.reset(client_ip or "global")
            try:
                DEVICE_MANAGER.register_or_touch(
                    device_id=f"harmony:{phone_ip}",
                    name=device_name,
                    device_type=raw_dtype,
                    remote_ip=phone_ip,
                    allow_unrevoke=True,
                )
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            if callable(ON_HARMONY_PAIRED):
                try:
                    ON_HARMONY_PAIRED(phone_ip, phone_port, token, device_name)
                except Exception as e:
                    _audit_action("pair_harmony.error", "", client_ip, str(e))
                    self._send_json(500, {"ok": False, "error": "harmony_pair_failed"})
                    return
            self._send_json(
                200,
                {
                    "ok": True,
                    "pcName": socket.gethostname(),
                    "httpsPort": TABLET_HTTPS_PORT,
                    "tlsEnabled": TLS_ENABLED,
                    "tlsFingerprint": TLS_FINGERPRINT,
                },
            )
            return

        if not self._authed(screen_ticket_scope=("cmd" if path == "/api/cmd" else None)):
            self._drain_small_body()
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return

        if path == "/api/bg-theme":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            theme = save_bg_theme(body)
            self._send_json(200, {"ok": True, "theme": theme, "presets": BG_PRESETS})
            return

        if path == "/api/cmd":
            body = self._read_json()
            if not isinstance(body, dict):
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            cmds = body.get("cmds")
            if isinstance(cmds, list):
                all_ok = True
                for item in cmds[:64]:
                    if isinstance(item, dict):
                        if not execute_pc_command(item):
                            all_ok = False
                _notify_screen_dirty()
                self._send_json(200, {"ok": all_ok, "uipiBlocked": get_last_uipi_blocked()})
                return
            ok = execute_pc_command(body)
            _notify_screen_dirty()
            self._send_json(200, {"ok": ok, "uipiBlocked": get_last_uipi_blocked()})
            return

        if path == "/api/clipboard":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            txt = str(body.get("text", ""))
            if txt:
                peer_id = self._authed_peer_id()
                peer_name = _resolve_peer_name(peer_id)
                CLIPBOARD_HISTORY.push_text(txt, source=f"tablet:{peer_name}")
                if callable(ON_TABLET_CLIPBOARD):
                    try:
                        ON_TABLET_CLIPBOARD(txt, peer_name)
                    except TypeError:
                        try:
                            ON_TABLET_CLIPBOARD(txt)
                        except Exception as _exc:
                            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                set_clipboard_text(txt)
            self._send_json(200, {"ok": True})
            return

        if path == "/api/clipboard/apply":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            item_id = str(body.get("id", "")).strip()
            res = CLIPBOARD_HISTORY.apply_item(
                item_id,
                set_text_fn=set_clipboard_text,
                set_image_fn=set_windows_clipboard_image_bytes,
            )
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/clipboard/image":
            ctype = str(self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                body = self._read_json(max_bytes=6 * 1024 * 1024)
                if body is None:
                    self._send_json(400, {"ok": False, "error": "invalid json object"})
                    return
                try:
                    raw = ClipboardHistoryStore.decode_base64_image(str(body.get("dataBase64", "")))
                except Exception:
                    self._send_json(400, {"ok": False, "error": "invalid base64 image"})
                    return
                filename = str(body.get("filename", ""))
            else:
                length, cl_err = parse_strict_content_length(self.headers, max_bytes=MAX_IMAGE_BYTES, allow_empty=False)
                if cl_err is not None or length is None or length <= 8:
                    self.close_connection = True
                    msg_err = "chunked encoding not supported" if cl_err == "chunked" else "invalid image size"
                    self._send_json(400, {"ok": False, "error": msg_err})
                    return
                raw = self.rfile.read(length)
                if len(raw) != length:
                    self.close_connection = True
                    self._send_json(400, {"ok": False, "error": "incomplete image upload"})
                    return
                filename = ""
            if len(raw) <= 8 or len(raw) > MAX_IMAGE_BYTES:
                self._send_json(400, {"ok": False, "error": "invalid image size"})
                return
            mime, _, _ = detect_image_mime_and_dims(raw)
            if not mime:
                self._send_json(400, {"ok": False, "error": "unsupported image format (PNG/JPEG required)"})
                return
            try:
                ok, cmsg = set_windows_clipboard_image_bytes(raw)
                if not ok:
                    ok = set_clipboard_image_png(raw)
                    if ok:
                        cmsg = "已通过 PNG 回退写入系统剪贴板"
            except Exception as exc:
                ok, cmsg = False, str(exc)
            if not ok:
                self._send_json(400, {"ok": False, "error": cmsg or "failed to set clipboard image"})
                return
            entry, msg = CLIPBOARD_HISTORY.push_image(raw, source="tablet", filename=filename)
            if not entry:
                self._send_json(400, {"ok": False, "error": msg})
                return
            self._send_json(200, {"ok": True, "item": entry, "message": cmsg, "bytes": len(raw)})
            return

        if path == "/api/upload":
            raw_name = (qs.get("name") or [f"tablet_{int(time.time())}.bin"])[0]
            length, cl_err = parse_strict_content_length(self.headers, max_bytes=500 * 1024 * 1024, allow_empty=False)
            if cl_err == "missing":
                self.close_connection = True
                self._send_json(411, {"ok": False, "error": "length required"})
                return
            if cl_err is not None or length is None:
                self.close_connection = True
                self._send_json(400, {"ok": False, "error": "chunked encoding not supported" if cl_err == "chunked" else "invalid size"})
                return
            if not _UPLOAD_SEM.acquire(blocking=False):
                self.close_connection = True
                self._send_json(429, {"ok": False, "error": "too_many_concurrent_uploads"})
                return
            dest = ""
            try:
                try:
                    os.makedirs(RECEIVED_DIR, exist_ok=True)
                    free_bytes = shutil.disk_usage(RECEIVED_DIR).free
                except OSError as _du_exc:
                    _mc_logger.warning("disk_usage check failed for %s: %s", RECEIVED_DIR, _du_exc)
                    free_bytes = None
                if free_bytes is not None and free_bytes < length + _UPLOAD_FREE_MARGIN_BYTES:
                    self.close_connection = True
                    self._send_json(507, {"ok": False, "error": "insufficient_storage"})
                    return
                dest, clean = _safe_unique_upload_path(RECEIVED_DIR, raw_name, reserve=True)
                part_path = f"{dest}.{secrets.token_hex(4)}.part"
                remaining = length
                try:
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 524288)
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                try:
                    with open(part_path, "wb") as out:
                        while remaining > 0:
                            chunk = self.rfile.read(min(524288, remaining))
                            if not chunk:
                                break
                            out.write(chunk)
                            remaining -= len(chunk)
                    if remaining != 0:
                        try:
                            os.unlink(part_path)
                        except OSError as _exc:
                            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                        self.close_connection = True
                        self._send_json(400, {"ok": False, "error": "incomplete upload"})
                        return
                    os.replace(part_path, dest)
                    peer_id = self._authed_peer_id()
                    peer_name = _resolve_peer_name(peer_id)
                    record_file_source(clean, peer_id, peer_name, device_type="tablet")
                except Exception as e:
                    try:
                        if os.path.exists(part_path):
                            os.unlink(part_path)
                    except OSError as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                    self.close_connection = True
                    cip = str(self.client_address[0] if self.client_address else "")
                    try:
                        upload_peer = self._authed_peer_id()
                    except Exception:
                        upload_peer = ""
                    _audit_action("upload.error", upload_peer, cip, str(e))
                    self._send_json(500, {"ok": False, "error": "upload_failed"})
                    return
                self._send_json(200, {"ok": True, "saved": clean, "bytes": length, "remoteVerified": True})
                return
            finally:
                if dest:
                    _release_upload_path(dest)
                _UPLOAD_SEM.release()

        if path == "/api/screen/ticket":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            peer_id = self._authed_peer_id()
            resp_data: Dict[str, Any] = {
                "ok": True,
                "ticket": issue_screen_ticket(peer_id=peer_id, scope="stream"),
                "ttl": 600,
            }
            if bool(body.get("includeCmd")):
                resp_data["cmdTicket"] = issue_screen_ticket(peer_id=peer_id, scope="cmd")
            self._send_json(200, resp_data)
            return

        if path == "/api/screen/vdd":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            action = str(body.get("action", "")).strip().lower()
            caller_id = self._authed_peer_id()
            cip = str(self.client_address[0] if self.client_address else "")
            if self._is_extended_display_forbidden(caller_id):
                self._send_json(403, {"ok": False, "error": "virtual display is disabled for this device type"})
                return
            _audit_action("screen.vdd", caller_id, cip, action)
            if action == "install":
                self._send_json(403, {"ok": False, "error": "虚拟拓展屏驱动安装仅支持在电脑端本地触发，请前往桌面端操作"})
            elif action == "enable":
                res = enable_extend_display(allow_uac=False)
                self._send_json(403 if res.get("localActionRequired") else 200, res)
            elif action == "disable":
                self._send_json(200, restore_single_display())
            elif action == "auto_restore":
                val = set_auto_restore(bool(body.get("enabled", True)))
                self._send_json(200, {"ok": True, "autoRestoreOnDisconnect": val})
            else:
                self._send_json(400, {"ok": False, "error": "unsupported vdd action"})
            return

        if path == "/api/screen/display_mode":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            mode = str(body.get("mode", "")).strip().lower()
            caller_id = self._authed_peer_id()
            cip = str(self.client_address[0] if self.client_address else "")
            if self._is_extended_display_forbidden(caller_id):
                self._send_json(403, {"ok": False, "error": "extended display is disabled for this device type"})
                return
            if os.name != "nt":
                self._send_json(400, {"ok": False, "error": "仅支持 Windows 系统"})
                return
            try:
                if mode == "extend":
                    _audit_action("screen.display_mode", caller_id, cip, "extend")
                    res = enable_extend_display(allow_uac=False)
                    res["mode"] = "extend"
                    self._send_json(403 if res.get("localActionRequired") else 200, res)
                elif mode == "internal":
                    _audit_action("screen.display_mode", caller_id, cip, "internal")
                    res = restore_single_display()
                    res["mode"] = "internal"
                    self._send_json(200, res)
                elif mode == "clone":
                    _audit_action("screen.display_mode", caller_id, cip, "clone")
                    from vdd_manager import set_clone_display
                    res = set_clone_display()
                    res["mode"] = "clone"
                    self._send_json(200 if res.get("ok") else 500, res)
                elif mode == "open_settings":
                    _audit_action("screen.display_mode", caller_id, cip, "open_settings")
                    os.startfile("ms-settings:display")
                    self._send_json(200, {"ok": True, "mode": "open_settings", "message": "已在电脑端打开 Windows 显示设置"})
                else:
                    self._send_json(400, {"ok": False, "error": "unsupported display mode"})
            except Exception as exc:
                _audit_action("screen.display_mode.error", caller_id, cip, str(exc))
                self._send_json(500, {"ok": False, "error": "display_mode_failed"})
            return

        if path == "/api/usb/enable":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            caller_id = self._authed_peer_id()
            cip = str(self.client_address[0] if self.client_address else "")
            serial = str(body.get("serial", ""))
            _audit_action("usb.enable", caller_id, cip, serial)
            try:
                res = USB_TUNNEL.enable(serial=serial)
                status = 400 if (not res.get("ok") and "serial" in str(res.get("error", "")).lower()) else 200
                self._send_json(status, res)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/usb/disable":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            caller_id = self._authed_peer_id()
            cip = str(self.client_address[0] if self.client_address else "")
            serial = str(body.get("serial", ""))
            _audit_action("usb.disable", caller_id, cip, serial)
            try:
                res = USB_TUNNEL.disable(serial=serial)
                status = 400 if (not res.get("ok") and "serial" in str(res.get("error", "")).lower()) else 200
                self._send_json(status, res)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/devices/rename":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            caller_id = self._authed_peer_id()
            did = str(body.get("deviceId", "") or body.get("id", "")).strip()
            alias = str(body.get("alias", ""))
            if not did or did != caller_id:
                self._send_json(403, {"ok": False, "error": "forbidden: can only rename self"})
                return
            peer_res = TABLET_PEERS.rename(did, alias)
            dm_res = DEVICE_MANAGER.rename_device(did, alias)
            ok = bool(peer_res.get("ok") or dm_res.get("ok"))
            self._send_json(200 if ok else 404, peer_res if peer_res.get("ok") else dm_res)
            return

        if path == "/api/devices/revoke":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            caller_id = self._authed_peer_id()
            did = str(body.get("deviceId", "") or body.get("id", "")).strip()
            if not did or did != caller_id:
                self._send_json(403, {"ok": False, "error": "forbidden: can only revoke self"})
                return
            ok_peer = TABLET_PEERS.revoke(did)
            res = DEVICE_MANAGER.revoke_device(did)
            revoked_tickets = revoke_screen_tickets_for_peer(did)
            if (did.startswith("harmony:") or did == "harmony_paired") and callable(ON_HARMONY_REVOKED):
                try:
                    ON_HARMONY_REVOKED(did)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            self._send_json(
                200,
                {"ok": bool(ok_peer or res.get("ok")), "deviceId": did, "revokedTickets": revoked_tickets},
            )
            return

        if path == "/api/peers/revoke":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            caller_id = self._authed_peer_id()
            did = str(body.get("id", "") or body.get("deviceId", "")).strip()
            if not did or did != caller_id:
                self._send_json(403, {"ok": False, "error": "forbidden: can only revoke self"})
                return
            ok = TABLET_PEERS.revoke(did)
            dm_res = DEVICE_MANAGER.revoke_device(did)
            revoked_tickets = revoke_screen_tickets_for_peer(did)
            if (did.startswith("harmony:") or did == "harmony_paired") and callable(ON_HARMONY_REVOKED):
                try:
                    ON_HARMONY_REVOKED(did)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            self._send_json(200, {"ok": bool(ok or dm_res.get("ok")), "revokedTickets": revoked_tickets})
            return

        self._drain_small_body()
        self._send_json(404, {"ok": False, "error": "not found"})


class _ThreadedHTTPSLANServer(_ThreadedLANServer):
    """Per-connection TLS handshake in worker thread to prevent accept()-loop slowloris DoS."""

    def __init__(self, server_address, RequestHandlerClass, ssl_ctx):
        self._ssl_ctx = ssl_ctx
        super().__init__(server_address, RequestHandlerClass)

    def process_request_thread(self, request, client_address):
        ip = client_address[0] if isinstance(client_address, tuple) and client_address else ""
        tls_sock = None
        try:
            request.settimeout(5.0)
            tls_sock = self._ssl_ctx.wrap_socket(
                request, server_side=True, do_handshake_on_connect=False
            )
            tls_sock.settimeout(5.0)
            tls_sock.do_handshake()
            tls_sock.settimeout(30.0)
        except Exception:
            try:
                (tls_sock or request).close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            self._release_conn_slot(ip)
            return
        super().process_request_thread(tls_sock, client_address)


def start_tablet_server() -> Dict[str, Any]:
    """Start the Unified LAN Companion server on 0.0.0.0:19801 (HTTP) and 0.0.0.0:19802 (HTTPS/TLS)."""
    global TLS_ENABLED, TLS_FINGERPRINT
    lan_ip = detect_pc_lan_ip()
    https_url = ""
    try:
        srv = _ThreadedLANServer(("0.0.0.0", TABLET_PORT), TabletHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            start_vdd_disconnect_watchdog()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        # Pre-warm DXGI + D3D11 + GDI+ with exact primary monitor target_rect so first mirroring frame avoids ~146ms cold-start
        def _bg_warmup_dxgi() -> None:
            try:
                capture_jpeg(monitor_idx=0, max_width=1280, quality=70, show_cursor=True, force_fresh=True)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        threading.Thread(target=_bg_warmup_dxgi, daemon=True, name="DxgiWarmup").start()
        try:
            cert_path, key_path, fp = ensure_lan_tls_cert(DATA_DIR, [lan_ip])
            if cert_path and key_path and fp:
                ssl_ctx = build_tls_server_context(cert_path, key_path)
                if ssl_ctx is not None:
                    https_srv = _ThreadedHTTPSLANServer(
                        ("0.0.0.0", TABLET_HTTPS_PORT), TabletHandler, ssl_ctx
                    )
                    threading.Thread(target=https_srv.serve_forever, daemon=True).start()
                    TLS_ENABLED = True
                    TLS_FINGERPRINT = fp
                    https_url = f"https://{lan_ip}:{TABLET_HTTPS_PORT}"
        except Exception:
            TLS_ENABLED = False
            TLS_FINGERPRINT = ""
        return {
            "ok": True,
            "url": f"http://{lan_ip}:{TABLET_PORT}",
            "httpsUrl": https_url,
            "httpsPort": TABLET_HTTPS_PORT,
            "tlsEnabled": TLS_ENABLED,
            "tlsFingerprint": TLS_FINGERPRINT,
            "pin": TABLET_PEERS.pin,
            "port": TABLET_PORT,
        }
    except Exception as e:
        return {"ok": False, "error": str(e), "url": f"http://{lan_ip}:{TABLET_PORT}", "pin": TABLET_PEERS.pin}


def pair_over_bluetooth(pin: str, device_name: str = "", device_type: str = "phone") -> Dict[str, Any]:
    """Rate-limited in-band Bluetooth SPP 6-digit PIN pairing for AP-isolated networks."""
    bt_key = "bluetooth:spp"
    allowed, retry_after = PAIR_RATE_LIMITER.allow(bt_key)
    if not allowed:
        return {"ok": False, "error": f"配对请求过于频繁，请 {retry_after} 秒后重试", "retryAfter": retry_after}
    token, peer_id, err_msg = TABLET_PEERS.pair_with_id_result(
        str(pin or "").strip(),
        str(device_name or "").strip() or "蓝牙设备",
        client_ip=bt_key,
    )
    if not token:
        return {"ok": False, "error": err_msg or "配对码错误，请核对电脑端显示的 6 位数字"}
    PAIR_RATE_LIMITER.reset(bt_key)
    try:
        DEVICE_MANAGER.register_or_touch(
            device_id=peer_id,
            name=str(device_name or "").strip() or "蓝牙设备",
            device_type=str(device_type or "phone").strip() or "phone",
            remote_ip=bt_key,
            allow_unrevoke=True,
        )
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return {"ok": True, "token": token, "deviceId": peer_id}
