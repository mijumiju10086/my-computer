"""
My Computer — Open-Source Virtual Display Driver (VDD) Manager & Auto-Restore.

Pure Python stdlib only. Strictly silent (zero audio APIs).
Manages MIT-licensed open-source Virtual Display Driver detection, one-click
UAC-elevated install/enable/disable, and automatic single-screen restoration
when the tablet secondary display disconnects (preventing lost cursors).
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import atexit
import base64
import datetime
import hashlib
import json
import os
import pathlib
import platform
import re
import subprocess
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

_BUNDLED_VDD_ZIP_SHA256 = "9238068C6288E05445381E7BFB111D71E1A554D44F5F9293D5156D181C83C066"
_BUNDLED_VDD_CAT_SHA256 = "EE3501E3120210E16CF198B57CAC55B23F4AD41A58F597199D99C47D6A5F5AC8"
_BUNDLED_VDD_DLL_SHA256 = "B0E39E6EA01171F1DCA7B047D09100400F40883CE6A4FE1B37EB80AC095D7828"
_BUNDLED_VDD_INF_SHA256 = "2CB2BBF71A3174BC37E5E12BE245EB8B767B6B3AAC0AB2B36DA55CCC61F943B9"
_BUNDLED_VDD_XML_SHA256 = "F2D9D56CB62AB7F406B47B0C351AEBE8B22486E7567953D591F69D439E03A535"
_BUNDLED_VDD_CERT_THUMBPRINTS = frozenset({"3CF8CF26D8BA266C3A483AB7D26D4A818E317D76"})
_PNP_INSTANCE_ID_RE = re.compile(r"^[A-Za-z0-9\\&_.-]{1,256}$")


def _encode_ps_command(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _verify_bundled_vdd_zip(zip_path: pathlib.Path) -> bool:
    try:
        h = hashlib.sha256(zip_path.read_bytes()).hexdigest().upper()
        return h == _BUNDLED_VDD_ZIP_SHA256
    except OSError:
        return False


def _windows_system32_dir() -> str:
    """Return authoritative Windows System32 directory via GetSystemDirectoryW with safe fallback."""
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
            if 0 < n < len(buf):
                val = buf.value.strip()
                if val:
                    return val
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at vdd_manager.py:59: %s", type(_exc).__name__, _exc)
    return os.path.join(os.environ.get("SystemRoot", "").strip() or r"C:\Windows", "System32")


def _restrict_vdd_acl(path: pathlib.Path) -> None:
    if os.name != "nt":
        return
    try:
        user = os.environ.get("USERNAME", "").strip()
        domain = os.environ.get("USERDOMAIN", "").strip()
        principal = f"{domain}\\{user}" if (domain and user) else user
        if not principal:
            return
        icacls_exe = os.path.join(_windows_system32_dir(), "icacls.exe")
        if not os.path.isfile(icacls_exe):
            return
        subprocess.run(
            [
                icacls_exe,
                str(path),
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
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at vdd_manager.py:90: %s", type(_exc).__name__, _exc)

IS_WINDOWS: bool = platform.system() == "Windows"
CREATE_NO_WINDOW: int = 0x08000000 if IS_WINDOWS else 0

_OPEN_VDD_KEYWORDS = (
    "iddsampledriver",
    "mtt virtual display",
    "virtual display driver",
    "sudo maker",
    "sudovda",
    "parsec virtual",
)

_THIRD_PARTY_VDD_KEYWORDS = (
    "todesk virtual",
    "gameviewer virtual",
    "xiaomi",
    "spacedesk",
    "duet",
)

_STATE_LOCK = threading.Lock()
_AUTO_RESTORE_ENABLED: bool = True
_EXTENDED_BY_APP: bool = False
_DISCONNECT_TIMER: Optional[threading.Timer] = None
_ACTIVE_EXT_STREAMS: int = 0
_LAST_EXT_ACTIVITY_TS: float = 0.0
_WATCHDOG_STARTED: bool = False
_VDD_ACTIVE_CACHE: tuple = (0.0, False)


def _config_path() -> pathlib.Path:
    custom = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
    if custom:
        d = pathlib.Path(custom)
    else:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        d = pathlib.Path(base) / "MyComputer"
    d.mkdir(parents=True, exist_ok=True)
    return d / "vdd_config.json"


def _load_config() -> None:
    global _AUTO_RESTORE_ENABLED
    try:
        p = _config_path()
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "autoRestoreOnDisconnect" in data:
                _AUTO_RESTORE_ENABLED = bool(data["autoRestoreOnDisconnect"])
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at vdd_manager.py:142: %s", type(_exc).__name__, _exc)


def set_auto_restore(enabled: bool) -> bool:
    global _AUTO_RESTORE_ENABLED
    with _STATE_LOCK:
        _AUTO_RESTORE_ENABLED = bool(enabled)
        payload = json.dumps({"autoRestoreOnDisconnect": _AUTO_RESTORE_ENABLED}, ensure_ascii=False, indent=2)
        try:
            cfg = _config_path()
            tmp = cfg.with_suffix(cfg.suffix + f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(str(tmp), str(cfg))
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s at vdd_manager.py:161: %s", type(_exc).__name__, _exc)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at vdd_manager.py:163: %s", type(_exc).__name__, _exc)
        return _AUTO_RESTORE_ENABLED


_load_config()
_TOPOLOGY_LOCK = threading.Lock()


def _powershell_exe() -> str:
    """Return absolute path to System32 WindowsPowerShell powershell.exe."""
    if IS_WINDOWS:
        cand = os.path.join(
            _windows_system32_dir(),
            "WindowsPowerShell",
            "v1.0",
            "powershell.exe",
        )
        if os.path.isfile(cand):
            return cand
    return "powershell.exe"


def _clear_install_exit_status() -> None:
    """Remove stale install_exit.json before launching a new VDD install or enable action."""
    try:
        custom_dir = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
        vdd_dir = (
            (pathlib.Path(custom_dir) / "vdd")
            if custom_dir
            else (pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "MyComputer" / "vdd")
        )
        ef = vdd_dir / "install_exit.json"
        if ef.exists():
            ef.unlink()
    except OSError as _exc:
        _mc_logger.debug("suppressed %s at vdd_manager.py:198: %s", type(_exc).__name__, _exc)


def _query_pnp_display_devices() -> List[Dict[str, str]]:
    if not IS_WINDOWS:
        return []
    cmd = [
        _powershell_exe(),
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | "
        "Select-Object Status,FriendlyName,InstanceId | ConvertTo-Json -Compress",
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed = [parsed]
        out: List[Dict[str, str]] = []
        for item in parsed or []:
            if isinstance(item, dict):
                out.append({
                    "status": str(item.get("Status") or ""),
                    "name": str(item.get("FriendlyName") or ""),
                    "instanceId": str(item.get("InstanceId") or ""),
                })
        return out
    except Exception:
        return []


def _bundled_vdd_zip() -> Optional[pathlib.Path]:
    p = pathlib.Path(__file__).resolve().parent / "vdd_bundle" / "VirtualDisplayDriver-x64.Driver.Only.zip"
    return p if p.is_file() else None


def get_vdd_status(monitors: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Return accurate virtual display driver & active monitor status."""
    if monitors is None:
        try:
            from screen_stream import list_monitors
            monitors = list_monitors(force_refresh=True)
        except Exception:
            monitors = []
    devs = _query_pnp_display_devices()
    open_vdd_devs: List[Dict[str, str]] = []
    third_party_devs: List[Dict[str, str]] = []
    for d in devs:
        low = f"{d.get('name', '')} {d.get('instanceId', '')}".lower()
        if any(k in low for k in _THIRD_PARTY_VDD_KEYWORDS):
            third_party_devs.append(d)
        elif any(k in low for k in _OPEN_VDD_KEYWORDS):
            open_vdd_devs.append(d)

    mon_count = len(monitors)
    open_installed = len(open_vdd_devs) > 0
    open_ok = any(d.get("status", "").lower() == "ok" for d in open_vdd_devs)
    extended_active = mon_count >= 2
    bundled_ready = _bundled_vdd_zip() is not None

    if extended_active:
        hint = f"已检测到 {mon_count} 块活跃屏幕，可直接在平板端切换到第二屏作为独立拓展桌面。"
    elif open_installed:
        hint = "已检测到内置开源虚拟拓展屏驱动，点击「开启独立拓展屏」即可点亮第二桌面。"
    elif bundled_ready:
        hint = "已内置 MIT 开源虚拟屏驱动：首次点击「开启独立拓展屏」将自动弹一次管理员授权并静默完成，之后免配置即点即开。"
    else:
        hint = "当前仅检测到 1 块活跃屏幕，请接入外接显示器或检查内置驱动包是否完整。"

    with _STATE_LOCK:
        auto_restore = _AUTO_RESTORE_ENABLED
        ext_by_app = _EXTENDED_BY_APP

    last_exit_code = None
    last_exit_err = None
    last_cert_rb_ok = None
    last_ds_deleted = None
    last_oem_inf = None
    last_ds_switch_code = None
    last_updated_at = None
    try:
        custom_dir = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
        vdd_dir = (pathlib.Path(custom_dir) / "vdd") if custom_dir else (pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "MyComputer" / "vdd")
        ef = vdd_dir / "install_exit.json"
        if ef.is_file():
            ed = json.loads(ef.read_text(encoding="utf-8-sig"))
            if isinstance(ed, dict):
                last_exit_code = ed.get("exitCode")
                last_exit_err = ed.get("message")
                last_cert_rb_ok = ed.get("certRollbackOk")
                last_ds_deleted = ed.get("driverStoreDeleted")
                last_oem_inf = ed.get("oemInf")
                last_ds_switch_code = ed.get("displaySwitchExitCode")
                last_updated_at = ed.get("updatedAt")
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at vdd_manager.py:305: %s", type(_exc).__name__, _exc)

    return {
        "ok": True,
        "activeMonitorCount": mon_count,
        "extendedActive": extended_active,
        "monitors": monitors,
        "openVddInstalled": open_installed,
        "openVddEnabled": bool(open_ok and extended_active),
        "bundledDriverReady": bundled_ready,
        "openVddDevices": open_vdd_devs,
        "thirdPartyAdapters": third_party_devs,
        "autoRestoreOnDisconnect": auto_restore,
        "extendedByApp": ext_by_app,
        "lastInstallExitCode": last_exit_code,
        "lastInstallError": last_exit_err,
        "lastInstallCertRollbackOk": last_cert_rb_ok,
        "lastInstallDriverStoreDeleted": last_ds_deleted,
        "lastInstallOemInf": last_oem_inf,
        "lastInstallDisplaySwitchExitCode": last_ds_switch_code,
        "lastInstallUpdatedAt": last_updated_at,
        "hint": hint,
    }


