"""
USB Wired Tunnel (adb reverse) & Virtual Display Detector for My Computer (v2.2.0).

Pure Python stdlib only. Enables one-click USB wired low-latency connection to
127.0.0.1:19801 / 19802 (bypassing Wi-Fi jitter and campus AP isolation) and
detects virtual display adapters for true extended-screen usage on Android tablets.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import os
import pathlib
import platform
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_ADB_SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


def validate_adb_serial(serial: str) -> str:
    s = str(serial or "").strip()
    if not s:
        return ""
    if not _ADB_SERIAL_RE.fullmatch(s):
        raise ValueError("invalid adb serial")
    return s

IS_WINDOWS: bool = platform.system() == "Windows"
CREATE_NO_WINDOW: int = 0x08000000 if IS_WINDOWS else 0
DEFAULT_TUNNEL_PORTS: Tuple[int, ...] = (19801, 19802)

VIRTUAL_DISPLAY_KEYWORDS = (
    "virtual display",
    "iddsampledriver",
    "parsec virtual",
    "spacedesk",
    "amyuni",
    "mtt virtual",
    "suda",
    "indirect display",
)


def find_adb_executable(extra_candidates: Optional[Sequence[str]] = None) -> Optional[str]:
    found = shutil.which("adb")
    if found:
        return found

    candidates: List[str] = []
    if extra_candidates:
        candidates.extend(extra_candidates)

    local_app = os.environ.get("LOCALAPPDATA", "")
    android_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ""
    if android_home:
        candidates.append(str(pathlib.Path(android_home) / "platform-tools" / ("adb.exe" if IS_WINDOWS else "adb")))
    if local_app:
        candidates.append(str(pathlib.Path(local_app) / "Android" / "Sdk" / "platform-tools" / "adb.exe"))
    if IS_WINDOWS:
        candidates.extend([
            r"D:\Tools\Android\platform-tools\adb.exe",
            r"D:\Tools\Android\sdk\platform-tools\adb.exe",
            r"C:\Android\Sdk\platform-tools\adb.exe",
            r"C:\platform-tools\adb.exe",
        ])

    for path_str in candidates:
        if path_str and os.path.isfile(path_str):
            return path_str
    return None


def parse_adb_devices(output: str) -> List[Dict[str, str]]:
    devices: List[Dict[str, str]] = []
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        state = parts[1]
        model = ""
        transport = "usb"
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1].replace("_", " ")
            elif token.startswith("device:"):
                if not model:
                    model = token.split(":", 1)[1]
        if ":" in serial:
            transport = "tcp"
        devices.append({
            "serial": serial,
            "state": state,
            "model": model or serial,
            "transport": transport,
            "ready": state == "device",
        })
    return devices


def parse_adb_reverse_list(output: str) -> List[Dict[str, str]]:
    tunnels: List[Dict[str, str]] = []
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 3:
            tunnels.append({
                "device": parts[0],
                "remote": parts[1],
                "local": parts[2],
            })
    return tunnels


class UsbTunnelManager:
    def __init__(
        self,
        adb_path: Optional[str] = None,
        runner: Optional[Callable[[Sequence[str], int], subprocess.CompletedProcess]] = None,
    ) -> None:
        self._adb_override = adb_path
        self._runner = runner

    def _get_adb(self) -> Optional[str]:
        return self._adb_override or find_adb_executable()

    def _run_adb(self, args: Sequence[str], timeout: int = 5) -> subprocess.CompletedProcess:
        adb = self._get_adb()
        if not adb:
            return subprocess.CompletedProcess(args=["adb", *args], returncode=127, stdout="", stderr="adb not found")
        cmd = [adb, *args]
        if self._runner is not None:
            return self._runner(cmd, timeout)
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )

    def status(self) -> Dict[str, Any]:
        adb = self._get_adb()
        if not adb:
            return {
                "ok": True,
                "adbAvailable": False,
                "adbPath": "",
                "devices": [],
                "tunnels": [],
                "active": False,
                "hint": "未检测到 adb，安装 Android Platform-Tools 后即可一键开启 USB 有线直连",
            }
        try:
            dev_res = self._run_adb(["devices", "-l"])
            devices = parse_adb_devices(dev_res.stdout) if dev_res.returncode == 0 else []
            ready_devices = [d for d in devices if d.get("ready")]
            tunnels: List[Dict[str, str]] = []
            if ready_devices:
                rev_res = self._run_adb(["-s", ready_devices[0]["serial"], "reverse", "--list"])
                if rev_res.returncode == 0:
                    tunnels = parse_adb_reverse_list(rev_res.stdout)
            active = any("19801" in t.get("remote", "") for t in tunnels)
            return {
                "ok": True,
                "adbAvailable": True,
                "adbPath": adb,
                "devices": devices,
                "tunnels": tunnels,
                "active": active,
                "wiredUrl": "http://127.0.0.1:19801" if active else "",
                "wiredHttpsUrl": "https://127.0.0.1:19802" if active else "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "adbAvailable": True,
                "adbPath": adb,
                "devices": [],
                "tunnels": [],
                "active": False,
                "error": str(exc),
            }

    def enable(self, serial: str = "", ports: Sequence[int] = DEFAULT_TUNNEL_PORTS) -> Dict[str, Any]:
        clean_serial = validate_adb_serial(serial) if serial else ""
        st = self.status()
        if not st.get("adbAvailable"):
            return {"ok": False, "error": "未找到 adb，请先安装 Android Platform-Tools"}
        ready = [d for d in st.get("devices", []) if d.get("ready")]
        if not ready:
            return {"ok": False, "error": "未检测到已开启 USB 调试的安卓设备"}
        target_serial = clean_serial or validate_adb_serial(ready[0]["serial"])
        mapped: List[int] = []
        for port in ports:
            p = int(port)
            res = self._run_adb(["-s", target_serial, "reverse", f"tcp:{p}", f"tcp:{p}"])
            if res.returncode != 0:
                return {"ok": False, "error": (res.stderr or res.stdout or f"端口 {p} 映射失败").strip()}
            mapped.append(p)
        return {
            "ok": True,
            "serial": target_serial,
            "ports": mapped,
            "wiredUrl": "http://127.0.0.1:19801",
            "wiredHttpsUrl": "https://127.0.0.1:19802",
        }

    def disable(self, serial: str = "") -> Dict[str, Any]:
        clean_serial = validate_adb_serial(serial) if serial else ""
        st = self.status()
        if not st.get("adbAvailable"):
            return {"ok": True, "removed": False}
        ready = [d for d in st.get("devices", []) if d.get("ready")]
        if not ready:
            return {"ok": True, "removed": False}
        target_serial = clean_serial or validate_adb_serial(ready[0]["serial"])
        res = self._run_adb(["-s", target_serial, "reverse", "--remove-all"])
        return {"ok": res.returncode == 0, "serial": target_serial, "removed": res.returncode == 0}


def detect_virtual_displays(adapter_names: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    names: List[str] = list(adapter_names) if adapter_names is not None else []
    if adapter_names is None and IS_WINDOWS:
        try:
            sys32 = os.path.join(os.environ.get("SystemRoot", "").strip() or r"C:\Windows", "System32")
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(32768)
                n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
                if 0 < n < len(buf) and buf.value.strip():
                    sys32 = buf.value.strip()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at usb_tunnel.py:242: %s", type(_exc).__name__, _exc)
            ps_exe = os.path.join(sys32, "WindowsPowerShell", "v1.0", "powershell.exe")
            res = subprocess.run(
                [
                    ps_exe, "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join \"`n\"",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                names = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        except Exception:
            names = []

    matched = [
        name for name in names
        if any(kw in name.lower() for kw in VIRTUAL_DISPLAY_KEYWORDS)
    ]
    return {
        "hasVirtualDisplay": bool(matched),
        "virtualAdapters": matched,
        "allAdapters": names,
        "guide": (
            "已检测到虚拟扩展屏驱动，可在 Windows 显示设置中选择「扩展这些显示器」，再在平板端切换到对应屏幕。"
            if matched
            else "当前仅检测到物理屏幕（平板为镜像模式）。如需把平板作为独立第二屏，可安装开源 Virtual Display Driver 后在系统显示设置里开启扩展。"
        ),
    }
