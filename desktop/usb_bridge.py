"""
USB Direct Tunnel Bridge for My Computer (zero Wi-Fi, bypasses campus AP isolation).
- Android (ADB): sets up `adb reverse tcp:19801 tcp:19801` and `tcp:19802 tcp:19802`
  so Android devices reach PC Companion Server at 127.0.0.1 over USB cable.
- HarmonyOS (HDC): sets up `hdc fport tcp:19810 tcp:19810`, `tcp:19813 tcp:19813`,
  and `hdc rport tcp:19801 tcp:19801` for full-speed USB file/clipboard/control transfer.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any, Dict, List, Optional

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

CANDIDATE_ADB_PATHS = [
    r"D:\Tools\Android\platform-tools\adb.exe",
    r"C:\platform-tools\adb.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
]

CANDIDATE_HDC_PATHS = [
    r"D:\Apps\HarmonyOS-CLT\toolchains\hdc.EXE",
    r"D:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe",
    r"C:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe",
]


def find_adb() -> str:
    for p in CANDIDATE_ADB_PATHS:
        if p and os.path.isfile(p):
            return p
    return shutil.which("adb") or ""


def find_hdc() -> str:
    for p in CANDIDATE_HDC_PATHS:
        if p and os.path.isfile(p):
            return p
    return shutil.which("hdc") or ""


def _run(cmd: List[str], timeout: float = 8.0) -> tuple[int, str, str]:
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as e:
        return -1, "", str(e)


def list_adb_devices(adb_path: Optional[str] = None) -> List[str]:
    adb = adb_path or find_adb()
    if not adb:
        return []
    rc, out, _ = _run([adb, "devices"], timeout=5.0)
    if rc != 0:
        return []
    devs: List[str] = []
    for ln in out.splitlines()[1:]:
        parts = ln.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    return devs


def list_hdc_targets(hdc_path: Optional[str] = None) -> List[str]:
    hdc = hdc_path or find_hdc()
    if not hdc:
        return []
    rc, out, _ = _run([hdc, "list", "targets"], timeout=5.0)
    if rc != 0:
        return []
    return [ln.strip() for ln in out.splitlines() if ln.strip() and ln.strip() != "[Empty]"]


def get_usb_status() -> Dict[str, Any]:
    adb = find_adb()
    hdc = find_hdc()
    adb_devs = list_adb_devices(adb) if adb else []
    hdc_devs = list_hdc_targets(hdc) if hdc else []
    return {
        "ok": True,
        "adbAvailable": bool(adb),
        "hdcAvailable": bool(hdc),
        "adbDevices": adb_devs,
        "hdcDevices": hdc_devs,
        "androidUsb": [d for d in adb_devs if ":" not in d],
        "androidWifi": [d for d in adb_devs if ":" in d],
        "harmonyUsb": [d for d in hdc_devs if ":" not in d],
    }


def setup_usb_forwarding(
    http_port: int = 19801,
    https_port: int = 19802,
    harmony_http_port: int = 19810,
    harmony_ctrl_port: int = 19813,
) -> Dict[str, Any]:
    adb = find_adb()
    hdc = find_hdc()
    adb_devs = list_adb_devices(adb) if adb else []
    hdc_devs = list_hdc_targets(hdc) if hdc else []

    android_ok: List[str] = []
    harmony_ok: List[str] = []
    errors: List[str] = []

    adb_usb_devs = [d for d in adb_devs if ":" not in d]
    hdc_usb_devs = [d for d in hdc_devs if ":" not in d]

    if not adb and not hdc:
        errors.append("本机未检测到 ADB 或 HDC 驱动工具（如需 USB 直连，请先安装 Android Platform-Tools 或鸿蒙命令行工具）")

    for dev in adb_usb_devs:
        rc1, _, err1 = _run([adb, "-s", dev, "reverse", f"tcp:{http_port}", f"tcp:{http_port}"])
        rc2, _, err2 = _run([adb, "-s", dev, "reverse", f"tcp:{https_port}", f"tcp:{https_port}"])
        if rc1 == 0 and rc2 == 0:
            android_ok.append(dev)
        elif rc1 == 0:
            android_ok.append(dev)
            errors.append(f"ADB {dev} HTTPS({https_port}) 转发失败: {err2}")
        else:
            errors.append(f"ADB {dev}: {err1 or err2}")

    # Only forward the primary USB HarmonyOS device to local 19810/19813 to avoid port collision
    if len(hdc_usb_devs) > 1:
        errors.append(f"检测到 {len(hdc_usb_devs)} 台鸿蒙 USB 设备，已自动仅转发第一台 ({hdc_usb_devs[0]}) 以避免本地端口冲突")
    for dev in hdc_usb_devs[:1]:
        rc1, _, err1 = _run([hdc, "-t", dev, "fport", f"tcp:{harmony_http_port}", f"tcp:{harmony_http_port}"])
        _run([hdc, "-t", dev, "fport", f"tcp:{harmony_ctrl_port}", f"tcp:{harmony_ctrl_port}"])
        _run([hdc, "-t", dev, "rport", f"tcp:{http_port}", f"tcp:{http_port}"])
        if rc1 == 0:
            harmony_ok.append(dev)
        else:
            errors.append(f"HDC {dev}: {err1}")

    return {
        "ok": bool(android_ok or harmony_ok),
        "adbAvailable": bool(adb),
        "hdcAvailable": bool(hdc),
        "androidForwarded": android_ok,
        "harmonyForwarded": harmony_ok,
        "androidUrl": f"http://127.0.0.1:{http_port}",
        "androidHttpsUrl": f"https://127.0.0.1:{https_port}",
        "harmonyHost": "127.0.0.1",
        "harmonyPort": harmony_http_port,
        "errors": errors,
    }