def _write_vdd_install_script() -> pathlib.Path:
    from vdd_scripts import build_vdd_install_script
    return build_vdd_install_script(
        restrict_vdd_acl=_restrict_vdd_acl,
        bundled_vdd_zip=_bundled_vdd_zip,
        verify_bundled_vdd_zip=_verify_bundled_vdd_zip,
        pinned_zip_sha=_BUNDLED_VDD_ZIP_SHA256,
        pinned_cat_sha=_BUNDLED_VDD_CAT_SHA256,
        pinned_dll_sha=_BUNDLED_VDD_DLL_SHA256,
        pinned_inf_sha=_BUNDLED_VDD_INF_SHA256,
        pinned_xml_sha=_BUNDLED_VDD_XML_SHA256,
        cert_thumbprints=_BUNDLED_VDD_CERT_THUMBPRINTS,
    )


def _write_install_exit_status(code: int, message: str, display_switch_exit_code: Optional[int] = None) -> None:
    """Write structured install_exit.json atomically (UTF-8 no BOM)."""
    try:
        custom_dir = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
        vdd_dir = (
            (pathlib.Path(custom_dir) / "vdd")
            if custom_dir
            else (pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "MyComputer" / "vdd")
        )
        vdd_dir.mkdir(parents=True, exist_ok=True)
        ef = vdd_dir / "install_exit.json"
        payload = {
            "exitCode": int(code),
            "message": str(message),
            "certRollbackOk": None,
            "driverStoreDeleted": False,
            "oemInf": None,
            "displaySwitchExitCode": display_switch_exit_code,
            "updatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds"),
        }
        tmp = ef.with_suffix(ef.suffix + f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(ef))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at vdd_manager.py:374: %s", type(_exc).__name__, _exc)
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at vdd_manager.py:376: %s", type(_exc).__name__, _exc)


