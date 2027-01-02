"""
PivotLink Desktop Local Server (127.0.0.1:19800).
Serves the modern desktop UI and bridges:
- Instant automatic bidirectional clipboard (native UTF-16LE on Windows, zero mojibake)
- Optional automatic file send when user presses Ctrl+C on files in Explorer
- Drag-and-drop / Ctrl+V streaming binary file transfer (zero 3MB cap)
- LAN discovery, 6-digit PIN pairing, Find-My-Phone ring, and live latency telemetry
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import atexit
import base64
import ctypes
import ctypes.wintypes as wt
import gzip
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import re
import secrets
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional, Tuple

from bg_theme import BG_PRESETS, load_bg_theme, save_bg_theme
from bt_bridge import BluetoothSppServer
from clipboard_bridge import ClipboardWatcher, set_clipboard_files, set_clipboard_text
from geek_bridge import GeekBridge
from http_utils import GzipFileCache, parse_strict_content_length
from lan_client import DEFAULT_HTTP_PORT, PivotLinkClient, discover_devices
from pc_control import execute_pc_command, release_all_inputs
from pc_to_phone_input import PcToPhoneInputShare
from usb_bridge import get_usb_status, setup_usb_forwarding

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
UI_FILE = os.path.join(BASE_DIR, "ui", "index.html")
LEGACY_CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
_LOCAL_APPDATA = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
CONFIG_DIR = os.environ.get("MYCOMPUTER_DATA_DIR") or os.path.join(_LOCAL_APPDATA, "MyComputer")
os.makedirs(CONFIG_DIR, exist_ok=True)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
SYNCED_FILES_STATE = os.path.join(CONFIG_DIR, "synced_files.json")
LOCAL_TOKEN_FILE = os.path.join(CONFIG_DIR, "local_token")
APP_VERSION = "2.2.4"
LOCAL_PORT = int(os.environ.get("PIVOTLINK_UI_PORT", "19800"))
PC_DISCOVERY_PORT = 19812
MAX_CLIP_HISTORY_CHARS = 200_000
APK_PATH = os.path.join(PROJECT_ROOT, "android_tablet", "build", "MyComputerTablet.apk")


def _resolve_apk_path() -> str:
    for cand in (
        os.path.join(BASE_DIR, "ui", "MyComputerTablet.apk"),
        APK_PATH,
        os.path.join(PROJECT_ROOT, "MyComputerTablet.apk"),
    ):
        if os.path.isfile(cand):
            return cand
    return ""
from server_csp import build_console_csp, render_index_html
from win_net_utils import (
    DISCOVERY_AUTH_ALGO,
    DISCOVERY_PROTO_VERSION,
    _SHELLEXECUTEINFOW,
    _detect_network_profile,
    _net_profile_cache,
    _net_profile_lock,
    _net_profile_wake,
    _probe_network_profile_sync,
    _start_net_profile_monitor,
    _sys32_exe,
    _trigger_firewall_fix_uac,
    _windows_powershell_exe,
    _windows_system32_dir,
    sign_discovery_payload,
    start_pc_discovery_beacon,
    verify_discovery_payload,
)


def _start_pc_discovery_beacon() -> None:
    """Broadcast PC presence on UDP 19812 with proto=2 HMAC-SHA256 negotiation."""
    start_pc_discovery_beacon(APP_VERSION, PC_DISCOVERY_PORT)

def _load_or_create_local_token() -> str:
    try:
        if os.path.isfile(LOCAL_TOKEN_FILE):
            with open(LOCAL_TOKEN_FILE, "r", encoding="utf-8") as f:
                existing = f.read().strip()
            if len(existing) == 48 and all(c in "0123456789abcdef" for c in existing.lower()):
                return existing
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return secrets.token_hex(24)


def _ensure_writable_dir(primary: str, fallback_leaf: str) -> str:
    try:
        os.makedirs(primary, exist_ok=True)
        return primary
    except OSError:
        import tempfile
        alt = os.path.join(tempfile.gettempdir(), "MyComputer", fallback_leaf)
        os.makedirs(alt, exist_ok=True)
        return alt


RECEIVED_DIR = _ensure_writable_dir(os.path.join(CONFIG_DIR, "received_files"), "received_files")
SYNCED_PHOTOS_DIR = _ensure_writable_dir(os.path.join(CONFIG_DIR, "synced_photos"), "synced_photos")
LOCAL_TOKEN = _load_or_create_local_token()
SAFE_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
DANGEROUS_DESKTOP_EXTS = {
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".hta", ".scr", ".com", ".pif", ".lnk", ".reg", ".msc", ".cpl",
    ".dll", ".jar", ".py", ".pyw", ".url", ".scf", ".iso", ".chm", ".docm", ".xlsm",
    ".pptm", ".potm", ".ppsm", ".xltm", ".xlam",
}
_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
    "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
}


def _parse_int(val: Any, default: int = 0, min_val: Optional[int] = None, max_val: Optional[int] = None) -> int:
    try:
        n = int(val)
    except (ValueError, TypeError):
        return default
    if min_val is not None and n < min_val:
        return min_val
    if max_val is not None and n > max_val:
        return max_val
    return n


def _write_local_token_file() -> None:
    tmp = ""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = f"{LOCAL_TOKEN_FILE}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        if os.name != "nt":
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(LOCAL_TOKEN)
                f.flush()
                os.fsync(f.fileno())
        else:
            # Pre-create empty temp file and tighten ACL (fail-closed) before writing token material
            with open(tmp, "wb"):
                pass
            user = os.environ.get("USERNAME", "").strip()
            domain = os.environ.get("USERDOMAIN", "").strip()
            principal = f"{domain}\\{user}" if (domain and user) else user
            if not principal:
                raise PermissionError("empty Windows principal for local token ACL")
            icacls_exe = _sys32_exe("icacls.exe")
            if not os.path.isfile(icacls_exe):
                raise FileNotFoundError(f"System32 icacls.exe missing: {icacls_exe}")
            res = subprocess.run(
                [
                    icacls_exe,
                    tmp,
                    "/inheritance:r",
                    "/grant:r",
                    f"{principal}:(F)",
                    "*S-1-5-32-544:(F)",
                    "*S-1-5-18:(F)",
                ],
                capture_output=True,
                timeout=5,
                creationflags=0x08000000,
            )
            if res.returncode != 0:
                raise PermissionError(f"icacls failed for local token tmp (exit={res.returncode})")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(LOCAL_TOKEN)
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, LOCAL_TOKEN_FILE)
        if os.name != "nt":
            try:
                os.chmod(LOCAL_TOKEN_FILE, 0o600)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    except Exception as exc:
        print(f"[server] error: _write_local_token_file failed (fail-closed): {exc}", flush=True)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


def _is_private_or_loopback_host(host: str) -> bool:
    h = str(host or "").strip()
    if not h:
        return False
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def _sanitize_filename(raw_name: str) -> str:
    base = os.path.basename(str(raw_name or "").replace("\\", "/"))
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .").replace("..", "_").strip(" .")
    if not clean or clean in (".", ".."):
        return f"file_{int(time.time())}.bin"
    if len(clean) > 180:
        stem_cut, ext_cut = os.path.splitext(clean)
        clean = stem_cut[: max(1, 180 - len(ext_cut))] + ext_cut
    first_part = clean.split(".")[0].lower()
    if first_part in _WINDOWS_RESERVED_NAMES:
        clean = f"_{clean}"
    return clean


def _is_dangerous_desktop_name(raw_name: str) -> bool:
    clean = _sanitize_filename(raw_name)
    ext = os.path.splitext(clean)[1].rstrip(" .").lower()
    return ext in DANGEROUS_DESKTOP_EXTS


_UNIQUE_DEST_LOCK = threading.Lock()
_IN_FLIGHT_DEST_PATHS: set[str] = set()


def _release_unique_dest(dest: str) -> None:
    if not dest:
        return
    key = os.path.normcase(os.path.abspath(dest))
    with _UNIQUE_DEST_LOCK:
        _IN_FLIGHT_DEST_PATHS.discard(key)


def _safe_unique_dest(target_dir: str, raw_name: str, reserve: bool = False) -> str:
    clean = _sanitize_filename(raw_name)
    base, ext = os.path.splitext(clean)
    with _UNIQUE_DEST_LOCK:
        cand = os.path.join(target_dir, clean)
        idx = 1
        while True:
            norm_key = os.path.normcase(os.path.abspath(cand))
            if not os.path.exists(cand) and not os.path.islink(cand) and norm_key not in _IN_FLIGHT_DEST_PATHS:
                if reserve:
                    _IN_FLIGHT_DEST_PATHS.add(norm_key)
                return cand
            cand = os.path.join(target_dir, f"{base} ({idx}){ext}")
            idx += 1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


if os.name == "nt":
    _crypt32_win = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32_win = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32_win = ctypes.WinDLL("shell32", use_last_error=True)
    _crypt32_win.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wt.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32_win.CryptProtectData.restype = wt.BOOL
    _crypt32_win.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32_win.CryptUnprotectData.restype = wt.BOOL
    _kernel32_win.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32_win.LocalFree.restype = ctypes.c_void_p
    _shell32_win.SHChangeNotify.argtypes = [ctypes.c_long, wt.UINT, wt.LPCWSTR, ctypes.c_void_p]
    _shell32_win.SHChangeNotify.restype = None


def _dpapi_protect(plain: str) -> str:
    if not plain:
        return ""
    if os.name != "nt":
        return plain
    try:
        raw = plain.encode("utf-8")
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), buf)
        blob_out = _DATA_BLOB()
        if _crypt32_win.CryptProtectData(
            ctypes.byref(blob_in), "MyComputerToken", None, None, None, 0, ctypes.byref(blob_out)
        ):
            try:
                enc = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                return "dpapi:" + base64.b64encode(enc).decode("ascii")
            finally:
                if blob_out.pbData:
                    _kernel32_win.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
    except Exception as e:
        raise RuntimeError(f"DPAPI protect failed: {e}") from e
    raise RuntimeError("DPAPI CryptProtectData returned 0")


def _dpapi_unprotect(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith("dpapi:"):
        return stored
    if os.name != "nt":
        return ""
    try:
        raw = base64.b64decode(stored[6:])
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), buf)
        blob_out = _DATA_BLOB()
        if _crypt32_win.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            try:
                dec = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                return dec.decode("utf-8")
            finally:
                if blob_out.pbData:
                    _kernel32_win.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return ""
def _get_windows_desktop_dir() -> str:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as k:
                val, _ = winreg.QueryValueEx(k, "Desktop")
                expanded = os.path.expandvars(str(val))
                if expanded and os.path.isdir(expanded):
                    return expanded
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    fallback = os.path.join(os.path.expanduser("~"), "Desktop")
    return fallback if os.path.isdir(fallback) else RECEIVED_DIR


DESKTOP_DIR = _get_windows_desktop_dir()
CTRL_STREAM_PORT = 19813
CTRL_UDP_PORT = 19814
CTRL_TLS_STREAM_PORT = 19816


class AppState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.host: str = ""
        self.port: int = DEFAULT_HTTP_PORT
        self.token: str = ""
        self.device_name: str = ""
        self.online: bool = False
        self.auth_expired: bool = False
        self.latency_ms: Optional[float] = None
        self.battery: Optional[int] = None
        self.charging: bool = False
        self.auto_clipboard: bool = True
        self.clipboard_paused_until: float = 0.0
        self.auto_send_copied_files: bool = False
        self.auto_receive_phone_files: bool = True
        self.ctrl_mode: str = "usb"  # "usb" | "wifi"
        self.ctrl_transport: str = "offline"  # "usb_tcp" | "wifi_udp" | "offline"
        self._ctrl_state_lock = threading.Lock()
        self._udp_stop_event = threading.Event()
        self.phone_tls_port: int = 0
        self.phone_tls_ctrl_port: int = 0
        self.phone_tls_cert_sha256: str = ""
        self.phone_tls_locked: bool = False
        self._phone_tls_host: str = ""
        self._ctrl_sock: Optional[socket.socket] = None
        self._pair_gen: int = 0
        self._udp_nonce: str = ""
        self._udp_allowed_ip: str = ""
        self._udp_last_seq: int = 0
        self._udp_mac_mode: str = "auto"  # "auto" | "hmac256" | "sha256_legacy"
        self._sync_files_lock = threading.Lock()
        self._failed_file_retry: Dict[str, float] = {}
        self._clip_push_lock = threading.Lock()
        self._clip_push_pending: Optional[str] = None
        self._clip_push_running: bool = False
        self.known_phone_files: set[str] = set()
        self._known_phone_files_order: List[str] = []
        self.last_files_seq: int = 0
        self.last_phone_clip_seq: int = 0
        self._last_rediscover_ts: float = 0.0
        self.clip_history: List[Dict[str, Any]] = []
        self.logs: List[str] = []
        self._transfer_seq: int = 0
        self.transfers: List[Dict[str, Any]] = []
        self.load_config()
        self._load_known_phone_files()

        self.watcher = ClipboardWatcher(
            on_local_text=self._on_local_clipboard,
            on_local_files=self._on_local_files,
            interval=0.35,
        )
        self.watcher.start()
        self._poll_thread = threading.Thread(target=self._phone_poll_loop, daemon=True)
        self._poll_thread.start()
        self._pc_ctrl_thread = threading.Thread(target=self._pc_control_loop, daemon=True)
        self._pc_ctrl_thread.start()
        self._pc_udp_thread = threading.Thread(target=self._pc_udp_control_loop, daemon=True)
        self._pc_udp_thread.start()

    def log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        with self.lock:
            self.logs.insert(0, f"[{ts}] {msg}")
            self.logs = self.logs[:50]

    def start_transfer(
        self,
        filename: str,
        total_bytes: int,
        target: str = "手机",
        source: str = "manual",
    ) -> str:
        now_s = time.strftime("%H:%M:%S")
        with self.lock:
            self._transfer_seq += 1
            tid = f"tx_{int(time.time() * 1000)}_{self._transfer_seq}"
            rec: Dict[str, Any] = {
                "id": tid,
                "name": filename,
                "totalBytes": max(0, int(total_bytes)),
                "sentBytes": 0,
                "percent": 0,
                "phase": "buffering",
                "target": target or "手机",
                "source": source,
                "remoteVerified": False,
                "savedName": "",
                "error": "",
                "speedBps": 0,
                "elapsedMs": 0,
                "startedAt": now_s,
                "updatedAt": now_s,
                "_t0": time.perf_counter(),
                "_send_t0": 0.0,
            }
            self.transfers.insert(0, rec)
            self.transfers = self.transfers[:12]
            return tid

    def update_transfer(self, tid: str, **fields: Any) -> None:
        now_s = time.strftime("%H:%M:%S")
        now_p = time.perf_counter()
        with self.lock:
            for rec in self.transfers:
                if rec.get("id") != tid:
                    continue
                for k, v in fields.items():
                    rec[k] = v
                total = int(rec.get("totalBytes") or 0)
                sent = int(rec.get("sentBytes") or 0)
                if "percent" not in fields:
                    if total > 0:
                        rec["percent"] = max(0, min(100, int(round(sent * 100 / total))))
                    elif rec.get("phase") == "success":
                        rec["percent"] = 100
                t0 = float(rec.get("_t0") or now_p)
                rec["elapsedMs"] = max(0, int((now_p - t0) * 1000))
                send_t0 = float(rec.get("_send_t0") or 0.0)
                if send_t0 > 0 and sent > 0 and rec.get("phase") in ("sending", "verifying", "success"):
                    dt_send = max(0.05, now_p - send_t0)
                    rec["speedBps"] = int(sent / dt_send)
                rec["updatedAt"] = now_s
                break

    def get_transfers(self) -> List[Dict[str, Any]]:
        with self.lock:
            return [
                {k: v for k, v in rec.items() if not k.startswith("_")}
                for rec in self.transfers[:12]
            ]

    def add_clip_history(self, direction: str, text: str, device_name: str = "", device_type: str = "") -> None:
        orig_len = len(text)
        stored_text = text[:MAX_CLIP_HISTORY_CHARS] if orig_len > MAX_CLIP_HISTORY_CHARS else text
        preview = stored_text[:240] + ("…" if orig_len > 240 else "")
        if not device_type:
            if direction == "pc_to_phone":
                device_type = "pc"
            elif direction == "tablet_to_pc":
                device_type = "tablet"
            else:
                device_type = "phone"
        if not device_name:
            if device_type == "pc":
                device_name = "本机电脑"
            elif device_type == "tablet":
                device_name = "平板"
            else:
                device_name = self.device_name or "鸿蒙手机"
        item = {
            "id": f"{int(time.time() * 1000)}_{secrets.token_hex(2)}",
            "direction": direction,  # "pc_to_phone" | "phone_to_pc" | "tablet_to_pc"
            "deviceType": device_type,
            "deviceName": device_name,
            "text": stored_text,
            "preview": preview,
            "time": time.strftime("%H:%M:%S"),
            "length": orig_len,
            "truncated": orig_len > MAX_CLIP_HISTORY_CHARS,
        }
        with self.lock:
            if (
                self.clip_history
                and self.clip_history[0]["text"] == stored_text
                and self.clip_history[0]["direction"] == direction
                and self.clip_history[0].get("deviceName") == device_name
            ):
                self.clip_history[0]["time"] = item["time"]
                return
            self.clip_history.insert(0, item)
            self.clip_history = self.clip_history[:30]

    def load_config(self) -> None:
        src = CONFIG_FILE if os.path.exists(CONFIG_FILE) else LEGACY_CONFIG_FILE
        if not os.path.exists(src):
            return
        try:
            with open(src, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.host = str(cfg.get("host") or "").strip()
            self.port = int(cfg.get("port", DEFAULT_HTTP_PORT))
            tok_enc = str(cfg.get("token_dpapi", ""))
            self.token = _dpapi_unprotect(tok_enc) if tok_enc else str(cfg.get("token", ""))
            self.device_name = str(cfg.get("device_name", ""))
            self.auto_clipboard = bool(cfg.get("auto_clipboard", True))
            self.auto_send_copied_files = bool(cfg.get("auto_send_copied_files", False))
            self.auto_receive_phone_files = bool(cfg.get("auto_receive_phone_files", True))
            from phone_tls_state import load_phone_tls_fields, normalize_tls_port
            self.phone_tls_port, self.phone_tls_cert_sha256, self.phone_tls_locked, self._phone_tls_host = load_phone_tls_fields(cfg)
            self.phone_tls_ctrl_port = normalize_tls_port(cfg.get("phone_tls_ctrl_port", 0)) if self.phone_tls_locked else 0
            cm = str(cfg.get("ctrl_mode", "usb")).lower()
            self.ctrl_mode = cm if cm in ("usb", "wifi") else "usb"
            # Seamless migration: encrypt legacy plaintext token into %LOCALAPPDATA%\MyComputer\config.json
            if src == LEGACY_CONFIG_FILE or ("token" in cfg and cfg.get("token")):
                self.save_config()
                if os.path.exists(LEGACY_CONFIG_FILE):
                    try:
                        with open(LEGACY_CONFIG_FILE, "r", encoding="utf-8") as lf:
                            lcfg = json.load(lf)
                        if isinstance(lcfg, dict) and lcfg.get("token"):
                            lcfg.pop("token", None)
                            tmp_legacy = f"{LEGACY_CONFIG_FILE}.{os.getpid()}.tmp"
                            with open(tmp_legacy, "w", encoding="utf-8") as lf:
                                json.dump(lcfg, lf, ensure_ascii=False, indent=2)
                            os.replace(tmp_legacy, LEGACY_CONFIG_FILE)
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def build_config_dict(self) -> dict[str, Any]:
        tok_enc = _dpapi_protect(self.token) if self.token else ""
        cfg = {
            "host": self.host,
            "port": self.port,
            "token_dpapi": tok_enc,
            "device_name": self.device_name,
            "auto_clipboard": self.auto_clipboard,
            "auto_send_copied_files": self.auto_send_copied_files,
            "auto_receive_phone_files": self.auto_receive_phone_files,
            "ctrl_mode": self.ctrl_mode,
        }
        from phone_tls_state import dump_phone_tls_fields
        cfg.update(dump_phone_tls_fields(self.phone_tls_port, self.phone_tls_cert_sha256, self.phone_tls_locked, self._phone_tls_host))
        cfg["phone_tls_ctrl_port"] = int(self.phone_tls_ctrl_port) if self.phone_tls_locked and self.phone_tls_ctrl_port > 0 else 0
        return cfg

    def write_config_dict(self, cfg: dict[str, Any]) -> None:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp_path = f"{CONFIG_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CONFIG_FILE)

    def save_config(self) -> None:
        self.write_config_dict(self.build_config_dict())

    def _load_known_phone_files(self) -> None:
        try:
            if os.path.exists(SYNCED_FILES_STATE):
                with open(SYNCED_FILES_STATE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    clean = [str(x) for x in data if isinstance(x, str)][-500:]
                    self._known_phone_files_order = clean
                    self.known_phone_files = set(clean)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _clear_known_phone_files_locked(self) -> None:
        self.known_phone_files.clear()
        self._known_phone_files_order.clear()

    def _record_known_phone_file(self, key: str) -> None:
        if not key:
            return
        with self.lock:
            if key not in self.known_phone_files:
                self.known_phone_files.add(key)
                self._known_phone_files_order.append(key)
                if len(self._known_phone_files_order) > 500:
                    overflow = self._known_phone_files_order[:-500]
                    self._known_phone_files_order = self._known_phone_files_order[-500:]
                    for old_k in overflow:
                        self.known_phone_files.discard(old_k)
            snapshot = list(self._known_phone_files_order)
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            tmp = f"{SYNCED_FILES_STATE}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False)
            os.replace(tmp, SYNCED_FILES_STATE)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _apply_phone_tls_locked(
        self, host: str, tls_port: int, cert_sha256: str, *, allow_host_change: bool = False, tls_ctrl_port: int = 0
    ) -> None:
        from phone_tls_state import check_or_lock_phone_tls, normalize_tls_port
        cur_host = self._phone_tls_host.strip() if (not allow_host_change or self._phone_tls_host.strip() == host.strip()) else ""
        self.phone_tls_port, self.phone_tls_cert_sha256, self.phone_tls_locked, self._phone_tls_host = check_or_lock_phone_tls(
            cur_host, self.phone_tls_port, self.phone_tls_cert_sha256, self.phone_tls_locked, host, tls_port, cert_sha256
        )
        norm_ctrl = normalize_tls_port(tls_ctrl_port)
        self.phone_tls_ctrl_port = norm_ctrl if norm_ctrl > 0 else (self.phone_tls_ctrl_port or CTRL_TLS_STREAM_PORT)

    def _update_phone_tls(self, host: str, tls_port: int, cert_sha256: str) -> None:
        with self.lock:
            if self.host.strip() != host.strip():
                return
            self._apply_phone_tls_locked(host.strip(), tls_port, cert_sha256)
            try:
                self.save_config()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _reset_phone_tls_locked(self) -> bool:
        had_tls = bool(self.phone_tls_locked or self.phone_tls_port or self.phone_tls_ctrl_port or self.phone_tls_cert_sha256 or self._phone_tls_host)
        self.phone_tls_port, self.phone_tls_ctrl_port, self.phone_tls_cert_sha256, self.phone_tls_locked, self._phone_tls_host = 0, 0, "", False, ""
        return had_tls

    def reset_phone_tls(self, save: bool = False) -> None:
        with self.lock:
            had_tls = self._reset_phone_tls_locked()
            if save and had_tls:
                self.save_config()

    def shutdown(self) -> None:
        self._udp_stop_event.set()
        self.close_ctrl_connection()

    def client(self) -> Optional[PivotLinkClient]:
        with self.lock:
            host = self.host.strip()
            if not host:
                return None
            port = self.port
            token = self.token
            if self._phone_tls_host.strip() and self._phone_tls_host.strip() != host:
                self._reset_phone_tls_locked()
            tls_port, tls_ctrl_port, tls_fp, tls_req = self.phone_tls_port, self.phone_tls_ctrl_port, self.phone_tls_cert_sha256, self.phone_tls_locked
        return PivotLinkClient(
            host, port, token, tls_port=tls_port, tls_cert_sha256=tls_fp,
            require_tls=tls_req, on_tls_info=lambda p, fp, h=host: self._update_phone_tls(h, p, fp), tls_ctrl_port=tls_ctrl_port,
        )

    def is_clipboard_paused(self) -> bool:
        with self.lock:
            if self.clipboard_paused_until <= 0.0:
                return False
            if time.time() >= self.clipboard_paused_until:
                self.clipboard_paused_until = 0.0
                return False
            return True

    def clipboard_pause_remaining(self) -> int:
        with self.lock:
            rem = self.clipboard_paused_until - time.time()
            if rem <= 0:
                self.clipboard_paused_until = 0.0
                return 0
            return int(rem + 0.999)

    def set_clipboard_pause(self, minutes: float) -> int:
        with self.lock:
            if minutes <= 0:
                self.clipboard_paused_until = 0.0
                self.log("剪贴板同步已恢复")
                return 0
            clamped = min(float(minutes), 120.0)
            self.clipboard_paused_until = time.time() + clamped * 60.0
            rem = int(clamped * 60.0 + 0.5)
            self.log(f"剪贴板自动同步已隐私暂停 {int(clamped)} 分钟")
            return rem

    def _on_local_clipboard(self, text: str) -> None:
        if not self.auto_clipboard or self.is_clipboard_paused():
            return
        cli = self.client()
        bt_ready = bool(BT_SERVER and BT_SERVER.authenticated_client_count() > 0)
        if (not cli or not cli.token) and not bt_ready:
            return
        with self._clip_push_lock:
            self._clip_push_pending = text
            if self._clip_push_running:
                return
            self._clip_push_running = True

        def _drain_clip() -> None:
            while True:
                with self._clip_push_lock:
                    cur = self._clip_push_pending
                    self._clip_push_pending = None
                    if cur is None:
                        self._clip_push_running = False
                        return
                if not self.auto_clipboard or self.is_clipboard_paused():
                    continue
                lan_ok = False
                c = self.client()
                if c and c.token:
                    try:
                        res = c.push_clipboard(cur)
                        if res.get("ok"):
                            lan_ok = True
                            self.add_clip_history("pc_to_phone", cur)
                            self.log(f"电脑 Ctrl+C 已自动同步到手机 ({len(cur)} 字)")
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                if BT_SERVER and BT_SERVER.authenticated_client_count() > 0:
                    bt_sent = BT_SERVER.broadcast_clipboard(cur)
                    if bt_sent > 0 and not lan_ok:
                        self.add_clip_history("pc_to_bt", cur, device_name="蓝牙设备", device_type="bluetooth")
                        self.log(f"电脑 Ctrl+C 已通过蓝牙同步到设备 ({len(cur)} 字)")

        threading.Thread(target=_drain_clip, name="ClipPushWorker", daemon=True).start()

    def _on_local_files(self, paths: List[str]) -> None:
        if not self.auto_send_copied_files:
            return
        cli = self.client()
        if not cli or not cli.token:
            return
        batch = list(paths)

        def _upload_batch() -> None:
            c = self.client()
            if not c or not c.token:
                return
            target_label = self.device_name or "手机"
            for p in batch:
                name = os.path.basename(p)
                tid = ""
                try:
                    size = os.path.getsize(p)
                    tid = self.start_transfer(name, size, target=target_label, source="auto_copy")
                    self.update_transfer(tid, phase="sending", sentBytes=0, _send_t0=time.perf_counter())
                    last_tick = [0.0]

                    def _on_prog(sent: int, total: int, _tid: str = tid, _lt: List[float] = last_tick) -> None:
                        now = time.perf_counter()
                        if sent >= total or (now - _lt[0]) >= 0.12:
                            _lt[0] = now
                            ph = "verifying" if (total > 0 and sent >= total) else "sending"
                            self.update_transfer(_tid, phase=ph, sentBytes=sent)

                    res = c.upload_file(p, remote_name=name, on_progress=_on_prog)
                    if res.get("ok") and res.get("_http_status") == 200:
                        saved = str(res.get("name") or name)
                        self.update_transfer(tid, phase="success", sentBytes=size, percent=100, remoteVerified=True, savedName=saved)
                        self.log(f"复制的文件已确认送达手机: {name} ({size / 1024:.1f} KB)")
                    else:
                        err = str(res.get("error") or f"手机未确认接收 (HTTP {res.get('_http_status', 0)})")
                        self.update_transfer(tid, phase="failed", remoteVerified=False, error=err)
                        self.log(f"自动传文件失败 ({name}): {err}")
                except Exception as e:
                    if tid:
                        self.update_transfer(tid, phase="failed", remoteVerified=False, error=str(e))
                    self.log(f"自动传文件失败 ({name}): {e}")

        threading.Thread(target=_upload_batch, name="FilePushWorker", daemon=True).start()

    def _phone_poll_loop(self) -> None:
        while True:
            time.sleep(1.2)
            cli = self.client()
            if not cli or not cli.token:
                with self.lock:
                    self.online = False
                    self.latency_ms = None
                continue
            try:
                t0 = time.perf_counter()
                res = cli.pull_clipboard()
                dt = round((time.perf_counter() - t0) * 1000, 1)
                if res.get("ok"):
                    with self.lock:
                        self.online = True
                        self.auth_expired = False
                        self.latency_ms = dt
                        if "battery" in res and isinstance(res["battery"], int) and res["battery"] >= 0:
                            self.battery = res["battery"]
                        if "charging" in res:
                            self.charging = bool(res["charging"])
                    if self.auto_clipboard and not self.is_clipboard_paused():
                        seq = int(res.get("seq", 0))
                        txt = str(res.get("text", ""))
                        if seq > self.last_phone_clip_seq and txt:
                            self.last_phone_clip_seq = seq
                            self.watcher.note_remote_text(txt)
                            if set_clipboard_text(txt):
                                self.watcher.update_win_seq()
                                self.add_clip_history("phone_to_pc", txt)
                                self.log(f"已接收手机剪贴板 ({len(txt)} 字)")
                    fseq = int(res.get("filesSeq", 0))
                    if self.auto_receive_phone_files and (fseq == 0 or fseq != self.last_files_seq):
                        self._sync_phone_files_now(cli, fseq)
                else:
                    with self.lock:
                        self.online = False
                        self.auth_expired = (res.get("_http_status") == 401)
                        self.latency_ms = None
            except Exception:
                with self.lock:
                    self.online = False
                    self.latency_ms = None
                # Auto-heal IP drift when switching Wi-Fi / hotspot (silent UDP rediscovery every 12s)
                now = time.time()
                if self.token and not self.auth_expired and (now - self._last_rediscover_ts) >= 12.0:
                    self._last_rediscover_ts = now
                    try:
                        found = discover_devices(timeout=1.0)
                        for dev in found:
                            new_ip = str(dev.get("ip", "")).strip()
                            new_port = int(dev.get("port", DEFAULT_HTTP_PORT))
                            dev_name = str(dev.get("device", ""))
                            if not new_ip or not _is_private_or_loopback_host(new_ip):
                                continue
                            with self.lock:
                                cur_host = self.host.strip()
                                cur_port = self.port
                                cur_dev = self.device_name
                                cur_tok = self.token
                                cur_gen = self._pair_gen
                                snap_tls_port = self.phone_tls_port if self.phone_tls_locked else 0
                                snap_tls_fp = self.phone_tls_cert_sha256 if self.phone_tls_locked else ""
                                snap_tls_locked = self.phone_tls_locked
                            if new_ip == cur_host and new_port == cur_port:
                                continue
                            if not cur_dev or not dev_name or dev_name != cur_dev or not cur_tok:
                                continue
                            # Roam safely: probe unauth /api/info first; never send token over raw HTTP when TLS is locked
                            roam_cli = PivotLinkClient(
                                new_ip,
                                new_port,
                                "",
                                tls_port=snap_tls_port,
                                tls_cert_sha256=snap_tls_fp,
                                require_tls=snap_tls_locked,
                            )
                            info_probe = roam_cli.get_info()
                            if not info_probe.get("ok"):
                                continue
                            if not roam_cli.tls_locked:
                                _mc_logger.warning(
                                    "roaming aborted: refusing to send token over plaintext HTTP to %s (%s)",
                                    dev_name,
                                    new_ip,
                                )
                                continue
                            roam_cli.token = cur_tok
                            probe = roam_cli.pull_clipboard()
                            if probe.get("ok"):
                                with self.lock:
                                    if self._pair_gen != cur_gen:
                                        continue
                                    if roam_cli.tls_locked:
                                        try:
                                            self._apply_phone_tls_locked(
                                                new_ip,
                                                roam_cli.tls_port,
                                                roam_cli.tls_cert_sha256,
                                                allow_host_change=True,
                                                tls_ctrl_port=roam_cli.tls_ctrl_port,
                                            )
                                        except ValueError as _exc:
                                            _mc_logger.warning("roaming TLS pin mismatch blocked: %s", _exc)
                                            continue
                                    self.host = new_ip
                                    self.port = new_port
                                    self.online = True
                                    self.auth_expired = False
                                    self.save_config()
                                self.log(f"检测到手机切换网络，已自动重连至 {new_ip}:{new_port}")
                                break
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _sync_phone_files_now(self, cli: Optional[PivotLinkClient] = None, fseq: int = 0) -> None:
        cli = cli or self.client()
        if not cli or not cli.token:
            return
        if not self._sync_files_lock.acquire(blocking=False):
            return
        try:
            fl = cli.list_files()
            if fl.get("ok"):
                all_ok = True
                now_mono = time.monotonic()
                for fitem in fl.get("files") or []:
                    direction = str(fitem.get("direction", ""))
                    if direction not in ("from_phone", "from_phone_desktop"):
                        continue
                    fname = str(fitem.get("name", ""))
                    fsize = _parse_int(fitem.get("size", 0), default=0, min_val=0)
                    key = f"{fname}:{fsize}:{fitem.get('mtime', 0)}"
                    legacy_key = f"{fname}:{fitem.get('mtime', 0)}"
                    with self.lock:
                        already_known = (key in self.known_phone_files) or (legacy_key in self.known_phone_files)
                    if not fname or already_known:
                        continue
                    retry_after = self._failed_file_retry.get(key, 0.0)
                    if retry_after > now_mono:
                        continue
                    diverted = False
                    if direction == "from_phone_desktop" and _is_dangerous_desktop_name(fname):
                        target_dir = RECEIVED_DIR
                        diverted = True
                    else:
                        target_dir = DESKTOP_DIR if direction == "from_phone_desktop" else RECEIVED_DIR
                    dest = _safe_unique_dest(target_dir, fname, reserve=True)
                    tmp_dest = dest + f".{int(time.time() * 1000)}.part"
                    expected_size = _parse_int(fitem.get("size", 0), default=0, min_val=0)
                    try:
                        dl = cli.download_file(fname, tmp_dest)
                        actual_size = os.path.getsize(tmp_dest) if os.path.isfile(tmp_dest) else -1
                        size_ok = expected_size <= 0 or actual_size == expected_size
                        if dl.get("ok") and os.path.isfile(tmp_dest) and size_ok:
                            os.replace(tmp_dest, dest)
                            self._record_known_phone_file(key)
                            self._failed_file_retry.pop(key, None)
                            if diverted:
                                self.log(f"安全拦截：可执行文件已转存至 received_files 而非桌面: {os.path.basename(dest)}")
                            elif direction == "from_phone_desktop":
                                if os.name == "nt":
                                    try:
                                        _shell32_win.SHChangeNotify(0x00001000, 0x0005, target_dir, None)
                                    except Exception as _exc:
                                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                                self.log(f"已直达电脑桌面: {os.path.basename(dest)}")
                            else:
                                self.log(f"自动接收手机文件: {os.path.basename(dest)}")
                        else:
                            all_ok = False
                            self._failed_file_retry[key] = now_mono + 60.0
                            if len(self._failed_file_retry) > 200:
                                self._failed_file_retry = {
                                    k: v for k, v in self._failed_file_retry.items() if v > now_mono
                                }
                            try:
                                if os.path.exists(tmp_dest):
                                    os.unlink(tmp_dest)
                            except OSError as _exc:
                                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                    finally:
                        _release_unique_dest(dest)
                if all_ok and fseq > 0:
                    self.last_files_seq = fseq
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        finally:
            self._sync_files_lock.release()

    def close_ctrl_connection(self) -> None:
        with self._ctrl_state_lock:
            self._udp_nonce = ""
            self._udp_allowed_ip = ""
            self._udp_last_seq = 0
            self._udp_mac_mode = "auto"
            self.ctrl_transport = "offline"
            sock = self._ctrl_sock
            self._ctrl_sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            try:
                sock.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        release_all_inputs()

    def set_ctrl_mode(self, mode: str) -> None:
        m = "wifi" if str(mode).lower() == "wifi" else "usb"
        self.ctrl_mode = m
        self.save_config()
        self.close_ctrl_connection()
        self.log(f"触控传输模式已切换为：{'无线 Wi-Fi (UDP 极速)' if m == 'wifi' else '有线 USB (优先)'}")

    @staticmethod
    def _compute_udp_hmac(tok: str, nonce: str, seq: int, cmd_str: str) -> str:
        msg = f"{nonce}:{seq}:{cmd_str}".encode("utf-8")
        return hmac.new(tok.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]

    @staticmethod
    def _compute_udp_legacy_mac(tok: str, nonce: str, seq: int, cmd_str: str) -> str:
        return hashlib.sha256(f"{tok}:{nonce}:{seq}:{cmd_str}".encode("utf-8")).hexdigest()[:16]

    @classmethod
    def _verify_udp_mac(
        cls,
        tok: str,
        nonce: str,
        seq: int,
        cmd_str: str,
        mac: str,
        mac_mode: str = "auto",
    ) -> Tuple[bool, str]:
        if not tok or not nonce or not mac:
            return (False, "")
        mac_l = mac.strip().lower()
        if mac_mode in ("auto", "hmac256") and len(mac_l) == 32:
            expected_hmac = cls._compute_udp_hmac(tok, nonce, seq, cmd_str)
            if hmac.compare_digest(mac_l, expected_hmac):
                return (True, "hmac256")
        if mac_mode in ("auto", "sha256_legacy") and len(mac_l) == 16:
            expected_legacy = cls._compute_udp_legacy_mac(tok, nonce, seq, cmd_str)
            if hmac.compare_digest(mac_l, expected_legacy):
                return (True, "sha256_legacy")
        return (False, "")

    def _pc_udp_control_loop(self) -> None:
        """Ultra-low-latency fire-and-forget UDP receiver (port 19814) for wireless touchpad moves & scrolls."""
        while not self._udp_stop_event.is_set():
            usock: Optional[socket.socket] = None
            try:
                usock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                usock.settimeout(1.0)
                try:
                    usock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                usock.bind(("0.0.0.0", CTRL_UDP_PORT))
                while not self._udp_stop_event.is_set():
                    try:
                        data, addr = usock.recvfrom(512)
                    except socket.timeout:
                        continue
                    with self._ctrl_state_lock:
                        tok = self.token
                        nonce = self._udp_nonce
                        allowed_ip = self._udp_allowed_ip
                        transport = self.ctrl_transport
                        mac_mode = self._udp_mac_mode
                    if not tok or not nonce or not allowed_ip or transport not in ("wifi_tcp", "wifi_udp"):
                        continue
                    if addr[0] != allowed_ip or len(data) < 12:
                        continue
                    try:
                        text = data.decode("utf-8", errors="ignore").strip()
                        parts = text.split(" ")
                        if len(parts) < 4:
                            continue
                        seq = int(parts[0])
                        mac = parts[1]
                        cmd_str = " ".join(parts[2:])
                        mac_ok, matched_mode = self._verify_udp_mac(tok, nonce, seq, cmd_str, mac, mac_mode)
                        if not mac_ok:
                            continue
                        op = parts[2]
                        if op == "P" and seq == 0:
                            if len(parts) >= 4 and hmac.compare_digest(parts[3], nonce):
                                with self._ctrl_state_lock:
                                    if self._udp_nonce != nonce:
                                        continue
                                    # Lock negotiated MAC mode monotonically inside lock to prevent downgrade
                                    if self._udp_mac_mode == "hmac256" and matched_mode != "hmac256":
                                        continue
                                    self._udp_mac_mode = matched_mode
                                    cs = self._ctrl_sock
                                if cs is not None:
                                    try:
                                        cs.sendall(f"UDP_OK {nonce}\n".encode("utf-8"))
                                        with self._ctrl_state_lock:
                                            if self._udp_nonce == nonce and self._ctrl_sock is cs:
                                                self.ctrl_transport = "wifi_udp"
                                    except Exception as _exc:
                                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                        else:
                            with self._ctrl_state_lock:
                                if self._udp_nonce != nonce or seq <= self._udp_last_seq:
                                    continue
                                if self._udp_mac_mode == "hmac256" and matched_mode != "hmac256":
                                    continue
                                if self._udp_mac_mode == "auto":
                                    self._udp_mac_mode = matched_mode
                                self._udp_last_seq = seq
                            if op == "M" and len(parts) >= 5:
                                execute_pc_command({"type": "move", "dx": int(parts[3]), "dy": int(parts[4])})
                            elif op == "S" and len(parts) >= 4:
                                execute_pc_command({"type": "scroll", "delta": int(parts[3])})
                            elif op == "H" and len(parts) >= 4:
                                execute_pc_command({"type": "hscroll", "delta": int(parts[3])})
                            elif op == "Z" and len(parts) >= 4:
                                execute_pc_command({"type": "zoom", "delta": int(parts[3])})
                    except (ValueError, TypeError):
                        continue
            except Exception:
                time.sleep(1.0)
            finally:
                if usock is not None:
                    try:
                        usock.close()
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _pc_control_loop(self) -> None:
        """Ultra-low-latency persistent TCP_NODELAY NDJSON stream (TLS 19816 when locked, else 19813) + Wi-Fi UDP 19814 fast-path."""
        import subprocess
        from lan_client import connect_pinned_tls_socket
        _fport_last = 0.0
        _fport_port = 0
        while not self._udp_stop_event.is_set():
            cli = self.client()
            if not cli or not cli.token or not self.online:
                self.ctrl_transport = "offline"
                self._udp_stop_event.wait(0.5)
                continue
            with self.lock:
                tls_locked = bool(self.phone_tls_locked)
                tls_fp = self.phone_tls_cert_sha256
                tls_ctrl_port = int(self.phone_tls_ctrl_port or CTRL_TLS_STREAM_PORT)
            if tls_locked and not tls_fp:
                # Fail closed: TLS is locked but fingerprint is missing; never downgrade to plaintext 19813
                self.ctrl_transport = "offline"
                self._udp_stop_event.wait(0.6)
                continue
            use_tls = bool(tls_locked and tls_fp)
            ctrl_port = tls_ctrl_port if use_tls else CTRL_STREAM_PORT
            mode = self.ctrl_mode
            targets_to_try: List[tuple[str, bool]] = []
            if mode == "usb":
                try:
                    hdc_path = GEEK.hdc_path
                    usb_targets = [t for t in GEEK.list_targets() if ":" not in t]
                    usb_t = usb_targets[0] if usb_targets else None
                    if hdc_path and usb_t:
                        now = time.time()
                        if (now - _fport_last > 15.0) or (_fport_port != ctrl_port):
                            subprocess.run(
                                [hdc_path, "-t", usb_t, "fport", f"tcp:{ctrl_port}", f"tcp:{ctrl_port}"],
                                capture_output=True,
                                timeout=3,
                                creationflags=0x08000000 if os.name == "nt" else 0,
                            )
                            _fport_last = now
                            _fport_port = ctrl_port
                        targets_to_try.append(("127.0.0.1", True))
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            targets_to_try.append((cli.host, False))

            sock: Optional[socket.socket] = None
            rfile = None
            using_usb = False
            conn_gen = self._pair_gen
            conn_nonce = ""
            try:
                for connect_host, is_usb in targets_to_try:
                    s: Optional[socket.socket] = None
                    rf = None
                    try:
                        if use_tls:
                            s = connect_pinned_tls_socket(connect_host, ctrl_port, tls_fp, timeout=2.0)
                        else:
                            s = socket.create_connection((connect_host, ctrl_port), timeout=2.0)
                            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        # Keep 2.0s timeout during AUTH handshake so stalled peers never hang the thread
                        s.settimeout(2.0)
                        if is_usb:
                            conn_nonce = ""
                            auth_line = f"AUTH {cli.token} UDP=OFF\n"
                        else:
                            local_ip = s.getsockname()[0]
                            conn_nonce = secrets.token_hex(8)
                            auth_line = f"AUTH {cli.token} UDP={local_ip}:{CTRL_UDP_PORT} NONCE={conn_nonce} MAC=hmac256\n"
                        s.sendall(auth_line.encode("utf-8"))
                        rf = s.makefile("r", encoding="utf-8", errors="replace")
                        first = rf.readline().strip()
                        if first == "OK":
                            # Heartbeat timeout: phone sends {"type":"ping"} every 1s
                            s.settimeout(3.5)
                            sock = s
                            rfile = rf
                            using_usb = is_usb
                            break
                        rf.close()
                        s.close()
                        if is_usb:
                            _fport_last = 0.0
                    except Exception:
                        if rf is not None:
                            try:
                                rf.close()
                            except Exception as _exc:
                                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                        if s is not None:
                            try:
                                s.close()
                            except Exception as _exc:
                                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                        if is_usb:
                            _fport_last = 0.0
                if sock is None or rfile is None:
                    self.ctrl_transport = "offline"
                    time.sleep(0.6)
                    continue
                if self._pair_gen != conn_gen or not self.token:
                    sock.close()
                    continue
                with self._ctrl_state_lock:
                    self._ctrl_sock = sock
                    if using_usb:
                        self._udp_nonce = ""
                        self._udp_allowed_ip = ""
                        self._udp_last_seq = 0
                        self._udp_mac_mode = "auto"
                        self.ctrl_transport = "usb_tcp"
                    else:
                        self._udp_nonce = conn_nonce
                        self._udp_allowed_ip = cli.host
                        self._udp_last_seq = 0
                        self._udp_mac_mode = "auto"
                        self.ctrl_transport = "wifi_tcp"
                while True:
                    if self._pair_gen != conn_gen or not self.token:
                        break
                    try:
                        line = rfile.readline()
                    except socket.timeout:
                        # Half-open link detected: break to finally so all inputs release immediately
                        break
                    if not line:
                        break
                    s_line = line.strip()
                    if not s_line:
                        continue
                    try:
                        cmd = json.loads(s_line)
                        ctype = cmd.get("type")
                        if ctype == "ping":
                            # Live TCP heartbeat: keep held drag alive while link is healthy
                            execute_pc_command({"type": "heartbeat"})
                            continue
                        elif ctype == "files_changed":
                            threading.Thread(target=self._sync_phone_files_now, daemon=True).start()
                        else:
                            execute_pc_command(cmd)
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            except Exception:
                time.sleep(0.3)
            finally:
                release_all_inputs()
                with self._ctrl_state_lock:
                    if self._ctrl_sock is sock:
                        self._ctrl_sock = None
                        self._udp_nonce = ""
                        self._udp_allowed_ip = ""
                        self._udp_last_seq = 0
                        self._udp_mac_mode = "auto"
                        self.ctrl_transport = "offline"
                if rfile is not None:
                    try:
                        rfile.close()
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                if sock is not None:
                    try:
                        sock.close()
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


STATE = AppState()
GEEK = GeekBridge(SYNCED_PHOTOS_DIR)
KVM = PcToPhoneInputShare(
    get_hdc_and_target=lambda: (GEEK.hdc_path, GEEK.active_target()),
    on_log=STATE.log,
)
KVM.start()
BT_SERVER: Optional[BluetoothSppServer] = None

def _get_cached_index_html(accept_encoding: str) -> Tuple[bytes, bool]:
    data, is_gz, _nonce = render_index_html(UI_FILE, LOCAL_TOKEN, accept_encoding)
    return data, is_gz


def _revoke_harmony_session(did: str = "") -> bool:
    """Clear active HarmonyOS pairing token & control channel when revoked from PC/peer list."""
    with STATE.lock:
        had_session = bool(STATE.token)
        if not had_session and did not in ("", "harmony_paired") and not did.startswith("harmony:"):
            return False
        STATE._pair_gen += 1
        STATE.token = ""
        STATE.online = False
        STATE.auth_expired = True if had_session else False
        STATE.latency_ms = None
        STATE.last_phone_clip_seq = 0
        STATE.last_files_seq = 0
        STATE._clear_known_phone_files_locked()
        STATE.battery = None
        STATE.charging = False
        STATE.close_ctrl_connection()
        had_tls = STATE._reset_phone_tls_locked()
        if had_session or had_tls:
            STATE.save_config()
    return had_session


class PivotLinkHandler(http.server.BaseHTTPRequestHandler):
    def setup(self) -> None:
        super().setup()
        try:
            self.connection.settimeout(30.0)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _is_valid_host_and_origin(self) -> bool:
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if not host_hdr:
            return False
        host_only = host_hdr.split(":")[0]
        if host_only not in ("127.0.0.1", "localhost"):
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin:
            p = urllib.parse.urlparse(origin)
            if p.scheme != "http" or (p.hostname or "").lower() not in ("127.0.0.1", "localhost"):
                return False
            expected_port = getattr(getattr(self, "server", None), "server_port", None) or LOCAL_PORT
            origin_port = p.port if p.port is not None else (443 if p.scheme == "https" else 80)
            if origin_port != expected_port:
                return False
        return True

    def _is_authorized(self, qs: Dict[str, List[str]]) -> bool:
        tok = (self.headers.get("X-Local-Token") or "").strip()
        if not tok:
            tok = ((qs.get("lt") or [""])[0]).strip()
        return bool(tok) and hmac.compare_digest(tok, LOCAL_TOKEN)

    def _send_json(self, status: int, data: Dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self, max_bytes: int = 2 * 1024 * 1024) -> Optional[Dict[str, Any]]:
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

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not self._is_valid_host_and_origin():
            self._send_json(403, {"ok": False, "error": "forbidden host or origin"})
            return

        if path == "/icon.png":
            icon_file = os.path.join(os.path.dirname(UI_FILE), "icon.png")
            if os.path.isfile(icon_file):
                with open(icon_file, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
                return

        if path == "/favicon.ico":
            ico_file = os.path.join(os.path.dirname(os.path.dirname(UI_FILE)), "MyComputer.ico")
            if os.path.isfile(ico_file):
                with open(ico_file, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/x-icon")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
                return

        if path in ("/", "/index.html"):
            data, is_gz, csp_nonce = render_index_html(UI_FILE, LOCAL_TOKEN, self.headers.get("Accept-Encoding", ""))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Vary", "Accept-Encoding")
            if is_gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", build_console_csp(csp_nonce))
            self.end_headers()
            self.wfile.write(data)
            return

        if not self._is_authorized(qs):
            self._send_json(403, {"ok": False, "code": "local_token_rotated", "error": "unauthorized local request"})
            return

        if path == "/api/clipboard/item":
            item_id = (qs.get("id") or [""])[0].strip()
            with STATE.lock:
                found = next((x for x in STATE.clip_history if x.get("id") == item_id), None)
            if not found:
                self._send_json(404, {"ok": False, "error": "clipboard item not found"})
            else:
                self._send_json(200, {"ok": True, "id": found["id"], "text": found["text"], "length": found["length"]})
            return

        if path == "/api/qr.svg":
            raw_data = (qs.get("data") or [""])[0].strip()
            if not raw_data or len(raw_data.encode("utf-8")) > 134:
                self._send_json(400, {"ok": False, "error": "invalid qr payload"})
                return
            try:
                from qr_svg import render_qr_svg
                svg = render_qr_svg(raw_data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(svg)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(svg)
            except Exception as e:
                STATE.log(f"qr_failed: {e}")
                self._send_json(500, {"ok": False, "error": "qr_failed"})
            return

        if path == "/api/state":
            tablet_pin = ""
            tablet_url = ""
            tablet_https_url = ""
            tablet_https_port = 19802
            tls_enabled = False
            tls_fingerprint = ""
            tablet_peers = []
            try:
                import tablet_server as _ts
                lan_ip = _ts.detect_pc_lan_ip()
                tablet_pin = _ts.TABLET_PEERS.pin
                tablet_url = f"http://{lan_ip}:{_ts.TABLET_PORT}"
                tablet_https_port = getattr(_ts, "TABLET_HTTPS_PORT", 19802)
                tls_enabled = bool(getattr(_ts, "TLS_ENABLED", False))
                tls_fingerprint = str(getattr(_ts, "TLS_FINGERPRINT", ""))
                if tls_enabled:
                    tablet_https_url = f"https://{lan_ip}:{tablet_https_port}"
                tablet_peers = _ts.TABLET_PEERS.list_public()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            net_prof = _detect_network_profile()
            with STATE.lock:
                clip_previews = [
                    {
                        "id": x.get("id", ""),
                        "direction": x.get("direction", ""),
                        "deviceType": x.get("deviceType", "pc" if x.get("direction") == "pc_to_phone" else "phone"),
                        "deviceName": x.get("deviceName", "本机电脑" if x.get("direction") == "pc_to_phone" else (STATE.device_name or "鸿蒙手机")),
                        "preview": x.get("preview") if "preview" in x else (str(x.get("text", ""))[:240]),
                        "time": x.get("time", ""),
                        "length": x.get("length", len(str(x.get("text", "")))),
                    }
                    for x in STATE.clip_history[:30]
                ]
                state_payload = {
                    "ok": True,
                    "version": APP_VERSION,
                    "networkProfile": net_prof,
                    "firewallWarn": (os.name == "nt") and (net_prof not in ("Allowed", "Unknown")),
                    "apkAvailable": bool(_resolve_apk_path()),
                    "host": STATE.host,
                    "port": STATE.port,
                    "paired": bool(STATE.host and STATE.token),
                    "online": STATE.online,
                    "authExpired": STATE.auth_expired,
                    "latencyMs": STATE.latency_ms,
                    "tlsLocked": bool(STATE.phone_tls_locked),
                    "battery": STATE.battery,
                    "charging": STATE.charging,
                    "deviceName": STATE.device_name,
                    "autoClipboard": STATE.auto_clipboard,
                    "clipboardPaused": STATE.is_clipboard_paused(),
                    "clipboardPausedRemainingSec": STATE.clipboard_pause_remaining(),
                    "autoSendCopiedFiles": STATE.auto_send_copied_files,
                    "autoReceivePhoneFiles": STATE.auto_receive_phone_files,
                    "ctrlMode": STATE.ctrl_mode,
                    "ctrlTransport": (
                        "bluetooth"
                        if (STATE.ctrl_transport == "offline" and BT_SERVER and BT_SERVER.authenticated_client_count() > 0)
                        else STATE.ctrl_transport
                    ),
                    "clipHistory": clip_previews,
                    "receivedDir": RECEIVED_DIR,
                    "desktopDir": DESKTOP_DIR,
                    "syncedPhotosDir": SYNCED_PHOTOS_DIR,
                    "kvmActive": KVM.active,
                    "kvmEdgeEnabled": KVM.edge_enabled,
                    "kvmStatus": KVM.status_info(),
                    "tabletPin": tablet_pin,
                    "tabletUrl": tablet_url,
                    "tabletHttpsUrl": tablet_https_url,
                    "tabletHttpsPort": tablet_https_port,
                    "tlsEnabled": tls_enabled,
                    "tlsFingerprint": tls_fingerprint,
                    "btStatus": BT_SERVER.status() if BT_SERVER else {"ok": True, "supported": False, "running": False},
                    "tabletPeerCount": len(tablet_peers),
                    "connectedTablets": tablet_peers,
                    "bgTheme": load_bg_theme(),
                    "transfers": STATE.get_transfers(),
                    "logs": list(STATE.logs[:25]),
                }
            self._send_json(200, state_payload)
            return

        if path == "/api/bg-theme":
            self._send_json(200, {"ok": True, "theme": load_bg_theme(), "presets": BG_PRESETS})
            return

        if path == "/api/vdd/status":
            from vdd_manager import get_vdd_status
            self._send_json(200, get_vdd_status())
            return

        if path == "/api/usb/status":
            self._send_json(200, get_usb_status())
            return

        if path == "/api/bt/status":
            self._send_json(200, BT_SERVER.status() if BT_SERVER else {"ok": True, "supported": False, "running": False})
            return

        if path == "/api/discover":
            devices = discover_devices(timeout=1.2)
            STATE.log(f"局域网扫描完成，发现 {len(devices)} 台设备")
            self._send_json(200, {"ok": True, "devices": devices})
            return

        if path == "/api/files":
            merged = []
            phone_err = ""
            phone_label = STATE.device_name or "鸿蒙手机"
            cli = STATE.client()
            if cli and cli.token:
                try:
                    res = cli.list_files()
                    if res.get("ok"):
                        for f in (res.get("files") or []):
                            item = dict(f)
                            d_dir = str(item.get("direction", ""))
                            if d_dir in ("from_phone", "from_phone_desktop"):
                                item["sourceType"] = "phone"
                                item["sourceDevice"] = phone_label
                            else:
                                item["sourceType"] = "pc_to_phone"
                                item["sourceDevice"] = f"电脑 → {phone_label}"
                            item["location"] = "phone"
                            merged.append(item)
                    else:
                        phone_err = str(res.get("error", ""))
                except Exception as e:
                    phone_err = str(e)
            try:
                import tablet_server as _ts
                src_map = _ts.load_file_sources()
            except Exception:
                src_map = {}
            try:
                if os.path.isdir(RECEIVED_DIR):
                    for fn in os.listdir(RECEIVED_DIR):
                        if fn.startswith(".") or fn.endswith(".part"):
                            continue
                        fp = os.path.join(RECEIVED_DIR, fn)
                        if not os.path.isfile(fp) or os.path.islink(fp):
                            continue
                        try:
                            st = os.stat(fp)
                        except OSError:
                            continue
                        meta = src_map.get(fn) if isinstance(src_map, dict) else None
                        if isinstance(meta, dict):
                            s_type = str(meta.get("deviceType") or "tablet")
                            s_dev = str(meta.get("deviceName") or "平板")
                        else:
                            s_type = "pc_received"
                            s_dev = "电脑接收目录"
                        merged.append({
                            "name": fn,
                            "size": st.st_size,
                            "mtime": int(st.st_mtime * 1000),
                            "direction": "from_tablet" if s_type == "tablet" else "received",
                            "sourceType": s_type,
                            "sourceDevice": s_dev,
                            "location": "pc_received",
                        })
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            merged.sort(key=lambda x: int(x.get("mtime") or 0), reverse=True)
            self._send_json(200, {"ok": True, "files": merged, "phoneError": phone_err})
            return

        if path == "/api/download":
            name = (qs.get("name") or [""])[0]
            cli = STATE.client()
            if not cli or not cli.token or not name:
                self._send_json(400, {"ok": False, "error": "缺少参数或未配对"})
                return
            dest = _safe_unique_dest(RECEIVED_DIR, name, reserve=True)
            tmp_dest = dest + f".{int(time.time() * 1000)}.part"
            try:
                res = cli.download_file(name, tmp_dest)
                if res.get("ok") and os.path.isfile(tmp_dest):
                    os.replace(tmp_dest, dest)
                    res["path"] = dest
                    res["copied"] = True
                    res["sourcePreserved"] = True
                    STATE.log(f"已复制到电脑（保留源文件）: {dest}")
                else:
                    try:
                        if os.path.exists(tmp_dest):
                            os.unlink(tmp_dest)
                    except OSError as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                self._send_json(200 if res.get("ok") else 502, res)
            except Exception as e:
                try:
                    if os.path.exists(tmp_dest):
                        os.unlink(tmp_dest)
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                STATE.log(f"download_failed: {e}")
                self._send_json(502, {"ok": False, "error": "download_failed"})
            finally:
                _release_unique_dest(dest)
            return

        if path == "/api/open_dir":
            try:
                if os.name == "nt":
                    os.startfile(RECEIVED_DIR)
                self._send_json(200, {"ok": True, "path": RECEIVED_DIR})
            except Exception as e:
                STATE.log(f"open_dir_failed: {e}")
                self._send_json(500, {"ok": False, "error": "open_dir_failed"})
            return

        if path == "/api/open_photos_dir":
            try:
                if os.name == "nt":
                    os.startfile(SYNCED_PHOTOS_DIR)
                self._send_json(200, {"ok": True, "path": SYNCED_PHOTOS_DIR})
            except Exception as e:
                STATE.log(f"open_dir_failed: {e}")
                self._send_json(500, {"ok": False, "error": "open_dir_failed"})
            return

        if path == "/api/geek/status":
            self._send_json(200, GEEK.status(fallback_ip=STATE.host))
            return

        if path == "/api/geek/photos":
            dev_key = (qs.get("deviceKey") or qs.get("device_key") or [""])[0].strip()
            self._send_json(200, {"ok": True, "photos": GEEK.list_local_photos(device_key=dev_key)})
            return

        if path == "/api/geek/photo_file":
            name = (qs.get("name") or [""])[0]
            thumb = (qs.get("thumb") or ["0"])[0] == "1"
            data, mime = GEEK.get_photo_bytes(name, thumb=thumb)
            if data is None:
                self._send_json(404, {"ok": False, "error": "photo not found"})
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/geek/screen":
            req_dev = (qs.get("device") or qs.get("deviceId") or qs.get("device_id") or [""])[0].strip()
            if req_dev:
                cur_b, cur_t = GEEK.active_device()
                cur_id = f"{cur_b}:{cur_t}" if cur_t else ""
                if req_dev != cur_id and req_dev != (cur_t or ""):
                    GEEK.select_device(req_dev)
            data, err = GEEK.capture_screen(max_width=640, quality=84)
            if data is None:
                self._send_json(502, {"ok": False, "error": err or "截屏失败"})
                return
            ctype = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Screen-Width", str(GEEK.screen_width))
            self.send_header("X-Screen-Height", str(GEEK.screen_height))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/geek/stream":
            req_dev = (qs.get("device") or qs.get("deviceId") or qs.get("device_id") or [""])[0].strip()
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            fail_streak = 0
            last_seq = 0
            try:
                while True:
                    data, last_seq, _err = GEEK.wait_next_frame(last_seq, timeout=4.0, device_id=req_dev)
                    if data is None:
                        fail_streak += 1
                        if fail_streak >= 4:
                            break
                        time.sleep(0.25)
                        continue
                    fail_streak = 0
                    ctype = b"image/png" if data.startswith(b"\x89PNG") else b"image/jpeg"
                    header = (
                        b"--frame\r\n"
                        b"Content-Type: " + ctype + b"\r\n"
                        + f"Content-Length: {len(data)}\r\n\r\n".encode("ascii")
                    )
                    self.wfile.write(header)
                    self.wfile.write(data)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError) as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            return

        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not self._is_valid_host_and_origin() or not self._is_authorized(qs):
            self._send_json(403, {"ok": False, "code": "local_token_rotated", "error": "unauthorized local request"})
            return

        if path != "/api/upload":
            ctype = (self.headers.get("Content-Type") or "").lower()
            clen, cl_err = parse_strict_content_length(self.headers, max_bytes=2 * 1024 * 1024, allow_empty=True)
            if cl_err is not None or clen is None:
                self.close_connection = True
                err_txt = "chunked encoding not supported" if cl_err == "chunked" else "invalid Content-Length"
                self._send_json(400, {"ok": False, "error": err_txt})
                return
            if clen > 0 and "application/json" not in ctype:
                self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
                return

        if path == "/api/pair":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json"})
                return
            host = str(body.get("host", "")).strip()
            try:
                port = int(body.get("port", DEFAULT_HTTP_PORT))
            except (ValueError, TypeError):
                self._send_json(400, {"ok": False, "error": "端口格式错误"})
                return
            pin = str(body.get("pin", "")).strip()
            if not host or not pin or not (1 <= port <= 65535) or not _is_private_or_loopback_host(host):
                self._send_json(400, {"ok": False, "error": "请输入有效的局域网 IP 和 6 位配对码"})
                return
            cli = PivotLinkClient(host, port)
            try:
                res = cli.pair(pin)
                if res.get("ok"):
                    if not cli.tls_locked:
                        try:
                            # Probe unauth /api/info without sending the newly issued session token over plaintext HTTP
                            probe_cli = PivotLinkClient(host, port, "")
                            probe_cli.get_info()
                            if probe_cli.tls_locked:
                                cli.tls_port = probe_cli.tls_port
                                cli.tls_cert_sha256 = probe_cli.tls_cert_sha256
                                cli.tls_locked = True
                        except Exception as _exc:
                            _mc_logger.warning(
                                "pair /api/info TLS probe failed (continuing without initial TLS lock): %s", _exc
                            )
                    with STATE.lock:
                        STATE._pair_gen += 1
                        STATE.close_ctrl_connection()
                        STATE._reset_phone_tls_locked()
                        STATE.host = host.strip()
                        STATE.port = port
                        STATE.token = cli.token
                        if cli.tls_locked:
                            STATE._apply_phone_tls_locked(host, cli.tls_port, cli.tls_cert_sha256, tls_ctrl_port=cli.tls_ctrl_port)
                        tls_locked_now = bool(STATE.phone_tls_locked)
                        STATE.device_name = str(res.get("device", host))
                        STATE.online = True
                        STATE.auth_expired = False
                        STATE.last_phone_clip_seq = 0
                        STATE.last_files_seq = 0
                        STATE._clear_known_phone_files_locked()
                        STATE.battery = None
                        STATE.charging = False
                        STATE.save_config()
                    STATE.log(f"已配对手机: {STATE.device_name} ({host}:{port})")
                    self._send_json(200, {"ok": True, "device": STATE.device_name, "tlsLocked": tls_locked_now})
                else:
                    self._send_json(403, res)
            except Exception as e:
                STATE.log(f"pair_failed: {e}")
                self._send_json(502, {"ok": False, "error": "pair_failed"})
            return

        if path == "/api/unpair":
            with STATE.lock:
                STATE._pair_gen += 1
                STATE._reset_phone_tls_locked()
                STATE.token = ""
                STATE.online = False
                STATE.auth_expired = False
                STATE.latency_ms = None
                STATE.last_phone_clip_seq = 0
                STATE.last_files_seq = 0
                STATE._clear_known_phone_files_locked()
                STATE.battery = None
                STATE.charging = False
                STATE.close_ctrl_connection()
                STATE.save_config()
            STATE.log("已断开当前设备配对")
            self._send_json(200, {"ok": True})
            return

        if path == "/api/tablet/revoke":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            did = str(body.get("id", "") or body.get("deviceId", "")).strip()
            if not did:
                self._send_json(400, {"ok": False, "error": "missing deviceId"})
                return
            try:
                from tablet_server import TABLET_PEERS, DEVICE_MANAGER, revoke_screen_tickets_for_peer
                ok_peer = TABLET_PEERS.revoke(did)
                dm_res = DEVICE_MANAGER.revoke_device(did)
                revoked_tickets = revoke_screen_tickets_for_peer(did)
                revoked_harmony = False
                if did.startswith("harmony:") or did == "harmony_paired":
                    revoked_harmony = _revoke_harmony_session(did)
                ok = bool(ok_peer or dm_res.get("ok") or revoked_harmony)
                if ok:
                    STATE.log(f"已从电脑端移除设备信任: {did}")
                self._send_json(
                    200 if ok else 404,
                    {"ok": ok, "deviceId": did, "revokedTickets": revoked_tickets},
                )
            except Exception as e:
                STATE.log(f"revoke_failed: {e}")
                self._send_json(500, {"ok": False, "error": "revoke_failed"})
            return

        if path == "/api/pin/rotate":
            try:
                from tablet_server import TABLET_PEERS
                new_pin = TABLET_PEERS.rotate_pin()
                self._send_json(200, {"ok": True, "pin": new_pin})
            except Exception as e:
                STATE.log(f"rotate_pin_failed: {e}")
                self._send_json(500, {"ok": False, "error": "rotate_pin_failed"})
            return

        if path == "/api/bg-theme":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            theme = save_bg_theme(body)
            STATE.log(f"已更新渐变背景主题 ({theme.get('preset', 'custom')})，三端同步生效")
            self._send_json(200, {"ok": True, "theme": theme, "presets": BG_PRESETS})
            return

        if path == "/api/vdd/action":
            from vdd_manager import (
                enable_extend_display,
                install_vdd_uac,
                restore_single_display,
                set_auto_restore,
            )
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            action = str(body.get("action", "")).strip().lower()
            if action == "install":
                res = install_vdd_uac()
            elif action == "enable":
                res = enable_extend_display()
            elif action == "disable":
                res = restore_single_display()
            elif action == "auto_restore":
                val = set_auto_restore(bool(body.get("enabled", True)))
                res = {"ok": True, "autoRestoreOnDisconnect": val}
            else:
                self._send_json(400, {"ok": False, "error": "unsupported vdd action"})
                return
            STATE.log(f"虚拟拓展屏操作 ({action}): {res.get('message') or res.get('error') or '完成'}")
            self._send_json(200, res)
            return

        if path == "/api/settings":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            with STATE.lock:
                if "autoClipboard" in body:
                    STATE.auto_clipboard = bool(body["autoClipboard"])
                    STATE.log(f"自动双向剪贴板已{'开启' if STATE.auto_clipboard else '关闭'}")
                if "autoSendCopiedFiles" in body:
                    STATE.auto_send_copied_files = bool(body["autoSendCopiedFiles"])
                    STATE.log(f"复制文件自动秒传已{'开启' if STATE.auto_send_copied_files else '关闭'}")
                if "autoReceivePhoneFiles" in body:
                    STATE.auto_receive_phone_files = bool(body["autoReceivePhoneFiles"])
                    STATE.log(f"自动接收手机文件已{'开启' if STATE.auto_receive_phone_files else '关闭'}")
                if "ctrlMode" in body:
                    STATE.set_ctrl_mode(str(body["ctrlMode"]))
                STATE.save_config()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/clipboard/pause":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            try:
                mins = float(body.get("minutes", 5))
            except (ValueError, TypeError):
                mins = 5.0
            rem = STATE.set_clipboard_pause(mins)
            self._send_json(200, {"ok": True, "paused": rem > 0, "remainingSec": rem})
            return

        if path == "/api/clipboard":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            text = str(body.get("text", ""))
            cli = STATE.client()
            if not cli or not cli.token:
                self._send_json(400, {"ok": False, "error": "请先配对手机"})
                return
            try:
                res = cli.push_clipboard(text)
                if res.get("ok"):
                    STATE.add_clip_history("pc_to_phone", text)
                    STATE.log(f"已推送到手机剪贴板 ({len(text)} 字)")
                self._send_json(200 if res.get("ok") else 502, res)
            except Exception as e:
                STATE.log(f"clipboard_push_failed: {e}")
                self._send_json(502, {"ok": False, "error": "clipboard_push_failed"})
            return

        if path == "/api/clipboard/copy_local":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            text = str(body.get("text", ""))
            STATE.watcher.note_remote_text(text)
            ok = set_clipboard_text(text)
            if ok:
                STATE.watcher.update_win_seq()
            self._send_json(200 if ok else 500, {"ok": ok})
            return

        if path == "/api/ring":
            body = self._read_json()
            if body is None or body.get("action") not in ("start", "stop"):
                self._send_json(400, {"ok": False, "error": "invalid ring request"})
                return
            action = str(body["action"])
            silent = bool(body.get("silent", False))
            try:
                duration = max(3, min(60, int(body.get("duration", 25))))
            except (TypeError, ValueError):
                duration = 25
            cli = STATE.client()
            if not cli or not cli.token:
                self._send_json(400, {"ok": False, "error": "请先配对手机"})
                return
            try:
                if action == "start":
                    target = GEEK.active_target()
                    if target:
                        # Bring My Computer to foreground so HarmonyOS MiscdeviceService allows vibration
                        GEEK._run(["-t", target, "shell", "aa start -a EntryAbility -b com.mycomputer.app"], timeout=4.0)
                        time.sleep(0.25)
                res = cli.ring(action=action, duration=duration, silent=silent)
                if action == "stop":
                    STATE.log("已停止手机响铃查找")
                elif silent:
                    STATE.log("已触发手机静音震动查找")
                else:
                    STATE.log("已触发手机声音 + 震动响铃查找")
                self._send_json(200 if res.get("ok") else 502, res)
            except Exception as e:
                STATE.log(f"ring_failed: {e}")
                self._send_json(502, {"ok": False, "error": "ring_failed"})
            return

        if path == "/api/files/delete":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            name = str(body.get("name", ""))
            location = str(body.get("location", "phone")).strip()
            if not name:
                self._send_json(400, {"ok": False, "error": "缺少参数"})
                return
            if location == "pc_received":
                safe = os.path.basename(name)
                full = os.path.join(RECEIVED_DIR, safe)
                base_real = os.path.realpath(RECEIVED_DIR)
                full_real = os.path.realpath(full)
                if not safe or safe.startswith(".") or not full_real.startswith(base_real + os.sep) or os.path.islink(full) or not os.path.isfile(full):
                    self._send_json(404, {"ok": False, "error": "本地文件不存在"})
                    return
                try:
                    os.remove(full)
                    STATE.log(f"已删除电脑接收目录文件: {safe}")
                    self._send_json(200, {"ok": True})
                except Exception as e:
                    STATE.log(f"delete_failed: {e}")
                    self._send_json(500, {"ok": False, "error": "delete_failed"})
                return
            cli = STATE.client()
            if not cli or not cli.token:
                self._send_json(400, {"ok": False, "error": "缺少参数或未配对"})
                return
            try:
                res = cli.delete_file(name)
                if res.get("ok"):
                    STATE.log(f"已删除手机端文件: {name}")
                self._send_json(200 if res.get("ok") else 502, res)
            except Exception as e:
                STATE.log(f"delete_failed: {e}")
                self._send_json(502, {"ok": False, "error": "delete_failed"})
            return

        if path == "/api/upload":
            cli = STATE.client()
            if not cli or not cli.token:
                self._send_json(400, {"ok": False, "error": "请先配对手机"})
                return
            length, cl_err = parse_strict_content_length(self.headers, max_bytes=5 * 1024 * 1024 * 1024, allow_empty=True)
            if cl_err is not None or length is None:
                self.close_connection = True
                err_txt = "chunked encoding not supported" if cl_err == "chunked" else "invalid Content-Length"
                self._send_json(400, {"ok": False, "error": err_txt})
                return
            raw_name = self.headers.get("X-Filename") or f"upload_{int(time.time())}.bin"
            filename = urllib.parse.unquote(raw_name)
            tid = STATE.start_transfer(filename, length, target=STATE.device_name or "手机", source="manual")
            tmp_fd, tmp_path = tempfile.mkstemp(prefix="pivotlink_")
            try:
                remaining = length
                received = 0
                last_buf_tick = 0.0
                with os.fdopen(tmp_fd, "wb") as f:
                    while remaining > 0:
                        chunk = self.rfile.read(min(262144, remaining))
                        if not chunk:
                            break
                        f.write(chunk)
                        remaining -= len(chunk)
                        received += len(chunk)
                        now_p = time.perf_counter()
                        if remaining == 0 or (now_p - last_buf_tick) >= 0.15:
                            last_buf_tick = now_p
                            STATE.update_transfer(tid, phase="buffering", sentBytes=received)
                if remaining != 0:
                    err_msg = f"本地上传中断 ({length - remaining}/{length})"
                    STATE.update_transfer(tid, phase="failed", remoteVerified=False, error=err_msg)
                    STATE.log(f"发送到手机失败: {filename} ({err_msg})")
                    self._send_json(400, {"ok": False, "error": err_msg, "transferId": tid, "remoteVerified": False})
                    return

                STATE.update_transfer(tid, phase="sending", sentBytes=0, percent=0, _send_t0=time.perf_counter())
                last_send_tick = [0.0]

                def _on_prog(sent: int, total: int) -> None:
                    now_p = time.perf_counter()
                    if sent >= total or (now_p - last_send_tick[0]) >= 0.12:
                        last_send_tick[0] = now_p
                        ph = "verifying" if (total > 0 and sent >= total) else "sending"
                        STATE.update_transfer(tid, phase=ph, sentBytes=sent)

                res = cli.upload_file(tmp_path, remote_name=filename, on_progress=_on_prog)
                verified = bool(res.get("ok")) and res.get("_http_status") == 200
                res["transferId"] = tid
                res["remoteVerified"] = verified
                if verified:
                    saved_name = str(res.get("name") or filename)
                    STATE.update_transfer(
                        tid,
                        phase="success",
                        sentBytes=length,
                        percent=100,
                        remoteVerified=True,
                        savedName=saved_name,
                    )
                    STATE.log(f"已发送并确认手机接收: {filename} ({length / 1024:.1f} KB)")
                    self._send_json(200, res)
                else:
                    err_msg = str(res.get("error") or f"手机未确认接收 (HTTP {res.get('_http_status', 0)})")
                    STATE.update_transfer(tid, phase="failed", remoteVerified=False, error=err_msg)
                    STATE.log(f"发送到手机失败: {filename} ({err_msg})")
                    self._send_json(502, res)
            except Exception as e:
                err_msg = str(e)
                STATE.update_transfer(tid, phase="failed", remoteVerified=False, error=err_msg)
                STATE.log(f"发送到手机失败: {filename} ({err_msg})")
                self._send_json(502, {"ok": False, "error": err_msg, "transferId": tid, "remoteVerified": False})
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            return

        if path == "/api/geek/sync_photos":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            limit = _parse_int(body.get("limit", 12), default=12, min_val=1, max_val=200)
            device_id = str(body.get("deviceId") or body.get("device_id") or "").strip()
            res = GEEK.sync_recent_photos(limit=limit, device_id=device_id, fallback_ip=STATE.host)
            if res.get("ok"):
                dev_lbl = res.get("deviceLabel") or res.get("target") or ""
                STATE.log(f"相册增量同步完成（{dev_lbl}）：新增 {res.get('syncedCount', 0)} 张，跳过 {res.get('skippedCount', 0)} 张")
            self._send_json(200 if res.get("ok") else 502, res)
            return

        if path == "/api/geek/select":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            device_id = str(
                body.get("deviceId")
                or body.get("device_id")
                or body.get("device")
                or body.get("id")
                or ""
            ).strip()
            res = GEEK.select_device(device_id)
            if res.get("ok"):
                STATE.log(f"极客反控设备已切换: {res.get('activeDeviceId')}")
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/geek/quality":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            mode = str(body.get("mode") or body.get("quality") or body.get("qualityMode") or "fast").strip().lower()
            res = GEEK.set_quality_mode(mode)
            STATE.log(f"投屏画质模式已切换: {'极速' if res.get('qualityMode') == 'fast' else '清晰'}")
            self._send_json(200, res)
            return

        if path == "/api/geek/wireless":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            ip = str(body.get("ip", "")).strip() or STATE.host
            port = _parse_int(body.get("port", 5555), default=5555, min_val=1, max_val=65535)
            pair_code = str(body.get("pairCode", "")).strip()
            if not ip:
                self._send_json(400, {"ok": False, "error": "请先输入手机 IP 或 IP:端口"})
                return
            res = GEEK.enable_wireless(ip, port, pair_code)
            if res.get("ok"):
                STATE.log(f"无线极客模式已连接: {res.get('addr')}")
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/geek/copy_photo":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json"})
                return
            rel = str(body.get("name", "")).replace("\\", "/").lstrip("/")
            base_real = os.path.realpath(SYNCED_PHOTOS_DIR)
            full = os.path.realpath(os.path.join(SYNCED_PHOTOS_DIR, rel)) if rel else ""
            ext = os.path.splitext(full)[1].lower()
            if not rel or not full.startswith(base_real + os.sep) or ext not in SAFE_PHOTO_EXTS or os.path.islink(full) or not os.path.isfile(full):
                self._send_json(404, {"ok": False, "error": "照片不存在或格式不支持"})
                return
            STATE.watcher.note_remote_files([full])
            ok = set_clipboard_files([full])
            if ok:
                STATE.watcher.update_win_seq()
                STATE.log(f"已复制照片到电脑剪贴板: {os.path.basename(full)}")
            self._send_json(200 if ok else 500, {"ok": ok})
            return

        if path == "/api/geek/open_photo":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json"})
                return
            rel = str(body.get("name", "")).replace("\\", "/").lstrip("/")
            base_real = os.path.realpath(SYNCED_PHOTOS_DIR)
            full = os.path.realpath(os.path.join(SYNCED_PHOTOS_DIR, rel)) if rel else ""
            ext = os.path.splitext(full)[1].lower()
            if not rel or not full.startswith(base_real + os.sep) or ext not in SAFE_PHOTO_EXTS or os.path.islink(full) or not os.path.isfile(full):
                self._send_json(404, {"ok": False, "error": "照片不存在或格式不支持"})
                return
            try:
                if os.name == "nt":
                    os.startfile(full)
                self._send_json(200, {"ok": True})
            except Exception as e:
                STATE.log(f"open_file_failed: {e}")
                self._send_json(500, {"ok": False, "error": "open_file_failed"})
            return

        if path == "/api/geek/kvm":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            if "targetMode" in body:
                KVM.set_target_mode(str(body["targetMode"]))
            if "edgeEnabled" in body:
                KVM.set_edge_enabled(bool(body["edgeEnabled"]))
            if "enable" in body:
                active = KVM.set_active(bool(body["enable"]))
            elif "edgeEnabled" not in body and "targetMode" not in body:
                active = KVM.toggle()
            else:
                active = KVM.active
            self._send_json(200, {"ok": True, "active": active, "edgeEnabled": KVM.edge_enabled, "kvmStatus": KVM.status_info()})
            return

        if path == "/api/usb/setup":
            res = setup_usb_forwarding()
            if res.get("ok"):
                STATE.log(f"USB 端口直通已开启：安卓 {len(res.get('androidForwarded', []))} 台，鸿蒙 {len(res.get('harmonyForwarded', []))} 台")
            else:
                STATE.log("USB 端口直通未检测到已连接的 ADB/HDC 设备")
            self._send_json(200, res)
            return

        if path == "/api/bt/start":
            if BT_SERVER is None:
                self._send_json(500, {"ok": False, "error": "蓝牙服务未初始化"})
                return
            res = BT_SERVER.start()
            self._send_json(200, res)
            return

        if path == "/api/bt/stop":
            if BT_SERVER is not None:
                BT_SERVER.stop()
            self._send_json(200, BT_SERVER.status() if BT_SERVER else {"ok": True, "running": False})
            return

        if path == "/api/firewall/fix":
            ok, msg = _trigger_firewall_fix_uac()
            if ok:
                STATE.log("已发起一键放行局域网防火墙端口 (TCP 19801 / UDP 19814 / UDP 19812)")
            self._send_json(200 if ok else 500, {"ok": ok, "message": msg})
            return

        if path == "/api/geek/input":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid json object"})
                return
            dev_id = str(body.get("device_id") or body.get("deviceId") or "").strip()
            kind = str(body.get("type", ""))
            if kind == "click":
                res = GEEK.touch_click(_parse_int(body.get("x", 0)), _parse_int(body.get("y", 0)), device_id=dev_id)
            elif kind == "swipe":
                res = GEEK.touch_swipe(
                    _parse_int(body.get("x1", 0)), _parse_int(body.get("y1", 0)),
                    _parse_int(body.get("x2", 0)), _parse_int(body.get("y2", 0)),
                    _parse_int(body.get("duration", 240), default=240, min_val=20, max_val=5000),
                    device_id=dev_id,
                )
            elif kind == "key":
                res = GEEK.send_key(_parse_int(body.get("keycode", 0)), device_id=dev_id)
            elif kind == "text":
                res = GEEK.input_text(str(body.get("text", "")), device_id=dev_id)
            else:
                res = {"ok": False, "error": "unknown input type"}
            self._send_json(200 if res.get("ok") else 502, res)
            return

        self._send_json(404, {"ok": False, "error": "not found"})


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    _MAX_ACTIVE_CONNS = 64

    def __init__(self, server_address, RequestHandlerClass):
        self._conn_sem = threading.BoundedSemaphore(self._MAX_ACTIVE_CONNS)
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(blocking=False):
            try:
                self.shutdown_request(request)
            except Exception:
                try:
                    request.close()
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


def _on_harmony_paired(host: Any, port: int, token: str, device_name: str) -> None:
    if not isinstance(host, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in host):
        _mc_logger.warning("ignored _on_harmony_paired with invalid host: %r", host)
        return
    norm_host = host.strip()
    if not norm_host:
        _mc_logger.warning("ignored _on_harmony_paired with invalid host: %r", host)
        return
    STATE.close_ctrl_connection()
    with STATE.lock:
        STATE._pair_gen += 1
        STATE._reset_phone_tls_locked()
        STATE.host = norm_host
        STATE.port = port
        STATE.token = token
        STATE.device_name = device_name
        STATE.online = True
        STATE.auth_expired = False
        STATE.last_phone_clip_seq = 0
        STATE.last_files_seq = 0
        STATE._clear_known_phone_files_locked()
        STATE.battery = None
        STATE.charging = False
        cfg_snapshot = STATE.build_config_dict()
    STATE.write_config_dict(cfg_snapshot)
    STATE.log(f"手机已通过电脑配对码连接: {device_name} ({norm_host}:{port})")


def main() -> None:
    _write_local_token_file()
    _start_net_profile_monitor()
    try:
        import tablet_server
        tablet_server.ON_HARMONY_PAIRED = _on_harmony_paired
        tablet_server.ON_HARMONY_REVOKED = _revoke_harmony_session
        tablet_server.HARMONY_TOKEN_VERIFIER = lambda tok: bool(
            STATE.token and hmac.compare_digest(tok, STATE.token)
        )
        def _on_tablet_clipboard(txt: str, peer_name: str = "") -> None:
            STATE.watcher.note_remote_text(txt)
            label = (peer_name or "").strip() or "平板"
            STATE.add_clip_history("tablet_to_pc", txt, device_name=label, device_type="tablet")
            STATE.log(f"已接收平板剪贴板（{label}，{len(txt)} 字）")
        tablet_server.ON_TABLET_CLIPBOARD = _on_tablet_clipboard
        tablet_server.ON_AUDIT_EVENT = lambda action, peer_id, cip, detail="": STATE.log(
            f"[审计] {action} peer={peer_id or '-'} ip={cip or '-'} {detail}".strip()
        )
        t_info = tablet_server.start_tablet_server()
        def _on_bt_clipboard(txt: str) -> None:
            STATE.watcher.note_remote_text(txt)
            STATE.add_clip_history("bt_to_pc", txt, device_name="蓝牙设备", device_type="bluetooth")
            STATE.log(f"已通过蓝牙接收剪贴板 ({len(txt)} 字)")
        global BT_SERVER
        BT_SERVER = BluetoothSppServer(
            verify_token=lambda tok: bool(
                (STATE.token and hmac.compare_digest(tok, STATE.token))
                or tablet_server.TABLET_PEERS.verify_token(tok)
            ),
            on_clipboard=_on_bt_clipboard,
            on_log=STATE.log,
            pair_with_pin=tablet_server.pair_over_bluetooth,
        )
        tablet_server.BT_STATUS_PROVIDER = BT_SERVER.status
        # Auto-start Bluetooth SPP listener in background so PC is always ready for zero-Wi-Fi connections
        threading.Thread(target=BT_SERVER.start, daemon=True, name="BtSppAutoStart").start()
        tls_note = f" | TLS: {t_info.get('httpsUrl')}" if t_info.get("tlsEnabled") else ""
        print(f"Unified Companion Server: {t_info.get('url')}{tls_note} (PIN: ****** - view in local UI)", flush=True)
        _start_pc_discovery_beacon()
    except Exception as e:
        STATE.log(f"平板/统一伴侣服务 (19801) 启动失败: {e}")
        print(f"Unified Companion Server skipped: {e}", flush=True)
    port = int(os.environ.get("PIVOTLINK_UI_PORT", "19800"))
    srv = ThreadedHTTPServer(("127.0.0.1", port), PivotLinkHandler)
    atexit.register(STATE.shutdown)
    print(f"PivotLink Desktop running at http://127.0.0.1:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        STATE.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
