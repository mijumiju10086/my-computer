"""
My Computer — Open-Source Virtual Display Driver (VDD) Manager & Auto-Restore.

Pure Python stdlib only. Strictly silent (zero audio APIs).
Manages MIT-licensed open-source Virtual Display Driver detection, one-click
UAC-elevated install/enable/disable, and automatic single-screen restoration
when the tablet secondary display disconnects (preventing lost cursors).
"""

from __future__ import annotations

import json
import os
import pathlib
import platform
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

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


def _config_path() -> pathlib.Path:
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
    except Exception:
        pass


def set_auto_restore(enabled: bool) -> bool:
    global _AUTO_RESTORE_ENABLED
    with _STATE_LOCK:
        _AUTO_RESTORE_ENABLED = bool(enabled)
    try:
        _config_path().write_text(
            json.dumps({"autoRestoreOnDisconnect": _AUTO_RESTORE_ENABLED}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
    return _AUTO_RESTORE_ENABLED


_load_config()


def _query_pnp_display_devices() -> List[Dict[str, str]]:
    if not IS_WINDOWS:
        return []
    cmd = [
        "powershell",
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

    if extended_active:
        hint = f"已检测到 {mon_count} 块活跃屏幕，可直接在平板端切换到第二屏作为独立拓展桌面。"
    elif open_installed:
        hint = "已检测到开源虚拟扩展屏驱动，点击「开启拓展屏」即可点亮独立第二桌面。"
    elif third_party_devs:
        names = "、".join(sorted({d["name"] for d in third_party_devs if d.get("name")}))
        hint = (
            f"当前仅检测到 1 块活跃屏幕。本机虽有 {names}，但它们是第三方私有按需驱动（当前未挂载虚拟显示器）。"
            "点击「一键安装开源虚拟屏驱动（需 UAC 授权）」或外接显示器即可启用真正的独立拓展屏。"
        )
    else:
        hint = (
            "当前仅检测到 1 块活跃屏幕。点击「一键安装开源虚拟屏驱动（需 UAC 授权）」"
            "（MIT 开源 Virtual Display Driver）或接入外接显示器即可开启真实拓展屏。"
        )

    with _STATE_LOCK:
        auto_restore = _AUTO_RESTORE_ENABLED
        ext_by_app = _EXTENDED_BY_APP

    return {
        "ok": True,
        "activeMonitorCount": mon_count,
        "extendedActive": extended_active,
        "monitors": monitors,
        "openVddInstalled": open_installed,
        "openVddEnabled": bool(open_ok and extended_active),
        "openVddDevices": open_vdd_devs,
        "thirdPartyAdapters": third_party_devs,
        "autoRestoreOnDisconnect": auto_restore,
        "extendedByApp": ext_by_app,
        "hint": hint,
    }


def _write_vdd_install_script() -> pathlib.Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    vdd_dir = pathlib.Path(base) / "MyComputer" / "vdd"
    vdd_dir.mkdir(parents=True, exist_ok=True)
    script_path = vdd_dir / "install_open_vdd.ps1"
    ps_code = r'''
$ErrorActionPreference = "Stop"
Write-Host "=== My Computer: MIT 开源虚拟拓展屏驱动 (Virtual Display Driver) 安装助手 ===" -ForegroundColor Cyan
$workDir = Join-Path $env:LOCALAPPDATA "MyComputer\vdd"
New-Item -ItemType Directory -Force -Path $workDir | Out-Null

# 1. Check if already installed
$existing = Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Where-Object {
    $_.FriendlyName -match 'Virtual Display Driver|IddSampleDriver|Mtt|Sudo' -and
    $_.FriendlyName -notmatch 'Todesk|GameViewer|Xiaomi'
}
if ($existing) {
    Write-Host "检测到已安装的开源虚拟屏驱动，正在启用并切换到扩展模式..." -ForegroundColor Green
    $existing | ForEach-Object { Enable-PnpDevice -InstanceId $_.InstanceId -Confirm:$false -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
    & DisplaySwitch.exe /extend
    Write-Host "完成！请返回 My Computer 查看拓展屏。" -ForegroundColor Green
    Start-Sleep -Seconds 2
    exit 0
}

# 2. Download latest official MIT Virtual-Display-Driver release from GitHub
Write-Host "正在从 GitHub 获取官方 MIT 开源 Virtual-Display-Driver 最新版本..." -ForegroundColor Yellow
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$apiUrl = "https://api.github.com/repos/VirtualDrivers/Virtual-Display-Driver/releases/latest"
try {
    $rel = Invoke-RestMethod -Uri $apiUrl -Headers @{ "User-Agent" = "MyComputer-VDD-Setup" } -TimeoutSec 20
    $asset = $rel.assets | Where-Object { $_.name -match '\.exe$' -or $_.name -match 'x64.*\.zip$' } | Select-Object -First 1
    if (-not $asset) {
        $asset = $rel.assets | Where-Object { $_.name -match '\.zip$' } | Select-Object -First 1
    }
    if (-not $asset) { throw "未在 Release 中找到安装包资源" }
    $outFile = Join-Path $workDir $asset.name
    Write-Host "正在下载: $($asset.name) ..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $outFile -UseBasicParsing -TimeoutSec 120
    if ($outFile -match '\.exe$') {
        Write-Host "正在启动官方安装程序..." -ForegroundColor Green
        Start-Process -FilePath $outFile -Wait
    } else {
        $extractDir = Join-Path $workDir "extracted"
        if (Test-Path $extractDir) { Remove-Item -Recurse -Force $extractDir }
        Expand-Archive -Path $outFile -DestinationPath $extractDir -Force
        $inf = Get-ChildItem -Path $extractDir -Recurse -Filter "*.inf" | Select-Object -First 1
        if ($inf) {
            Write-Host "正在通过 pnputil 注册驱动: $($inf.FullName)" -ForegroundColor Green
            & pnputil.exe /add-driver $inf.FullName /install
        }
        $setupExe = Get-ChildItem -Path $extractDir -Recurse -Filter "*.exe" | Where-Object { $_.Name -match 'install|setup|vdd' } | Select-Object -First 1
        if ($setupExe) {
            Start-Process -FilePath $setupExe.FullName -Wait
        }
    }
    Start-Sleep -Seconds 2
    & DisplaySwitch.exe /extend
    Write-Host "安装完成并已请求切换扩展显示模式！若桌面未出现第二屏，请在 Windows 显示设置中选择「扩展这些显示器」。" -ForegroundColor Green
} catch {
    Write-Host "自动下载失败: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "正在为您打开官方开源发布页，您可手动下载安装后点 My Computer「刷新」：" -ForegroundColor Yellow
    Start-Process "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/latest"
}
Write-Host "按任意键关闭窗口..."
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
'''
    script_path.write_text(ps_code.strip() + "\n", encoding="utf-8-sig")
    return script_path


def install_vdd_uac() -> Dict[str, Any]:
    """Launch UAC-elevated MIT Virtual Display Driver installer helper."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "仅支持 Windows 系统"}
    try:
        script = _write_vdd_install_script()
        ps_cmd = (
            f"Start-Process powershell -Verb RunAs -ArgumentList "
            f"'-NoProfile -ExecutionPolicy Bypass -File \"{str(script)}\"'"
        )
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            creationflags=CREATE_NO_WINDOW,
        )
        return {
            "ok": True,
            "launched": True,
            "script": str(script),
            "message": "已在电脑端弹出 UAC 管理员授权窗口，确认后将自动安装 MIT 开源虚拟拓展屏驱动。",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def enable_extend_display() -> Dict[str, Any]:
    """Try to enable extended display; verifies real active monitor count >= 2."""
    global _EXTENDED_BY_APP
    if not IS_WINDOWS:
        return {"ok": False, "extended": False, "error": "仅支持 Windows 系统"}
    try:
        from screen_stream import list_monitors
        subprocess.Popen(["DisplaySwitch.exe", "/extend"], creationflags=CREATE_NO_WINDOW)
        time.sleep(0.6)
        mons = list_monitors(force_refresh=True)
        if len(mons) >= 2:
            with _STATE_LOCK:
                _EXTENDED_BY_APP = True
            return {
                "ok": True,
                "extended": True,
                "monitors": mons,
                "message": f"已开启拓展屏（当前共 {len(mons)} 块活跃屏幕）",
            }
        st = get_vdd_status(monitors=mons)
        if st.get("openVddInstalled") and st.get("openVddDevices"):
            ids = [d["instanceId"] for d in st["openVddDevices"] if d.get("instanceId")]
            if ids:
                ps_enable = "; ".join(
                    f"Enable-PnpDevice -InstanceId '{i}' -Confirm:$false -ErrorAction SilentlyContinue"
                    for i in ids
                ) + "; Start-Sleep -Milliseconds 800; DisplaySwitch.exe /extend"
                subprocess.Popen(
                    [
                        "powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
                        f"Start-Process powershell -Verb RunAs -WindowStyle Hidden -ArgumentList '-NoProfile -Command \"{ps_enable}\"'",
                    ],
                    creationflags=CREATE_NO_WINDOW,
                )
                return {
                    "ok": False,
                    "extended": False,
                    "uacPrompted": True,
                    "monitors": mons,
                    "error": "已请求管理员权限启用虚拟拓展屏驱动，请在电脑端确认 UAC 弹窗后稍等 2 秒再刷新。",
                }
        return {
            "ok": False,
            "extended": False,
            "monitors": mons,
            "error": st.get("hint") or "未检测到第 2 块活跃屏幕，拓展屏未生效。",
        }
    except Exception as exc:
        return {"ok": False, "extended": False, "error": str(exc)}


def restore_single_display() -> Dict[str, Any]:
    """Restore Windows to single primary display (/internal) so cursor is never lost."""
    global _EXTENDED_BY_APP
    if not IS_WINDOWS:
        return {"ok": False, "error": "仅支持 Windows 系统"}
    try:
        subprocess.Popen(["DisplaySwitch.exe", "/internal"], creationflags=CREATE_NO_WINDOW)
        with _STATE_LOCK:
            _EXTENDED_BY_APP = False
        return {"ok": True, "message": "已恢复电脑单屏显示（仅主屏），避免鼠标移出屏幕"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _on_disconnect_grace_expired() -> None:
    with _STATE_LOCK:
        should_restore = _AUTO_RESTORE_ENABLED and _EXTENDED_BY_APP and _ACTIVE_EXT_STREAMS <= 0
    if should_restore:
        restore_single_display()


def notify_extended_stream_state(monitor_idx: int, connected: bool) -> None:
    """Track active tablet streams on secondary monitors and auto-restore on disconnect."""
    global _ACTIVE_EXT_STREAMS, _DISCONNECT_TIMER
    if monitor_idx <= 0:
        return
    with _STATE_LOCK:
        if connected:
            _ACTIVE_EXT_STREAMS += 1
            if _DISCONNECT_TIMER is not None:
                _DISCONNECT_TIMER.cancel()
                _DISCONNECT_TIMER = None
        else:
            _ACTIVE_EXT_STREAMS = max(0, _ACTIVE_EXT_STREAMS - 1)
            if _ACTIVE_EXT_STREAMS == 0 and _AUTO_RESTORE_ENABLED and _EXTENDED_BY_APP:
                if _DISCONNECT_TIMER is not None:
                    _DISCONNECT_TIMER.cancel()
                t = threading.Timer(12.0, _on_disconnect_grace_expired)
                t.daemon = True
                _DISCONNECT_TIMER = t
                t.start()
