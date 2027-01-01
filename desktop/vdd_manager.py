"""
My Computer — Open-Source Virtual Display Driver (VDD) Manager & Auto-Restore.

Pure Python stdlib only. Strictly silent (zero audio APIs).
Manages MIT-licensed open-source Virtual Display Driver detection, one-click
UAC-elevated install/enable/disable, and automatic single-screen restoration
when the tablet secondary display disconnects (preventing lost cursors).
"""

from __future__ import annotations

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
        except Exception:
            pass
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
    except Exception:
        pass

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
    except Exception:
        pass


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
                    except Exception:
                        pass
        except Exception:
            pass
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
    except OSError:
        pass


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
    except Exception:
        pass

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
    custom = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
    if custom:
        vdd_dir = pathlib.Path(custom) / "vdd"
    else:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        vdd_dir = pathlib.Path(base) / "MyComputer" / "vdd"
    vdd_dir.mkdir(parents=True, exist_ok=True)
    _restrict_vdd_acl(vdd_dir)
    script_path = vdd_dir / "install_open_vdd.ps1"
    bundled = _bundled_vdd_zip()
    if bundled is None or not _verify_bundled_vdd_zip(bundled):
        raise ValueError("内置虚拟屏驱动包完整性校验失败 (SHA-256 不匹配)")
    bundled_str = str(bundled).replace("'", "''")
    log_str = str(vdd_dir / "install.log").replace("'", "''")
    exit_str = str(vdd_dir / "install_exit.json").replace("'", "''")
    pinned_zip_sha = _BUNDLED_VDD_ZIP_SHA256
    pinned_cat_sha = _BUNDLED_VDD_CAT_SHA256
    pinned_dll_sha = _BUNDLED_VDD_DLL_SHA256
    pinned_inf_sha = _BUNDLED_VDD_INF_SHA256
    pinned_xml_sha = _BUNDLED_VDD_XML_SHA256
    pinned_cert_tp = next(iter(_BUNDLED_VDD_CERT_THUMBPRINTS))
    ps_code = f'''
$ErrorActionPreference = "Stop"
try {{ [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 }} catch {{ }}
$OutputEncoding = [System.Text.Encoding]::UTF8
$logFile = '{log_str}'
$exitFile = '{exit_str}'
$scriptExitCode = 1
$scriptExitMsg = "incomplete"
function Log([string]$m) {{
    $ts = Get-Date -Format "HH:mm:ss"
    Add-Content -Path $logFile -Value "[$ts] $m" -Encoding UTF8 -ErrorAction SilentlyContinue
}}
function Write-ExitStatus([int]$code, [string]$msg, $certRollbackOk = $null, [bool]$driverStoreDeleted = $false, [string]$oemInfName = $null, $displaySwitchExitCode = $null) {{
    $script:scriptExitCode = $code
    $script:scriptExitMsg = $msg
    try {{
        $obj = [ordered]@{{
            exitCode = $code
            message = $msg
            certRollbackOk = $certRollbackOk
            driverStoreDeleted = $driverStoreDeleted
            oemInf = $oemInfName
            displaySwitchExitCode = $displaySwitchExitCode
            updatedAt = (Get-Date).ToString("o")
        }}
        $exitTmp = "$exitFile.$([System.Guid]::NewGuid().ToString('N')).tmp"
        try {{
            [System.IO.File]::WriteAllText($exitTmp, ($obj | ConvertTo-Json -Compress), (New-Object System.Text.UTF8Encoding($false)))
            Move-Item -LiteralPath $exitTmp -Destination $exitFile -Force
        }} finally {{
            if (Test-Path -LiteralPath $exitTmp) {{ Remove-Item -LiteralPath $exitTmp -Force -ErrorAction SilentlyContinue }}
        }}
    }} catch {{ }}
}}
function Invoke-ExeWithTimeout([string]$exePath, [string]$arguments, [int]$timeoutSec = 60) {{
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exePath
    $psi.Arguments = $arguments
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    try {{
        [void]$p.Start()
        $outTask = try {{ $p.StandardOutput.ReadToEndAsync() }} catch {{ $null }}
        $errTask = try {{ $p.StandardError.ReadToEndAsync() }} catch {{ $null }}
        if (-not $p.WaitForExit($timeoutSec * 1000)) {{
            $pidToKill = try {{ $p.Id }} catch {{ $null }}
            if ($pidToKill) {{
                try {{
                    $tkSysDir = if (-not [string]::IsNullOrWhiteSpace([Environment]::SystemDirectory)) {{ [Environment]::SystemDirectory.Trim() }} else {{ Join-Path $(if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {{ $env:SystemRoot.Trim() }} else {{ 'C:\\Windows' }}) 'System32' }}
                    $tk = Join-Path $tkSysDir 'taskkill.exe'
                    if (Test-Path -LiteralPath $tk) {{
                        $tkPsi = New-Object System.Diagnostics.ProcessStartInfo($tk, "/PID $pidToKill /T /F")
                        $tkPsi.CreateNoWindow = $true
                        $tkPsi.UseShellExecute = $false
                        $tkP = [System.Diagnostics.Process]::Start($tkPsi)
                        if ($tkP) {{ try {{ [void]$tkP.WaitForExit(3000) }} finally {{ $tkP.Dispose() }} }}
                    }}
                }} catch {{ }}
            }}
            try {{ if (-not $p.HasExited) {{ $p.Kill() }} }} catch {{ }}
            return @{{ ExitCode = -1; Output = "TIMEOUT after ${{timeoutSec}}s"; StdErr = "" }}
        }}
        $p.WaitForExit()
        $stdout = if ($outTask) {{ try {{ $outTask.Result }} catch {{ "" }} }} else {{ "" }}
        $stderr = if ($errTask) {{ try {{ $errTask.Result }} catch {{ "" }} }} else {{ "" }}
        return @{{ ExitCode = $p.ExitCode; Output = ($stdout + "`n" + $stderr).Trim(); StdErr = $stderr }}
    }} finally {{
        try {{ $p.Dispose() }} catch {{ }}
    }}
}}
$sysDir = if (-not [string]::IsNullOrWhiteSpace([Environment]::SystemDirectory)) {{ [Environment]::SystemDirectory.Trim() }} else {{ Join-Path $(if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {{ $env:SystemRoot.Trim() }} else {{ 'C:\\Windows' }}) 'System32' }}
$pnputilExe = Join-Path $sysDir 'pnputil.exe'
$displaySwitchExe = Join-Path $sysDir 'DisplaySwitch.exe'
Log "Start bundled MIT VDD silent setup"

$vddLockCreated = $false
$vddLock = $null
$vddLockSec = New-Object System.Security.AccessControl.MutexSecurity
$vddLockSec.AddAccessRule((New-Object System.Security.AccessControl.MutexAccessRule((New-Object System.Security.Principal.SecurityIdentifier([System.Security.Principal.WellKnownSidType]::AuthenticatedUserSid, $null)), 'Modify,Synchronize', 'Allow')))
$vddLockSec.AddAccessRule((New-Object System.Security.AccessControl.MutexAccessRule((New-Object System.Security.Principal.SecurityIdentifier([System.Security.Principal.WellKnownSidType]::BuiltinAdministratorsSid, $null)), 'FullControl', 'Allow')))
$vddLockSec.AddAccessRule((New-Object System.Security.AccessControl.MutexAccessRule((New-Object System.Security.Principal.SecurityIdentifier([System.Security.Principal.WellKnownSidType]::LocalSystemSid, $null)), 'FullControl', 'Allow')))
try {{
    $vddLock = New-Object System.Threading.Mutex($false, 'Global\\MyComputer_VddInstall_v1', [ref]$vddLockCreated, $vddLockSec)
}} catch [System.UnauthorizedAccessException] {{
    Log "Global VDD lock access denied; trying OpenExisting..."
    try {{
        $vddLock = [System.Threading.Mutex]::OpenExisting('Global\\MyComputer_VddInstall_v1', [System.Security.AccessControl.MutexRights]::Modify -bor [System.Security.AccessControl.MutexRights]::Synchronize)
    }} catch [System.Threading.WaitHandleCannotBeOpenedException] {{
        Log "Global VDD lock does not exist; falling back to Local mutex"
        $vddLock = New-Object System.Threading.Mutex($false, 'Local\\MyComputer_VddInstall_v1', [ref]$vddLockCreated)
    }} catch {{
        Log "Global VDD lock OpenExisting failed (fail-closed): $($_.Exception.Message)"
        Write-ExitStatus 7 "VDD mutex access error: $($_.Exception.Message)" $null $false $null $null
        exit 7
    }}
}}
$vddLockAcquired = $false
try {{
    try {{
        $vddLockAcquired = $vddLock.WaitOne(0)
    }} catch [System.Threading.AbandonedMutexException] {{
        Log "Recovered abandoned Global/Local VDD lock mutex"
        $vddLockAcquired = $true
    }}
    if (-not $vddLockAcquired) {{
        Log "Another VDD install is already running; aborting."
        Write-ExitStatus 7 "Another VDD install is already running"
        exit 7
    }}

$existing = Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Where-Object {{
    $_.FriendlyName -match 'Virtual Display Driver|IddSampleDriver|\\bMttVDD\\b|\\bSudoVDA\\b|SudoMaker' -and
    $_.FriendlyName -notmatch 'Todesk|GameViewer|Xiaomi'
}}
if ($existing) {{
    Log "Existing open VDD detected; enabling..."
    $existing | ForEach-Object {{ Enable-PnpDevice -InstanceId $_.InstanceId -Confirm:$false -ErrorAction SilentlyContinue }}
    Start-Sleep -Milliseconds 800
    $dsRes = Invoke-ExeWithTimeout -exePath $displaySwitchExe -arguments '/extend' -timeoutSec 10
    $dsCode = $dsRes.ExitCode
    Log "Done enabling existing VDD (DisplaySwitch exit=$dsCode): $($dsRes.Output)"
    if ($dsCode -ne 0) {{
        Write-ExitStatus 10 "Existing open VDD enabled but DisplaySwitch /extend exited $dsCode" $null $false $null $dsCode
        exit 10
    }}
    Write-ExitStatus 0 "Existing open VDD enabled" $null $false $null $dsCode
    exit 0
}}

$zipPath = '{bundled_str}'
if (-not $zipPath -or -not (Test-Path $zipPath)) {{
    Log "Bundled zip missing: $zipPath"
    Write-ExitStatus 2 "Bundled zip missing"
    exit 2
}}
$actualZipHash = (Get-FileHash -Algorithm SHA256 -Path $zipPath).Hash.ToUpperInvariant()
if ($actualZipHash -ne '{pinned_zip_sha}') {{
    Log "Bundled zip SHA-256 mismatch: $actualZipHash"
    Write-ExitStatus 3 "Bundled zip SHA-256 mismatch"
    exit 3
}}

$targetDir = 'C:\\VirtualDisplayDriver'
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
$icaclsExe = Join-Path $sysDir 'icacls.exe'
if (-not (Test-Path -LiteralPath $icaclsExe)) {{
    Log "System32 icacls.exe missing: $icaclsExe"
    Write-ExitStatus 11 "System32 icacls.exe missing"
    exit 11
}}
$icaclsRes = Invoke-ExeWithTimeout -exePath $icaclsExe -arguments "`"$targetDir`" /inheritance:r /grant:r `"*S-1-5-18:(OI)(CI)F`" `"*S-1-5-32-544:(OI)(CI)F`"" -timeoutSec 15
$icaclsRc = $icaclsRes.ExitCode
if ($icaclsRc -ne 0) {{
    Log "icacls ACL restriction failed (exit=$icaclsRc): $($icaclsRes.Output)"
    Write-ExitStatus 11 "icacls failed (exit=$icaclsRc)"
    exit 11
}}
Expand-Archive -Path $zipPath -DestinationPath $targetDir -Force
Log "Extracted bundled VDD to $targetDir"

# Trust pinned driver catalog certificate only after mandatory exact thumbprint match
$importedStores = New-Object System.Collections.Generic.List[string]
$importedCert = $null
function Rollback-ImportedCerts {{
    if (-not $importedCert -or $importedStores.Count -eq 0) {{ return $true }}
    $allOk = $true
    foreach ($sn in $importedStores) {{
        try {{
            $st = New-Object System.Security.Cryptography.X509Certificates.X509Store($sn, 'LocalMachine')
            $st.Open('ReadWrite')
            $matches = $st.Certificates | Where-Object {{ $_.Thumbprint -eq $importedCert.Thumbprint }}
            foreach ($mc in $matches) {{
                $st.Remove($mc)
            }}
            $st.Close()
            Log "Rolled back signer cert from LocalMachine\\$sn"
        }} catch {{
            $allOk = $false
            Log "Cert rollback warning for LocalMachine\\$sn : $($_.Exception.Message)"
        }}
    }}
    $importedStores.Clear()
    return $allOk
}}

$catFile = Join-Path $targetDir 'MttVDD.cat'
if (-not (Test-Path $catFile)) {{
    Log "Missing mandatory driver catalog: $catFile"
    Write-ExitStatus 4 "Missing mandatory driver catalog"
    exit 4
}}
$actualCatHash = (Get-FileHash -Algorithm SHA256 -Path $catFile).Hash.ToUpperInvariant()
if ($actualCatHash -ne '{pinned_cat_sha}') {{
    Log "Driver catalog SHA-256 mismatch: $actualCatHash"
    Write-ExitStatus 4 "Driver catalog SHA-256 mismatch"
    exit 4
}}
try {{
    $sig = Get-AuthenticodeSignature -FilePath $catFile
    if (-not $sig -or -not $sig.SignerCertificate) {{
        Log "Driver catalog missing SignerCertificate (status=$($sig.Status))"
        Write-ExitStatus 4 "Driver catalog missing SignerCertificate"
        exit 4
    }}
    $cert = $sig.SignerCertificate
    $tp = ($cert.Thumbprint -replace '\\s+', '').ToUpperInvariant()
    if ($tp -ne '{pinned_cert_tp}') {{
        Log "Rejected unexpected driver cert thumbprint: $tp"
        Write-ExitStatus 4 "Unexpected driver cert thumbprint"
        exit 4
    }}
    $importedCert = $cert
    foreach ($storeName in @('TrustedPublisher', 'Root')) {{
        $store = New-Object System.Security.Cryptography.X509Certificates.X509Store($storeName, 'LocalMachine')
        $store.Open('ReadWrite')
        if (-not ($store.Certificates | Where-Object {{ $_.Thumbprint -eq $cert.Thumbprint }})) {{
            $store.Add($cert)
            $importedStores.Add($storeName)
            Log "Imported pinned signer cert into LocalMachine\\$storeName"
        }}
        $store.Close()
    }}
    $sig = Get-AuthenticodeSignature -FilePath $catFile
    if (-not $sig -or $sig.Status -ne 'Valid') {{
        Log "Driver catalog signature invalid after pinned cert import (status=$($sig.Status))"
        $rbOk = Rollback-ImportedCerts
        Write-ExitStatus 4 "Driver catalog signature invalid after import (certRollbackOk=$rbOk)"
        exit 4
    }}
}} catch {{
    Log "Mandatory driver catalog validation failed: $($_.Exception.Message)"
    $rbOk = Rollback-ImportedCerts
    Write-ExitStatus 4 "Catalog validation failed (certRollbackOk=$rbOk)"
    exit 4
}}

$pinnedFiles = @(
    @{{ Name = 'MttVDD.inf'; Hash = '{pinned_inf_sha}'; Label = 'Driver INF' }},
    @{{ Name = 'MttVDD.dll'; Hash = '{pinned_dll_sha}'; Label = 'Driver DLL' }},
    @{{ Name = 'vdd_settings.xml'; Hash = '{pinned_xml_sha}'; Label = 'Driver XML' }}
)
foreach ($pf in $pinnedFiles) {{
    $fp = Join-Path $targetDir $pf.Name
    if (-not (Test-Path $fp)) {{
        Log "Missing mandatory $($pf.Label): $fp"
        $rbOk = Rollback-ImportedCerts
        Write-ExitStatus 5 "Missing $($pf.Label) (certRollbackOk=$rbOk)"
        exit 5
    }}
    $ah = (Get-FileHash -Algorithm SHA256 -Path $fp).Hash.ToUpperInvariant()
    if ($ah -ne $pf.Hash) {{
        Log "$($pf.Label) SHA-256 mismatch: $ah"
        $rbOk = Rollback-ImportedCerts
        Write-ExitStatus 5 "$($pf.Label) SHA-256 mismatch (certRollbackOk=$rbOk)"
        exit 5
    }}
}}
$infPath = Join-Path $targetDir 'MttVDD.inf'
$preExistingOemInfs = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$enumOk = $false
try {{
    $enumRes = Invoke-ExeWithTimeout -exePath $pnputilExe -arguments '/enum-drivers' -timeoutSec 20
    if ($enumRes.ExitCode -eq 0) {{
        $enumOk = $true
        foreach ($m in [regex]::Matches($enumRes.Output, '(oem\\d+\\.inf)', 'IgnoreCase')) {{
            [void]$preExistingOemInfs.Add($m.Groups[1].Value)
        }}
    }} else {{
        Log "pnputil /enum-drivers failed (exit=$($enumRes.ExitCode)); auto-delete guard will fail closed."
    }}
}} catch {{
    Log "pnputil /enum-drivers threw: $($_.Exception.Message); auto-delete guard will fail closed."
}}
$pnpRes = Invoke-ExeWithTimeout -exePath $pnputilExe -arguments "/add-driver `"$infPath`" /install" -timeoutSec 60
$pnpCode = $pnpRes.ExitCode
$pnpOut = $pnpRes.Output
Log "pnputil (exit=$pnpCode): $pnpOut"
$oemInf = $null
$oemCandidates = @([regex]::Matches($pnpOut, '(oem\\d+\\.inf)', 'IgnoreCase') | ForEach-Object {{ $_.Groups[1].Value }} | Select-Object -Unique)
if (-not $enumOk) {{
    Log "Skipping DriverStore delete-on-failure tracking because pre-existing driver enumeration failed (fail-closed)."
}} elseif ($oemCandidates.Count -eq 1) {{
    $cand = $oemCandidates[0]
    if (-not $preExistingOemInfs.Contains($cand)) {{
        $oemInf = $cand
    }} else {{
        Log "Published driver $cand already existed prior to this run; skipping delete-on-failure guard."
    }}
}} elseif ($oemCandidates.Count -gt 1) {{
    Log "Multiple OEM INFs matched in pnputil output ($($oemCandidates -join ', ')); skipping auto-delete guard (fail-closed)."
}}
$pnpRebootRequired = ($pnpCode -eq 3010)
if ($pnpCode -ne 0 -and -not $pnpRebootRequired) {{
    Log "pnputil failed with exit code $pnpCode"
    $dsDeleted = $false
    if ($oemInf) {{
        $delRes = Invoke-ExeWithTimeout -exePath $pnputilExe -arguments "/delete-driver $oemInf /uninstall /force" -timeoutSec 30
        $delCode = $delRes.ExitCode
        $dsDeleted = ($delCode -eq 0)
        Log "pnputil failure cleanup ($oemInf, exit=$delCode): $($delRes.Output)"
    }}
    $rbOk = Rollback-ImportedCerts
    Write-ExitStatus 6 "pnputil failed (exit=$pnpCode)" $rbOk $dsDeleted $oemInf $null
    exit 6
}}
if ($pnpRebootRequired) {{
    Log "pnputil returned 3010 (reboot required); continuing device registration."
}}

# Create root-enumerated Display device node (Root\\MttVDD) and bind MttVDD.inf without external devcon
$csCode = @"
using System;
using System.Runtime.InteropServices;

public static class VddDevInstaller {{
    static readonly Guid GUID_DEVCLASS_DISPLAY = new Guid("4d36e968-e325-11ce-bfc1-08002be10318");
    const uint SPDRP_HARDWAREID = 0x00000001;
    const uint DIF_REGISTERDEVICE = 0x00000019;
    const uint INSTALLFLAG_FORCE = 0x00000001;

    [StructLayout(LayoutKind.Sequential)]
    struct SP_DEVINFO_DATA {{
        public uint cbSize;
        public Guid ClassGuid;
        public uint DevInst;
        public IntPtr Reserved;
    }}

    [DllImport("setupapi.dll", SetLastError = true)]
    static extern IntPtr SetupDiCreateDeviceInfoList(ref Guid ClassGuid, IntPtr hwndParent);

    [DllImport("setupapi.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool SetupDiCreateDeviceInfoW(
        IntPtr DeviceInfoSet, string DeviceName, ref Guid ClassGuid,
        string DeviceDescription, IntPtr hwndParent, uint CreationFlags, ref SP_DEVINFO_DATA DeviceInfoData);

    [DllImport("setupapi.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool SetupDiSetDeviceRegistryPropertyW(
        IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, uint Property, byte[] PropertyBuffer, uint PropertyBufferSize);

    [DllImport("setupapi.dll", SetLastError = true)]
    static extern bool SetupDiCallClassInstaller(uint InstallFunction, IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData);

    [DllImport("setupapi.dll", SetLastError = true)]
    static extern bool SetupDiDestroyDeviceInfoList(IntPtr DeviceInfoSet);

    [DllImport("newdev.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool UpdateDriverForPlugAndPlayDevicesW(
        IntPtr hwndParent, string HardwareId, string FullInfPath, uint InstallFlags, out bool bRebootRequired);

    public static string Install(string hwId, string infPath) {{
        Guid g = GUID_DEVCLASS_DISPLAY;
        IntPtr infoSet = SetupDiCreateDeviceInfoList(ref g, IntPtr.Zero);
        if (infoSet == IntPtr.Zero || infoSet.ToInt64() == -1) return "CreateListFailed:" + Marshal.GetLastWin32Error();
        try {{
            SP_DEVINFO_DATA data = new SP_DEVINFO_DATA();
            data.cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA));
            if (!SetupDiCreateDeviceInfoW(infoSet, "Display", ref g, null, IntPtr.Zero, 1, ref data)) {{
                return "CreateDevFailed:" + Marshal.GetLastWin32Error();
            }}
            byte[] buf = System.Text.Encoding.Unicode.GetBytes(hwId + "\\0\\0");
            if (!SetupDiSetDeviceRegistryPropertyW(infoSet, ref data, SPDRP_HARDWAREID, buf, (uint)buf.Length)) {{
                return "SetHwIdFailed:" + Marshal.GetLastWin32Error();
            }}
            if (!SetupDiCallClassInstaller(DIF_REGISTERDEVICE, infoSet, ref data)) {{
                return "RegisterFailed:" + Marshal.GetLastWin32Error();
            }}
            bool reboot = false;
            if (!UpdateDriverForPlugAndPlayDevicesW(IntPtr.Zero, hwId, infPath, INSTALLFLAG_FORCE, out reboot)) {{
                return "UpdateDriverFailed:" + Marshal.GetLastWin32Error();
            }}
            return reboot ? "OK_REBOOT" : "OK";
        }} finally {{
            SetupDiDestroyDeviceInfoList(infoSet);
        }}
    }}
}}
"@
Add-Type -TypeDefinition $csCode -Language CSharp
$instRes = [VddDevInstaller]::Install('Root\\MttVDD', $infPath)
Log "VddDevInstaller: $instRes"
if ($instRes -ne 'OK' -and $instRes -ne 'OK_REBOOT') {{
    Log "VddDevInstaller failed: $instRes"
    $dsDeleted = $false
    if ($oemInf) {{
        $delRes = Invoke-ExeWithTimeout -exePath $pnputilExe -arguments "/delete-driver $oemInf /uninstall /force" -timeoutSec 30
        $delCode = $delRes.ExitCode
        $dsDeleted = ($delCode -eq 0)
        Log "DriverStore cleanup ($oemInf, exit=$delCode): $($delRes.Output)"
    }}
    $rbOk = Rollback-ImportedCerts
    Write-ExitStatus 8 "VddDevInstaller failed ($instRes)" $rbOk $dsDeleted $oemInf $null
    exit 8
}}
Start-Sleep -Seconds 1
$dsRes = Invoke-ExeWithTimeout -exePath $displaySwitchExe -arguments '/extend' -timeoutSec 10
$dsCode = $dsRes.ExitCode
Log "Requested DisplaySwitch /extend (exit=$dsCode): $($dsRes.Output)"
$finalMsg = if ($pnpRebootRequired) {{ "$instRes (REBOOT_REQUIRED)" }} else {{ $instRes }}
if ($dsCode -ne 0) {{
    Write-ExitStatus 10 "$finalMsg; DisplaySwitch /extend exited $dsCode" $null $false $oemInf $dsCode
    exit 10
}}
Write-ExitStatus 0 $finalMsg $null $false $oemInf $dsCode
}} catch {{
    $unhandled = $_.Exception.Message
    Log "Unhandled VDD setup exception: $unhandled"
    $dsDeleted = $false
    if ($oemInf) {{
        $delRes = Invoke-ExeWithTimeout -exePath $pnputilExe -arguments "/delete-driver $oemInf /uninstall /force" -timeoutSec 30
        $delCode = $delRes.ExitCode
        $dsDeleted = ($delCode -eq 0)
        Log "Unhandled cleanup ($oemInf, exit=$delCode): $($delRes.Output)"
    }}
    $rbOk = if (Get-Command Rollback-ImportedCerts -ErrorAction SilentlyContinue) {{ Rollback-ImportedCerts }} else {{ $true }}
    Write-ExitStatus 9 "Unhandled error: $unhandled" $rbOk $dsDeleted $oemInf $null
    exit 9
}} finally {{
    if ($vddLockAcquired) {{
        try {{ $vddLock.ReleaseMutex() }} catch {{ }}
    }}
    if ($vddLock) {{
        try {{ $vddLock.Dispose() }} catch {{ }}
    }}
}}
'''
    script_path.write_text(ps_code.strip() + "\n", encoding="utf-8-sig")
    _restrict_vdd_acl(script_path)
    return script_path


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
                except Exception:
                    pass
    except Exception:
        pass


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
            except Exception:
                pass

    t = threading.Thread(target=_loop, name="VddDisconnectWatchdog", daemon=True)
    t.start()


def _restore_on_exit() -> None:
    try:
        with _STATE_LOCK:
            auto_ok = _AUTO_RESTORE_ENABLED
            ext_by_app = _EXTENDED_BY_APP
        if auto_ok and (ext_by_app or has_active_virtual_display()) and not has_physical_external_monitor():
            restore_single_display()
    except Exception:
        pass


atexit.register(_restore_on_exit)
