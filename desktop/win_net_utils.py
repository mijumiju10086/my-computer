"""
Windows System32 path helpers, network profile/firewall monitor, UAC firewall helper,
and versioned UDP discovery beacon (proto=2 HMAC-SHA256 with v1 backwards compatibility).

Extracted from server.py (L3 modularization) so server.py focuses on HTTP API routing.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

DISCOVERY_PROTO_VERSION: int = 2
DISCOVERY_AUTH_ALGO: str = "hmac-sha256"
DISCOVERY_MAX_SKEW_S: int = 300
_DEFAULT_DISCOVERY_KEY: bytes = b"pivotlink-discovery-v2"

_net_profile_cache: Dict[str, Any] = {"ts": 0.0, "profile": "Unknown"}
_net_profile_lock = threading.Lock()
_net_profile_wake = threading.Event()
_net_profile_started = False


def get_discovery_key(override: Optional[bytes] = None) -> bytes:
    """Return shared HMAC-SHA256 key for UDP LAN discovery v2 negotiation."""
    if override is not None:
        return override
    env_key = (
        os.environ.get("MYCOMPUTER_DISCOVERY_KEY", "").strip()
        or os.environ.get("PIVOTLINK_DISCOVERY_KEY", "").strip()
    )
    if env_key:
        return env_key.encode("utf-8")
    return _DEFAULT_DISCOVERY_KEY


def discovery_canonical_string(
    service: str,
    version: str,
    host: str,
    port: int,
    ts: int,
    nonce: str,
) -> str:
    return f"v2|{service}|{version}|{host}|{int(port)}|{int(ts)}|{nonce}"


def sign_discovery_payload(
    service: str,
    version: str,
    host: str,
    port: int,
    ts: Optional[int] = None,
    nonce: Optional[str] = None,
    key: Optional[bytes] = None,
) -> Dict[str, Any]:
    """Attach proto=2 HMAC-SHA256 signature fields to a discovery dict."""
    now_ts = int(time.time()) if ts is None else int(ts)
    tok = nonce if nonce is not None else secrets.token_hex(8)
    canonical = discovery_canonical_string(service, version, host, port, now_ts, tok)
    sig = hmac.new(get_discovery_key(key), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "proto": DISCOVERY_PROTO_VERSION,
        "auth": DISCOVERY_AUTH_ALGO,
        "ts": now_ts,
        "nonce": tok,
        "sig": sig,
    }


def verify_discovery_payload(
    payload: Dict[str, Any],
    sender_ip: str = "",
    max_skew_s: int = DISCOVERY_MAX_SKEW_S,
    now_ts: Optional[int] = None,
    key: Optional[bytes] = None,
    expected_nonce: Optional[str] = None,
    allow_legacy_v1: bool = True,
) -> Tuple[bool, bool]:
    """Verify a UDP discovery payload.

    Returns (accepted, verified):
    - Legacy proto < 2 (or missing proto): (True, False) when allow_legacy_v1=True, else (False, False).
    - proto >= 2 with hmac-sha256: validates ts skew, optional expected_nonce, and HMAC-SHA256
      over the exact signed `host` field verbatim (no sender_ip substitution mismatch).
      Returns (True, True) if valid, (False, False) if forged/expired/replayed/malformed.
    """
    proto_raw = payload.get("proto")
    host = str(payload.get("host", "")).strip()
    if proto_raw is None:
        if not allow_legacy_v1:
            return False, False
        if host and sender_ip and host != sender_ip:
            return False, False
        return True, False
    try:
        proto = int(proto_raw)
    except (TypeError, ValueError):
        return False, False
    if proto < 2:
        if not allow_legacy_v1:
            return False, False
        if host and sender_ip and host != sender_ip:
            return False, False
        return True, False
    if str(payload.get("auth", "")).strip().lower() != DISCOVERY_AUTH_ALGO:
        return False, False
    sig = str(payload.get("sig", "")).strip().lower()
    nonce = str(payload.get("nonce", "")).strip()
    if len(sig) != 64 or not nonce or "\x00" in sig or "\x00" in nonce:
        return False, False
    try:
        nonce_b = nonce.encode("utf-8")
        sig_b = sig.encode("utf-8")
    except UnicodeEncodeError:
        return False, False
    if expected_nonce is not None:
        if not isinstance(expected_nonce, str) or "\x00" in expected_nonce:
            return False, False
        try:
            exp_nonce_b = expected_nonce.encode("utf-8")
        except UnicodeEncodeError:
            return False, False
        if not hmac.compare_digest(nonce_b, exp_nonce_b):
            return False, False
    try:
        ts = int(payload.get("ts"))
        port = int(payload.get("port"))
    except (TypeError, ValueError):
        return False, False
    ref_now = int(time.time()) if now_ts is None else int(now_ts)
    if abs(ref_now - ts) > max_skew_s:
        return False, False
    service = str(payload.get("service", ""))
    version = str(payload.get("version", ""))
    # Sign/verify against exact payload `host` field (empty string allowed for HarmonyOS 19811 replies)
    canonical = discovery_canonical_string(service, version, host, port, ts, nonce)
    try:
        expected = hmac.new(get_discovery_key(key), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    except UnicodeEncodeError:
        return False, False
    if hmac.compare_digest(expected.encode("utf-8"), sig_b):
        return True, True
    return False, False


def _windows_system32_dir() -> str:
    """Return authoritative Windows System32 directory via GetSystemDirectoryW with safe fallback."""
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
            if 0 < n < len(buf):
                val = buf.value.strip()
                if val:
                    return val
        except Exception:
            pass
    return os.path.join(os.environ.get("SystemRoot", "").strip() or r"C:\Windows", "System32")


def _sys32_exe(name: str) -> str:
    return os.path.join(_windows_system32_dir(), name)


def _windows_powershell_exe() -> str:
    return os.path.join(_windows_system32_dir(), "WindowsPowerShell", "v1.0", "powershell.exe")


def _probe_network_profile_sync() -> str:
    if os.name != "nt":
        return "Private"
    prof = "Unknown"
    has_public_adapter: Optional[bool] = None
    ps_exe = _windows_powershell_exe()
    netsh_exe = _sys32_exe("netsh.exe")
    try:
        r = subprocess.run(
            [
                ps_exe, "-NoProfile", "-Command",
                "(Get-NetConnectionProfile | Where-Object {$_.NetworkCategory -eq 'Public' "
                "-and $_.InterfaceAlias -notmatch 'vEthernet|WSL|Hyper-V|TAP|TUN|WireGuard|Tailscale|ZeroTier|Clash|Mihomo|Loopback'} "
                "| Measure-Object).Count",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (r.stdout or "").strip()
        if out.isdigit():
            has_public_adapter = int(out) > 0
    except Exception:
        has_public_adapter = None

    both_rules_ok = False
    both_rules_cover_public = False
    try:
        r_fw = subprocess.run(
            [netsh_exe, "advfirewall", "firewall", "show", "rule", "name=My Computer Companion TCP 19801"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        r_fw2 = subprocess.run(
            [netsh_exe, "advfirewall", "firewall", "show", "rule", "name=My Computer Companion TCP 19802"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out1 = r_fw.stdout or ""
        out2 = r_fw2.stdout or ""
        both_rules_ok = (
            r_fw.returncode == 0 and "19801" in out1
            and r_fw2.returncode == 0 and "19802" in out2
        )
        if both_rules_ok:
            def _covers_public(txt: str) -> bool:
                low = txt.lower()
                return any(k in low for k in ("public", "any", "公用", "任何"))
            both_rules_cover_public = _covers_public(out1) and _covers_public(out2)
    except Exception:
        pass

    if has_public_adapter is True:
        prof = "Allowed" if both_rules_cover_public else "Public"
    elif has_public_adapter is False:
        prof = "Allowed" if both_rules_ok else "Private"
    else:
        prof = "Allowed" if both_rules_cover_public else "Unknown"

    with _net_profile_lock:
        _net_profile_cache["ts"] = time.monotonic()
        _net_profile_cache["profile"] = prof
    return prof


def _start_net_profile_monitor() -> None:
    global _net_profile_started
    if _net_profile_started or os.name != "nt":
        return
    _net_profile_started = True

    def _worker() -> None:
        while True:
            try:
                _probe_network_profile_sync()
            except Exception:
                pass
            _net_profile_wake.wait(45.0)
            _net_profile_wake.clear()

    threading.Thread(target=_worker, name="NetProfileMonitor", daemon=True).start()


def _detect_network_profile(force: bool = False) -> str:
    if os.name != "nt":
        return "Private"
    if force:
        return _probe_network_profile_sync()
    if not _net_profile_started:
        _start_net_profile_monitor()
    with _net_profile_lock:
        return str(_net_profile_cache["profile"])


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("fMask", wt.ULONG),
        ("hwnd", wt.HWND),
        ("lpVerb", wt.LPCWSTR),
        ("lpFile", wt.LPCWSTR),
        ("lpParameters", wt.LPCWSTR),
        ("lpDirectory", wt.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wt.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wt.LPCWSTR),
        ("hkeyClass", wt.HKEY),
        ("dwHotKey", wt.DWORD),
        ("hIconOrMonitor", wt.HANDLE),
        ("hProcess", wt.HANDLE),
    ]


def _trigger_firewall_fix_uac() -> Tuple[bool, str]:
    if os.name != "nt":
        return False, "仅 Windows 支持自动配置防火墙"
    try:
        py_exe = (sys.executable or "").replace("'", "''")
        netsh_exe = _sys32_exe("netsh.exe").replace("'", "''")
        ps_exe = _windows_powershell_exe()
        prog_rule = (
            f"& '{netsh_exe}' advfirewall firewall delete rule name='My Computer Python Runtime' >$null 2>&1; "
            f"& '{netsh_exe}' advfirewall firewall add rule name='My Computer Python Runtime' dir=in action=allow program='{py_exe}' profile=private,domain,public; "
            if py_exe else ""
        )
        ps_cmd = (
            f"& '{netsh_exe}' advfirewall firewall delete rule name='My Computer Companion TCP 19801' >$null 2>&1; "
            f"& '{netsh_exe}' advfirewall firewall delete rule name='My Computer Companion TCP 19802' >$null 2>&1; "
            f"& '{netsh_exe}' advfirewall firewall delete rule name='My Computer Companion UDP 19814' >$null 2>&1; "
            f"& '{netsh_exe}' advfirewall firewall delete rule name='My Computer Discovery UDP 19812' >$null 2>&1; "
            f"& '{netsh_exe}' advfirewall firewall add rule name='My Computer Companion TCP 19801' dir=in action=allow protocol=TCP localport=19801 profile=private,domain,public; "
            f"& '{netsh_exe}' advfirewall firewall add rule name='My Computer Companion TCP 19802' dir=in action=allow protocol=TCP localport=19802 profile=private,domain,public; "
            f"& '{netsh_exe}' advfirewall firewall add rule name='My Computer Companion UDP 19814' dir=in action=allow protocol=UDP localport=19814 profile=private,domain,public; "
            f"& '{netsh_exe}' advfirewall firewall add rule name='My Computer Discovery UDP 19812' dir=in action=allow protocol=UDP localport=19812 profile=private,domain,public; "
            + prog_rule
        )
        encoded_ps = base64.b64encode(ps_cmd.encode("utf-16le")).decode("ascii")
        args = f"-NoProfile -WindowStyle Hidden -EncodedCommand {encoded_ps}"
        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
        sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = ps_exe
        sei.lpParameters = args
        sei.nShow = 0
        _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
        _shell32.ShellExecuteExW.restype = wt.BOOL
        _kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        _kernel32.WaitForSingleObject.restype = wt.DWORD
        _kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        _kernel32.GetExitCodeProcess.restype = wt.BOOL
        _kernel32.CloseHandle.argtypes = [wt.HANDLE]
        _kernel32.CloseHandle.restype = wt.BOOL
        ok_launch = bool(_shell32.ShellExecuteExW(ctypes.byref(sei)))
        if not ok_launch:
            err = ctypes.get_last_error()
            if err == 1223:
                return False, "已取消系统授权，如需放行可再次点击"
            return False, f"授权窗口启动失败 (code={err})"
        hproc = sei.hProcess
        if hproc:
            try:
                wait_rc = _kernel32.WaitForSingleObject(hproc, 25000)
                if wait_rc == 0:
                    exit_code = wt.DWORD(1)
                    _kernel32.GetExitCodeProcess(hproc, ctypes.byref(exit_code))
                    prof = _detect_network_profile(force=True)
                    if exit_code.value == 0 and prof == "Allowed":
                        return True, "已完成局域网放行，手机和平板现在可以直接连接"
                    if exit_code.value == 0:
                        return True, "防火墙规则已写入，请刷新状态确认"
                    return False, f"防火墙配置返回错误码 {exit_code.value}"
                return True, "防火墙规则正在后台应用，请稍候几秒"
            finally:
                _kernel32.CloseHandle(hproc)
        _net_profile_wake.set()
        return True, "已弹出系统授权窗口，点击「是」后将自动放行局域网端口"
    except Exception as e:
        return False, str(e)


def start_pc_discovery_beacon(app_version: str, discovery_port: int = 19812) -> None:
    """Broadcast PC presence on UDP 19812 with proto=2 HMAC-SHA256 and answer v1/v2 discover probes."""
    def _worker() -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                sock.bind(("0.0.0.0", discovery_port))
            except OSError:
                sock.bind(("0.0.0.0", 0))
            sock.settimeout(2.5)
            hostname = socket.gethostname() or "Windows PC"
            while True:
                lan_ip = ""
                try:
                    from tablet_server import detect_pc_lan_ip, TABLET_PORT
                    lan_ip = detect_pc_lan_ip()
                    tport = TABLET_PORT
                except Exception:
                    tport = 19801
                base_payload: Dict[str, Any] = {
                    "service": "mycomputer_pc",
                    "version": app_version,
                    "pcName": hostname,
                    "host": lan_ip,
                    "port": tport,
                }
                base_payload.update(
                    sign_discovery_payload("mycomputer_pc", app_version, lan_ip, tport)
                )
                payload = json.dumps(base_payload, ensure_ascii=False).encode("utf-8")
                if lan_ip and lan_ip != "127.0.0.1":
                    targets = [("255.255.255.255", discovery_port)]
                    parts = lan_ip.split(".")
                    if len(parts) == 4:
                        targets.append((f"{parts[0]}.{parts[1]}.{parts[2]}.255", discovery_port))
                    for tgt in targets:
                        try:
                            sock.sendto(payload, tgt)
                        except OSError:
                            pass
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    try:
                        data, addr = sock.recvfrom(512)
                        msg = data.strip()
                        if msg.startswith(b"MYCOMPUTER_DISCOVER") and lan_ip and lan_ip != "127.0.0.1":
                            parts_m = msg.split(None, 1)
                            if msg.startswith(b"MYCOMPUTER_DISCOVER_V2") and len(parts_m) == 2:
                                probe_nonce = parts_m[1].decode("utf-8", errors="ignore").strip()[:32]
                                reply_dict = dict(base_payload)
                                reply_dict.update(
                                    sign_discovery_payload(
                                        "mycomputer_pc", app_version, lan_ip, tport, nonce=probe_nonce or None
                                    )
                                )
                                sock.sendto(json.dumps(reply_dict, ensure_ascii=False).encode("utf-8"), addr)
                            else:
                                sock.sendto(payload, addr)
                    except socket.timeout:
                        break
                    except OSError:
                        break
        except Exception:
            pass
        finally:
            try:
                sock.close()
            except Exception:
                pass

    threading.Thread(target=_worker, name="PcDiscoveryBeacon", daemon=True).start()