def _install_vdd_uac_locked(silent: bool = True) -> Dict[str, Any]:
    """Launch UAC-elevated offline bundled MIT Virtual Display Driver installer (caller holds _TOPOLOGY_LOCK)."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "仅支持 Windows 系统"}
    bundled = _bundled_vdd_zip()
    if bundled is None:
        return {"ok": False, "error": "未找到内置虚拟屏驱动包 (desktop/vdd_bundle)"}
    if not _verify_bundled_vdd_zip(bundled):
        return {"ok": False, "error": "内置虚拟屏驱动包 SHA-256 校验失败，已拒绝提权安装"}
    try:
        script = _write_vdd_install_script()
        exit_file = script.parent / "install_exit.json"
        _clear_install_exit_status()
        script_sha = hashlib.sha256(script.read_bytes()).hexdigest().upper()
        script_ps = str(script).replace("'", "''")
        exit_ps = str(exit_file).replace("'", "''")
        # Verify script SHA-256 inside the elevated process right before execution to close TOCTOU window
        elevated_guard = (
            f"$p='{script_ps}';"
            f"$h=(Get-FileHash -Algorithm SHA256 -Path $p).Hash.ToUpperInvariant();"
            f"if($h -ne '{script_sha}'){{exit 5}};"
            f"& $p"
        )
        encoded = _encode_ps_command(elevated_guard)
        win_style = "-WindowStyle Hidden" if silent else ""
        ps_exe = _powershell_exe()
        ps_exe_sq = ps_exe.replace("'", "''")
        ps_cmd = (
            f"try {{ Start-Process -FilePath '{ps_exe_sq}' -Verb RunAs {win_style} -ErrorAction Stop -ArgumentList "
            f"'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand {encoded}' }} "
            f"catch {{ "
            f"$o=[ordered]@{{exitCode=1223;message=\"UAC canceled or failed: $($_.Exception.Message)\";updatedAt=(Get-Date).ToString('o')}}; "
            f"$t='{exit_ps}.' + [System.Guid]::NewGuid().ToString('N') + '.tmp'; "
            f"try {{ "
            f"[System.IO.File]::WriteAllText($t,($o|ConvertTo-Json -Compress),(New-Object System.Text.UTF8Encoding($false))); "
            f"Move-Item -LiteralPath $t -Destination '{exit_ps}' -Force "
            f"}} finally {{ if (Test-Path -LiteralPath $t) {{ Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue }} }} "
            f"}}"
        )
        subprocess.Popen(
            [ps_exe, "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            creationflags=CREATE_NO_WINDOW,
        )
        return {
            "ok": True,
            "launched": True,
            "installing": True,
            "uacPrompted": True,
            "script": str(script),
            "exitCodeFile": str(exit_file),
            "message": "首次开启拓展屏：已在电脑端弹出一次管理员授权，点「是」后将自动静默完成并亮屏。",
        }
    except Exception as exc:
        _write_install_exit_status(1, f"install_vdd_uac failed: {exc}")
        return {"ok": False, "error": str(exc)}


def install_vdd_uac(silent: bool = True) -> Dict[str, Any]:
    """Thread-safe wrapper acquiring _TOPOLOGY_LOCK before launching UAC VDD installer."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "仅支持 Windows 系统"}
    if not _TOPOLOGY_LOCK.acquire(timeout=10.0):
        return {"ok": False, "error": "显示拓扑切换忙，请稍候重试"}
    try:
        return _install_vdd_uac_locked(silent=silent)
    finally:
        _TOPOLOGY_LOCK.release()


