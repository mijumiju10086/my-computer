"""Extracted PowerShell install script builder for Virtual Display Driver (M-06).

Split out from vdd_manager.py to keep the driver manager concise and readable.
"""
from __future__ import annotations

import os
import pathlib
from typing import Callable, Iterable, Optional


def build_vdd_install_script(
    *,
    restrict_vdd_acl: Callable[[pathlib.Path], None],
    bundled_vdd_zip: Callable[[], Optional[pathlib.Path]],
    verify_bundled_vdd_zip: Callable[[pathlib.Path], bool],
    pinned_zip_sha: str,
    pinned_cat_sha: str,
    pinned_dll_sha: str,
    pinned_inf_sha: str,
    pinned_xml_sha: str,
    cert_thumbprints: Iterable[str],
) -> pathlib.Path:
    custom = os.environ.get("MYCOMPUTER_DATA_DIR", "").strip()
    if custom:
        vdd_dir = pathlib.Path(custom) / "vdd"
    else:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        vdd_dir = pathlib.Path(base) / "MyComputer" / "vdd"
    vdd_dir.mkdir(parents=True, exist_ok=True)
    restrict_vdd_acl(vdd_dir)
    script_path = vdd_dir / "install_open_vdd.ps1"
    bundled = bundled_vdd_zip()
    if bundled is None or not verify_bundled_vdd_zip(bundled):
        raise ValueError("内置虚拟屏驱动包完整性校验失败 (SHA-256 不匹配)")
    bundled_str = str(bundled).replace("'", "''")
    log_str = str(vdd_dir / "install.log").replace("'", "''")
    exit_str = str(vdd_dir / "install_exit.json").replace("'", "''")
    pinned_zip_sha = pinned_zip_sha
    pinned_cat_sha = pinned_cat_sha
    pinned_dll_sha = pinned_dll_sha
    pinned_inf_sha = pinned_inf_sha
    pinned_xml_sha = pinned_xml_sha
    pinned_cert_tp = next(iter(cert_thumbprints))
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
            try {{
                $matches = $st.Certificates | Where-Object {{ $_.Thumbprint -eq $importedCert.Thumbprint }}
                foreach ($mc in $matches) {{
                    $st.Remove($mc)
                }}
            }} finally {{
                $st.Close()
            }}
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
    restrict_vdd_acl(script_path)
    return script_path