def _get_active_display_adapters() -> Optional[List[Dict[str, Any]]]:
    """Enumerate active Windows display adapters attached to desktop via EnumDisplayDevicesW."""
    if not IS_WINDOWS:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class DISPLAY_DEVICEW(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128),
                ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128),
                ("DeviceKey", wintypes.WCHAR * 128),
            ]

        DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001
        DISPLAY_DEVICE_PRIMARY_DEVICE = 0x00000004
        user32 = ctypes.windll.user32
        out: List[Dict[str, Any]] = []
        idx = 0
        while idx < 32:
            dd = DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
            if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
                break
            idx += 1
            flags = int(dd.StateFlags)
            if not (flags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
                continue
            name_str = f"{dd.DeviceString} {dd.DeviceID}".lower()
            is_vdd = any(k in name_str for k in _OPEN_VDD_KEYWORDS)
            out.append({
                "deviceName": dd.DeviceName,
                "deviceString": dd.DeviceString,
                "deviceId": dd.DeviceID,
                "primary": bool(flags & DISPLAY_DEVICE_PRIMARY_DEVICE),
                "isVdd": is_vdd,
            })
        return out
    except Exception:
        return None


def has_physical_external_monitor() -> bool:
    """Return True if any non-primary active display is a physical (non-VDD) monitor.
    Fail-safe: if display adapter enumeration fails (returns None), conservatively return True
    so auto-restore / exit hooks never risk turning off a physical external monitor."""
    adapters = _get_active_display_adapters()
    if adapters is None:
        return True
    return any((not a["primary"]) and (not a["isVdd"]) for a in adapters)


def run_display_switch(mode: str, timeout: float = 8.0) -> Optional[int]:
    """Run System32 DisplaySwitch.exe with absolute path and timeout for extend/internal/clone."""
    if mode not in ("extend", "internal", "clone"):
        raise ValueError(f"Unsupported DisplaySwitch mode: {mode}")
    if not IS_WINDOWS:
        return None
    ds_exe = os.path.join(_windows_system32_dir(), "DisplaySwitch.exe")
    try:
        res = subprocess.run(
            [ds_exe, f"/{mode}"],
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return int(res.returncode)
    except Exception:
        return None


def _run_display_switch_extend(timeout: float = 8.0) -> Optional[int]:
    """Run System32 DisplaySwitch.exe /extend with absolute path and timeout; return exit code or None on failure."""
    return run_display_switch("extend", timeout=timeout)


def set_clone_display() -> Dict[str, Any]:
    """Switch Windows to clone/duplicate display mode (/clone) under topology lock."""
    global _EXTENDED_BY_APP, _DISCONNECT_TIMER
    if not IS_WINDOWS:
        return {"ok": False, "error": "仅支持 Windows 系统"}
    if not _TOPOLOGY_LOCK.acquire(timeout=10.0):
        return {"ok": False, "error": "显示拓扑切换忙，请稍候重试"}
    try:
        rc = run_display_switch("clone", timeout=8.0)
        if rc is None or rc != 0:
            return {"ok": False, "error": f"切换复制/镜像模式失败（DisplaySwitch 退出码 {rc}）"}
        with _STATE_LOCK:
            _EXTENDED_BY_APP = False
            if _DISCONNECT_TIMER is not None:
                _DISCONNECT_TIMER.cancel()
                _DISCONNECT_TIMER = None
        return {"ok": True, "message": "已切换为 Windows 复制/镜像显示模式"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        _TOPOLOGY_LOCK.release()


def enable_extend_display(allow_uac: bool = True) -> Dict[str, Any]:
    """Enable extended display; when allow_uac=True (local desktop), may prompt UAC to enable/install VDD."""
    global _EXTENDED_BY_APP, _LAST_EXT_ACTIVITY_TS
    if not IS_WINDOWS:
        return {"ok": False, "extended": False, "error": "仅支持 Windows 系统"}
    if not _TOPOLOGY_LOCK.acquire(timeout=10.0):
        return {"ok": False, "extended": False, "error": "显示拓扑切换忙，请稍候重试"}
    try:
        from screen_stream import list_monitors
        mons = list_monitors(force_refresh=True)
        if len(mons) >= 2:
            _run_display_switch_extend(timeout=8.0)
            vdd_only = has_active_virtual_display() and not has_physical_external_monitor()
            with _STATE_LOCK:
                if vdd_only:
                    _EXTENDED_BY_APP = True
                _LAST_EXT_ACTIVITY_TS = time.monotonic()
            if vdd_only:
                start_vdd_disconnect_watchdog()
            return {
                "ok": True,
                "extended": True,
                "monitors": mons,
                "message": f"已开启拓展屏（当前共 {len(mons)} 块活跃屏幕）",
            }
        _run_display_switch_extend(timeout=8.0)
        time.sleep(0.5)
        mons = list_monitors(force_refresh=True)
        if len(mons) >= 2:
            vdd_only = has_active_virtual_display() and not has_physical_external_monitor()
            with _STATE_LOCK:
                if vdd_only:
                    _EXTENDED_BY_APP = True
                _LAST_EXT_ACTIVITY_TS = time.monotonic()
            if vdd_only:
                start_vdd_disconnect_watchdog()
            return {
                "ok": True,
                "extended": True,
                "monitors": mons,
                "message": f"已开启拓展屏（当前共 {len(mons)} 块活跃屏幕）",
            }
        st = get_vdd_status(monitors=mons)
        if not allow_uac:
            if (st.get("openVddInstalled") and st.get("openVddDevices")) or st.get("bundledDriverReady"):
                return {
                    "ok": False,
                    "extended": False,
                    "localActionRequired": True,
                    "monitors": mons,
                    "error": "虚拟拓展屏驱动激活/安装仅支持在电脑端本地触发，请前往桌面端操作",
                }
            return {
                "ok": False,
                "extended": False,
                "monitors": mons,
                "error": st.get("hint") or "未检测到第 2 块活跃屏幕，拓展屏未生效。",
            }
        if st.get("openVddInstalled") and st.get("openVddDevices"):
            ids = [
                str(d["instanceId"]).strip()
                for d in st["openVddDevices"]
                if d.get("instanceId") and _PNP_INSTANCE_ID_RE.match(str(d["instanceId"]).strip())
            ]
            if ids:
                _clear_install_exit_status()
                custom_dir = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
                vdd_dir = (
                    (pathlib.Path(custom_dir) / "vdd")
                    if custom_dir
                    else (pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "MyComputer" / "vdd")
                )
                vdd_dir.mkdir(parents=True, exist_ok=True)
                exit_ps = str(vdd_dir / "install_exit.json").replace("'", "''")
                ps_exe = _powershell_exe()
                ps_exe_sq = ps_exe.replace("'", "''")
                ps_enable = (
                    "; ".join(
                        f"Enable-PnpDevice -InstanceId '{i}' -Confirm:$false -ErrorAction SilentlyContinue"
                        for i in ids
                    )
                    + "; Start-Sleep -Milliseconds 800"
                    + "; $dsRc = -1; $dsP = $null"
                    + "; try { $sysDir = if (-not [string]::IsNullOrWhiteSpace([Environment]::SystemDirectory)) { [Environment]::SystemDirectory.Trim() } else { Join-Path $(if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) { $env:SystemRoot.Trim() } else { 'C:\\Windows' }) 'System32' }; $dsP = Start-Process -FilePath (Join-Path $sysDir 'DisplaySwitch.exe') -ArgumentList '/extend' -WindowStyle Hidden -PassThru -ErrorAction Stop; if ($dsP) { $null = $dsP.Handle; if (-not $dsP.WaitForExit(10000)) { try { if (-not $dsP.HasExited) { $dsP.Kill() } } catch { }; $dsRc = -1 } else { $dsP.Refresh(); $dsRc = if ($null -ne $dsP.ExitCode) { [int]$dsP.ExitCode } else { -1 } } } } catch { $dsRc = -1 } finally { if ($dsP) { try { $dsP.Dispose() } catch { } } }"
                    + "; $exitCode = if ($dsRc -eq 0) { 0 } else { 10 }"
                    + "; $msg = if ($dsRc -eq 0) { 'Existing open VDD enabled' } else { \"Existing open VDD enabled but DisplaySwitch /extend exited $dsRc\" }"
                    + "; $o=[ordered]@{exitCode=$exitCode;message=$msg;displaySwitchExitCode=$dsRc;updatedAt=(Get-Date).ToString('o')}"
                    + f"; $t='{exit_ps}.' + [System.Guid]::NewGuid().ToString('N') + '.tmp'"
                    + f"; try {{ [System.IO.File]::WriteAllText($t,($o|ConvertTo-Json -Compress),(New-Object System.Text.UTF8Encoding($false))); Move-Item -LiteralPath $t -Destination '{exit_ps}' -Force }} finally {{ if (Test-Path -LiteralPath $t) {{ Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue }} }}"
                )
                encoded_enable = _encode_ps_command(ps_enable)
                ps_launch = (
                    f"try {{ Start-Process -FilePath '{ps_exe_sq}' -Verb RunAs -WindowStyle Hidden -ErrorAction Stop -ArgumentList '-NoProfile -WindowStyle Hidden -EncodedCommand {encoded_enable}' }} "
                    f"catch {{ "
                    f"$o=[ordered]@{{exitCode=1223;message=\"UAC canceled or failed: $($_.Exception.Message)\";updatedAt=(Get-Date).ToString('o')}}; "
                    f"$t='{exit_ps}.' + [System.Guid]::NewGuid().ToString('N') + '.tmp'; "
                    f"try {{ "
                    f"[System.IO.File]::WriteAllText($t,($o|ConvertTo-Json -Compress),(New-Object System.Text.UTF8Encoding($false))); "
                    f"Move-Item -LiteralPath $t -Destination '{exit_ps}' -Force "
                    f"}} finally {{ if (Test-Path -LiteralPath $t) {{ Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue }} }} "
                    f"}}"
                )
                subprocess.Popen(
                    [ps_exe, "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_launch],
                    creationflags=CREATE_NO_WINDOW,
                )
                return {
                    "ok": True,
                    "extended": False,
                    "installing": True,
                    "uacPrompted": True,
                    "monitors": mons,
                    "message": "已在电脑端请求激活内置虚拟拓展屏，确认弹窗后 2 秒内自动亮屏。",
                }
        # Plan B: automatically run bundled silent UAC installer on first Extend click!
        if st.get("bundledDriverReady"):
            inst = _install_vdd_uac_locked(silent=True)
            if inst.get("ok"):
                return {
                    "ok": True,
                    "extended": False,
                    "installing": True,
                    "uacPrompted": True,
                    "monitors": mons,
                    "message": inst.get("message") or "首次开启拓展屏：请在电脑端确认管理员授权，随后将自动亮屏。",
                }
        return {
            "ok": False,
            "extended": False,
            "monitors": mons,
            "error": st.get("hint") or "未检测到第 2 块活跃屏幕，拓展屏未生效。",
        }
    except Exception as exc:
        return {"ok": False, "extended": False, "error": str(exc)}
    finally:
        _TOPOLOGY_LOCK.release()


def _run_display_switch_internal(timeout: float = 8.0) -> Optional[int]:
    """Run System32 DisplaySwitch.exe /internal with absolute path and timeout."""
    return run_display_switch("internal", timeout=timeout)


def restore_single_display() -> Dict[str, Any]:
    """Restore Windows to single primary display (/internal) so cursor is never lost."""
    global _EXTENDED_BY_APP, _DISCONNECT_TIMER
    if not IS_WINDOWS:
        return {"ok": False, "error": "仅支持 Windows 系统"}
    if not _TOPOLOGY_LOCK.acquire(timeout=10.0):
        return {"ok": False, "error": "显示拓扑切换忙，请稍候重试"}
    try:
        rc = _run_display_switch_internal(timeout=8.0)
        if rc is None or rc != 0:
            return {"ok": False, "error": f"恢复单屏失败（DisplaySwitch 退出码 {rc}）"}
        with _STATE_LOCK:
            _EXTENDED_BY_APP = False
            if _DISCONNECT_TIMER is not None:
                _DISCONNECT_TIMER.cancel()
                _DISCONNECT_TIMER = None
        return {"ok": True, "message": "已恢复电脑单屏显示（仅主屏），避免鼠标移出屏幕"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        _TOPOLOGY_LOCK.release()


def has_active_virtual_display() -> bool:
    """Return True iff an active non-primary desktop monitor is backed by a virtual display adapter."""
    if not IS_WINDOWS:
        return False
    adapters = _get_active_display_adapters()
    if adapters:
        return any((not a["primary"]) and a["isVdd"] for a in adapters)
    return False


def touch_extended_activity(monitor_idx: int) -> None:
    """Record live client activity on a secondary monitor (e.g. /api/screen/frame polling)."""
    global _LAST_EXT_ACTIVITY_TS
    if monitor_idx <= 0:
        return
    with _STATE_LOCK:
        _LAST_EXT_ACTIVITY_TS = time.monotonic()


def _on_disconnect_grace_expired() -> None:
    with _STATE_LOCK:
        auto_ok = _AUTO_RESTORE_ENABLED
        no_streams = _ACTIVE_EXT_STREAMS <= 0
        ext_by_app = _EXTENDED_BY_APP
        recent_poll = (time.monotonic() - _LAST_EXT_ACTIVITY_TS) < 5.5
    if auto_ok and no_streams and not recent_poll and ext_by_app:
        if has_active_virtual_display() and not has_physical_external_monitor():
            restore_single_display()


def notify_extended_stream_state(monitor_idx: int, connected: bool) -> None:
    """Track active tablet streams on secondary monitors and auto-restore on disconnect."""
    global _ACTIVE_EXT_STREAMS, _DISCONNECT_TIMER, _LAST_EXT_ACTIVITY_TS, _EXTENDED_BY_APP
    if monitor_idx <= 0:
        return
    mark_ext_by_app = False
    if connected:
        adapters = _get_active_display_adapters()
        if adapters is not None:
            has_vdd = any((not a["primary"]) and a["isVdd"] for a in adapters)
            has_phys = any((not a["primary"]) and (not a["isVdd"]) for a in adapters)
            mark_ext_by_app = has_vdd and not has_phys
    with _STATE_LOCK:
        _LAST_EXT_ACTIVITY_TS = time.monotonic()
        if connected:
            _ACTIVE_EXT_STREAMS += 1
            if mark_ext_by_app:
                _EXTENDED_BY_APP = True
            if _DISCONNECT_TIMER is not None:
                _DISCONNECT_TIMER.cancel()
                _DISCONNECT_TIMER = None
        else:
            _ACTIVE_EXT_STREAMS = max(0, _ACTIVE_EXT_STREAMS - 1)
            if _ACTIVE_EXT_STREAMS == 0 and _AUTO_RESTORE_ENABLED and _EXTENDED_BY_APP:
                if _DISCONNECT_TIMER is not None:
                    _DISCONNECT_TIMER.cancel()
                t = threading.Timer(6.0, _on_disconnect_grace_expired)
                t.daemon = True
                _DISCONNECT_TIMER = t
                t.start()


def start_vdd_disconnect_watchdog() -> None:
    """Background watchdog: auto-close app-opened virtual extended display when idle/disconnected."""
    global _WATCHDOG_STARTED
    if not IS_WINDOWS:
        return
    with _STATE_LOCK:
        if _WATCHDOG_STARTED:
            return
        _WATCHDOG_STARTED = True

    def _loop() -> None:
        while True:
            time.sleep(5.0)
            try:
                with _STATE_LOCK:
                    auto_ok = _AUTO_RESTORE_ENABLED
                    active_cnt = _ACTIVE_EXT_STREAMS
                    last_act = _LAST_EXT_ACTIVITY_TS
                    ext_by_app = _EXTENDED_BY_APP
                if not auto_ok or not ext_by_app or active_cnt > 0:
                    continue
                if last_act > 0.0 and (time.monotonic() - last_act) < 12.0:
                    continue
                if has_active_virtual_display() and not has_physical_external_monitor():
                    restore_single_display()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at vdd_manager.py:805: %s", type(_exc).__name__, _exc)

    t = threading.Thread(target=_loop, name="VddDisconnectWatchdog", daemon=True)
    t.start()


def _restore_on_exit() -> None:
    try:
        with _STATE_LOCK:
            auto_ok = _AUTO_RESTORE_ENABLED
            ext_by_app = _EXTENDED_BY_APP
        if auto_ok and (ext_by_app or has_active_virtual_display()) and not has_physical_external_monitor():
            restore_single_display()
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at vdd_manager.py:819: %s", type(_exc).__name__, _exc)


atexit.register(_restore_on_exit)
