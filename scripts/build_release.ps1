param(
    [switch]$NoSyncInstalled,
    [switch]$AllowStaleApk,
    [switch]$AllowStaleHarmony
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "[1/5] Syncing tablet.html single source of truth..."
$SrcTablet = Join-Path $Root "desktop\ui\tablet.html"
$DstTablet = Join-Path $Root "android_tablet\assets\tablet.html"
Copy-Item -Path $SrcTablet -Destination $DstTablet -Force

$h1 = (Get-FileHash $SrcTablet -Algorithm SHA256).Hash
$h2 = (Get-FileHash $DstTablet -Algorithm SHA256).Hash
if ($h1 -ne $h2) {
    throw "tablet.html hash mismatch after sync!"
}
Write-Host "  tablet.html SHA256: $h1"

$SrcTabletCss = Join-Path $Root "desktop\ui\tablet.css"
$DstTabletCss = Join-Path $Root "android_tablet\assets\tablet.css"
Copy-Item -Path $SrcTabletCss -Destination $DstTabletCss -Force
$hc1 = (Get-FileHash $SrcTabletCss -Algorithm SHA256).Hash
$hc2 = (Get-FileHash $DstTabletCss -Algorithm SHA256).Hash
if ($hc1 -ne $hc2) {
    throw "tablet.css hash mismatch after sync!"
}
Write-Host "  tablet.css SHA256: $hc1"

$IosWebDir = Join-Path $Root "ios\MyComputeriOS\Resources\Web"
if (Test-Path (Join-Path $Root "ios\MyComputeriOS")) {
    New-Item -ItemType Directory -Force -Path $IosWebDir | Out-Null
    Copy-Item -Path $SrcTablet -Destination (Join-Path $IosWebDir "tablet.html") -Force
    Copy-Item -Path $SrcTabletCss -Destination (Join-Path $IosWebDir "tablet.css") -Force
    $hi1 = (Get-FileHash (Join-Path $IosWebDir "tablet.html") -Algorithm SHA256).Hash
    $hi2 = (Get-FileHash (Join-Path $IosWebDir "tablet.css") -Algorithm SHA256).Hash
    if ($hi1 -ne $h1 -or $hi2 -ne $hc1) {
        throw "iOS tablet.html/tablet.css hash mismatch after sync!"
    }
    Write-Host "  iOS Web resources synced OK"
}

$ApkPath = Join-Path $Root "android_tablet\build\MyComputerTablet.apk"
if (Test-Path $ApkPath) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $apkStaleReason = $null
    $zip = $null
    try {
        $zip = [System.IO.Compression.ZipFile]::OpenRead($ApkPath)
    } catch [System.IO.InvalidDataException] {
        $apkStaleReason = "APK is unreadable/corrupt zip"
    }
    if ($zip) {
        try {
            $htmlEntry = $zip.GetEntry("assets/tablet.html")
            $cssEntry = $zip.GetEntry("assets/tablet.css")
            if (-not $cssEntry) {
                $apkStaleReason = "APK missing assets/tablet.css (built before CSS split)"
            } elseif (-not $htmlEntry) {
                $apkStaleReason = "APK missing assets/tablet.html"
            } else {
                $sha256 = [System.Security.Cryptography.SHA256]::Create()
                try {
                    $hs = $htmlEntry.Open()
                    try { $apkHtmlHash = ([System.BitConverter]::ToString($sha256.ComputeHash($hs)) -replace '-', '') } finally { $hs.Dispose() }
                    $cs = $cssEntry.Open()
                    try { $apkCssHash = ([System.BitConverter]::ToString($sha256.ComputeHash($cs)) -replace '-', '') } finally { $cs.Dispose() }
                } finally {
                    $sha256.Dispose()
                }
                if ($apkHtmlHash -ne $h1) {
                    $apkStaleReason = "APK assets/tablet.html SHA256 ($apkHtmlHash) != source ($h1)"
                } elseif ($apkCssHash -ne $hc1) {
                    $apkStaleReason = "APK assets/tablet.css SHA256 ($apkCssHash) != source ($hc1)"
                }
            }
        } finally {
            $zip.Dispose()
        }
    }
    if ($apkStaleReason) {
        if (-not $AllowStaleApk) {
            throw "Stale Android APK detected: $apkStaleReason. Rebuild via scripts\build_apk.ps1 or pass -AllowStaleApk for local desktop-only builds."
        }
        Write-Warning "ALLOWING STALE APK (-AllowStaleApk): $apkStaleReason"
    }
    Copy-Item -Path $ApkPath -Destination (Join-Path $Root "desktop\ui\MyComputerTablet.apk") -Force
    Copy-Item -Path $ApkPath -Destination (Join-Path $Root "MyComputerTablet.apk") -Force
    $apkHash = (Get-FileHash $ApkPath -Algorithm SHA256).Hash
    Write-Host "  MyComputerTablet.apk SHA256: $apkHash"
}

Write-Host "[2/5] Building My Computer.exe tray binary..."
$SysRoot = if ($env:SystemRoot) { $env:SystemRoot } else { "C:\Windows" }
$Csc = Join-Path $SysRoot "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $Csc)) {
    $Csc = Join-Path $SysRoot "Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path $Csc)) {
    throw "csc.exe not found under $SysRoot\Microsoft.NET\Framework*"
}
$OutExe = Join-Path $Root "My Computer.exe"
$IconPath = Join-Path $Root "desktop\MyComputer.ico"
$TrayCs = Join-Path $Root "desktop\MyComputerTray.cs"

$cscArgs = @(
    "/nologo",
    "/target:winexe",
    "/optimize+",
    "/out:$OutExe",
    "/win32icon:$IconPath",
    "/r:System.dll",
    "/r:System.Drawing.dll",
    "/r:System.Windows.Forms.dll",
    $TrayCs
)
& $Csc @cscArgs
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe build failed with exit code $LASTEXITCODE"
}
Write-Host "  Built: $OutExe ($((Get-Item $OutExe).Length) bytes)"

Write-Host "[3/5] Running full unit tests and AST static gates..."
$PyExe = $null
foreach ($cand in @("python", "python3")) {
    $cmds = Get-Command $cand -All -CommandType Application -ErrorAction SilentlyContinue
    foreach ($cmd in $cmds) {
        if ($cmd.Source -and ($cmd.Source -notmatch "WindowsApps\\python")) {
            $PyExe = $cmd.Source
            break
        }
    }
    if ($PyExe) { break }
}
if (-not $PyExe) {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $resolved = (& $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
        if ($resolved -and (Test-Path $resolved.Trim())) {
            $PyExe = $resolved.Trim()
        }
    }
}
if (-not $PyExe) {
    throw "No usable Python 3 interpreter found (python/python3/py -3)."
}
& $PyExe -m unittest discover -s (Join-Path $Root "desktop\tests") -p "test_*.py" -v
if ($LASTEXITCODE -ne 0) {
    throw "Unit tests failed with exit code $LASTEXITCODE"
}

Write-Host "[4/5] Packaging clean portable release zip..."
$VerMatch = Select-String -Path (Join-Path $Root "desktop\server.py") -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
$Version = if ($VerMatch) { $VerMatch.Matches[0].Groups[1].Value } else { "dev" }
$DistDir = Join-Path $Root "dist"
$StageDir = Join-Path $DistDir "MyComputer-v$Version-win64"
$ZipPath = Join-Path $DistDir "MyComputer-v$Version-win64.zip"

if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
New-Item -ItemType Directory -Path (Join-Path $StageDir "desktop\ui") -Force | Out-Null

Copy-Item $OutExe $StageDir
Copy-Item (Join-Path $Root "README.md") $StageDir
Get-ChildItem -LiteralPath $Root -File -Filter "*My Computer.bat" -ErrorAction SilentlyContinue | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination $StageDir -Force
}

Get-ChildItem (Join-Path $Root "desktop") -Filter "*.py" | Copy-Item -Destination (Join-Path $StageDir "desktop")
if (Test-Path (Join-Path $Root "desktop\mc_adb_grab.dex")) {
    Copy-Item (Join-Path $Root "desktop\mc_adb_grab.dex") (Join-Path $StageDir "desktop")
}
if (Test-Path (Join-Path $Root "desktop\vdd_bundle")) {
    Copy-Item -Path (Join-Path $Root "desktop\vdd_bundle") -Destination (Join-Path $StageDir "desktop\vdd_bundle") -Recurse -Force
}
Copy-Item $IconPath (Join-Path $StageDir "desktop")
Copy-Item (Join-Path $Root "desktop\ui\index.html") (Join-Path $StageDir "desktop\ui")
Copy-Item (Join-Path $Root "desktop\ui\tablet.html") (Join-Path $StageDir "desktop\ui")
Copy-Item (Join-Path $Root "desktop\ui\tablet.css") (Join-Path $StageDir "desktop\ui")
if (Test-Path (Join-Path $Root "desktop\ui\icon.png")) {
    Copy-Item (Join-Path $Root "desktop\ui\icon.png") (Join-Path $StageDir "desktop\ui")
}

if (Test-Path $ApkPath) {
    New-Item -ItemType Directory -Path (Join-Path $StageDir "android_tablet\build") -Force | Out-Null
    Copy-Item $ApkPath (Join-Path $StageDir "android_tablet\build")
    Copy-Item $ApkPath (Join-Path $StageDir "desktop\ui\MyComputerTablet.apk")
}

$EmbedRuntime = Join-Path $Root "runtime_cache\python-embed"
if (Test-Path (Join-Path $EmbedRuntime "pythonw.exe")) {
    Write-Host "  Bundling self-contained Python runtime..."
    $RuntimeDst = Join-Path $StageDir "runtime"
    Copy-Item -Path $EmbedRuntime -Destination $RuntimeDst -Recurse -Force
}

Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipPath -Force
Remove-Item -Recurse -Force $StageDir
Write-Host "  Portable zip ready: $ZipPath ($((Get-Item $ZipPath).Length) bytes)"

Write-Host "[5/5] Building standalone Windows Setup Installer (.exe)..."
$InstallerCs = Join-Path $Root "desktop\MyComputerInstaller.cs"
$SetupExe = Join-Path $DistDir "MyComputer-Setup-v$Version-win64.exe"
if (Test-Path $SetupExe) { Remove-Item -Force $SetupExe }
$instArgs = @(
    "/nologo",
    "/target:winexe",
    "/optimize+",
    "/out:$SetupExe",
    "/win32icon:$IconPath",
    "/r:System.dll",
    "/r:System.Drawing.dll",
    "/r:System.Windows.Forms.dll",
    "/r:System.IO.Compression.dll",
    "/r:System.IO.Compression.FileSystem.dll",
    "/resource:$ZipPath,MyComputerPayload.zip",
    $InstallerCs
)
& $Csc @instArgs
if ($LASTEXITCODE -ne 0) {
    throw "Installer csc.exe build failed with exit code $LASTEXITCODE"
}
Write-Host "  Setup installer ready: $SetupExe ($((Get-Item $SetupExe).Length) bytes)"

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
function Assert-NoReparsePointInPath([string]$targetPath, [string]$rootBoundary) {
    $curr = [System.IO.Path]::GetFullPath($targetPath)
    $rootFull = if ($rootBoundary) { [System.IO.Path]::GetFullPath($rootBoundary).TrimEnd('\') } else { $null }
    while ($curr) {
        if (Test-Path -LiteralPath $curr) {
            $item = Get-Item -LiteralPath $curr -Force
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "Refusing to write through symlink/junction/reparse point: $curr"
            }
        }
        if ($rootFull -and ($curr.TrimEnd('\') -ieq $rootFull)) {
            break
        }
        $parent = Split-Path -Parent $curr
        if (-not $parent -or ($parent -eq $curr)) {
            break
        }
        $curr = $parent
    }
}
function Replace-FileAtomic([string]$tmpPath, [string]$targetPath) {
    $clearedReadOnly = $false
    $replaced = $false
    $origAttrs = $null
    if ((Test-Path -LiteralPath $targetPath)) {
        $existingItem = Get-Item -LiteralPath $targetPath -Force
        if ($existingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "Refusing to replace symlink/reparse point: $targetPath"
        }
        if ($existingItem.Attributes -band [System.IO.FileAttributes]::ReadOnly) {
            $origAttrs = $existingItem.Attributes
            [System.IO.File]::SetAttributes($targetPath, ($origAttrs -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
            $clearedReadOnly = $true
        }
    }
    $delaysMs = @(150, 300, 500)
    try {
        for ($attempt = 0; $attempt -le $delaysMs.Count; $attempt++) {
            try {
                [System.IO.File]::Replace($tmpPath, $targetPath, [NullString]::Value, $true)
                $replaced = $true
                return
            } catch [System.IO.FileNotFoundException] {
                [System.IO.File]::Move($tmpPath, $targetPath)
                $replaced = $true
                return
            } catch [System.IO.IOException], [System.UnauthorizedAccessException] {
                if ($attempt -ge $delaysMs.Count) {
                    throw
                }
                Start-Sleep -Milliseconds $delaysMs[$attempt]
            }
        }
    } finally {
        if ($clearedReadOnly -and (-not $replaced) -and (Test-Path -LiteralPath $targetPath)) {
            try { [System.IO.File]::SetAttributes($targetPath, $origAttrs) } catch { }
        }
    }
}
function Write-Utf8NoBomAtomic([string]$targetPath, [string]$content) {
    $tmpPath = "$targetPath.$([System.Guid]::NewGuid().ToString('N')).tmp"
    $bytes = $Utf8NoBom.GetBytes($content)
    try {
        $fs = New-Object System.IO.FileStream($tmpPath, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        try {
            $fs.Write($bytes, 0, $bytes.Length)
            $fs.Flush($true)
        } finally {
            $fs.Dispose()
        }
        if (-not (Test-Path -LiteralPath $tmpPath) -or (Get-Item -LiteralPath $tmpPath).Length -le 0) {
            throw "Atomic write failed for $targetPath"
        }
        Replace-FileAtomic -tmpPath $tmpPath -targetPath $targetPath
    } finally {
        if (Test-Path -LiteralPath $tmpPath) {
            Remove-Item -LiteralPath $tmpPath -Force -ErrorAction SilentlyContinue
        }
    }
}
$ChecksumsPath = Join-Path $DistDir "SHA256SUMS.txt"
$sumEntries = @()
foreach ($f in @($ZipPath, $SetupExe)) {
    $fh = (Get-FileHash -Path $f -Algorithm SHA256).Hash
    $sumEntries += "$fh  $(Split-Path -Leaf $f)"
}
if (Test-Path $ApkPath) {
    $apkReleaseName = "MyComputer-v$Version-android.apk"
    $apkDist = Join-Path $DistDir $apkReleaseName
    Copy-Item -Path $ApkPath -Destination $apkDist -Force
    $fh = (Get-FileHash -Path $apkDist -Algorithm SHA256).Hash
    $sumEntries += "$fh  $apkReleaseName"
}
$harmonyZipName = "MyComputer-v$Version-harmony-release.zip"
$harmonyZipDist = Join-Path $DistDir $harmonyZipName
$harmonyStaleReason = $null
if (-not (Test-Path $harmonyZipDist)) {
    $harmonyStaleReason = "HarmonyOS release zip missing at $harmonyZipDist"
} else {
    $hmZipTimeUtc = (Get-Item $harmonyZipDist).LastWriteTimeUtc
    $hmSrcDirs = @(
        (Join-Path $Root "harmony\entry\src"),
        (Join-Path $Root "harmony\AppScope")
    )
    $newestSrc = $null
    foreach ($d in $hmSrcDirs) {
        if (Test-Path $d) {
            $cand = Get-ChildItem -Path $d -Recurse -File | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
            if ($cand -and ((-not $newestSrc) -or ($cand.LastWriteTimeUtc -gt $newestSrc.LastWriteTimeUtc))) {
                $newestSrc = $cand
            }
        }
    }
    if ($newestSrc -and ($newestSrc.LastWriteTimeUtc -gt $hmZipTimeUtc)) {
        $harmonyStaleReason = "HarmonyOS source ($($newestSrc.Name), $($newestSrc.LastWriteTimeUtc.ToString('u'))) is newer than $harmonyZipName ($($hmZipTimeUtc.ToString('u')))"
    }
    if (-not $harmonyStaleReason) {
        try {
            $gitTsRaw = (& git -C $Root log -1 --format=%ct -- harmony 2>$null | Select-Object -First 1)
            if ($gitTsRaw -and ($gitTsRaw.Trim() -match '^\d+$')) {
                $gitCommitUtc = [System.DateTimeOffset]::FromUnixTimeSeconds([int64]$gitTsRaw.Trim()).UtcDateTime
                if ($gitCommitUtc -gt $hmZipTimeUtc) {
                    $harmonyStaleReason = "Latest harmony/ git commit ($($gitCommitUtc.ToString('u'))) is newer than $harmonyZipName ($($hmZipTimeUtc.ToString('u')))"
                }
            }
        } catch {
        }
    }
    $unsignedHap = Join-Path $Root "harmony\entry\build\default\outputs\default\entry-default-unsigned.hap"
    if ((-not $harmonyStaleReason) -and (Test-Path $unsignedHap)) {
        $hapUtc = (Get-Item $unsignedHap).LastWriteTimeUtc
        if ($hapUtc -gt $hmZipTimeUtc) {
            $harmonyStaleReason = "Unsigned HAP ($($hapUtc.ToString('u'))) is newer than signed $harmonyZipName ($($hmZipTimeUtc.ToString('u')))"
        }
    }
}
if ($harmonyStaleReason) {
    if (-not $AllowStaleHarmony) {
        throw "Stale or missing HarmonyOS release package detected: $harmonyStaleReason. Rebuild & sign via harmony\build.ps1 -Release (fix harmony\.sign\sign-config.json5 in DevEco Studio if signing fails) or pass -AllowStaleHarmony for desktop/Android-only local builds."
    }
    Write-Warning "ALLOWING STALE HARMONYOS PACKAGE (-AllowStaleHarmony): $harmonyStaleReason"
}
if (Test-Path $harmonyZipDist) {
    $fh = (Get-FileHash -Path $harmonyZipDist -Algorithm SHA256).Hash
    $sumEntries += "$fh  $harmonyZipName"
}
Write-Utf8NoBomAtomic -targetPath $ChecksumsPath -content (($sumEntries -join "`n") + "`n")
Write-Host "  SHA256SUMS written atomically (UTF-8 no BOM + fsync): $ChecksumsPath ($($sumEntries.Count) entries)"

# Archive any stray/legacy top-level files in dist/ so only the current 4 packages + SHA256SUMS.txt remain
$AllowedDistFiles = @(
    "MyComputer-v$Version-win64.zip",
    "MyComputer-Setup-v$Version-win64.exe",
    "MyComputer-v$Version-android.apk",
    "MyComputer-v$Version-harmony-release.zip",
    "SHA256SUMS.txt"
)
$ArchiveDir = Join-Path $DistDir "archive"
$strayDistFiles = Get-ChildItem -LiteralPath $DistDir -File | Where-Object { $AllowedDistFiles -notcontains $_.Name }
if ($strayDistFiles) {
    if (-not (Test-Path -LiteralPath $ArchiveDir)) {
        New-Item -ItemType Directory -Path $ArchiveDir -Force | Out-Null
    }
    foreach ($sf in $strayDistFiles) {
        $dstArchive = Join-Path $ArchiveDir $sf.Name
        Move-Item -LiteralPath $sf.FullName -Destination $dstArchive -Force
        Write-Host "  Archived stray dist file: $($sf.Name) -> dist/archive/"
    }
}

$InstalledDir = Join-Path $env:LOCALAPPDATA "Programs\MyComputer"
if ((-not $NoSyncInstalled) -and (Test-Path $InstalledDir)) {
    Write-Host "[Sync] Updating installed app directory with full staging & rollback: $InstalledDir"
    Assert-NoReparsePointInPath -targetPath $InstalledDir -rootBoundary $null
    $StageSyncDir = Join-Path $InstalledDir ".sync_staging"
    $BackupSyncDir = Join-Path $InstalledDir (".sync_backup_" + (Get-Date -Format "yyyyMMdd_HHmmss") + "_" + ([System.Guid]::NewGuid().ToString("N").Substring(0, 8)))
    Assert-NoReparsePointInPath -targetPath $StageSyncDir -rootBoundary $InstalledDir
    Assert-NoReparsePointInPath -targetPath $BackupSyncDir -rootBoundary $InstalledDir
    if (Test-Path $StageSyncDir) { Remove-Item -Recurse -Force $StageSyncDir }
    New-Item -ItemType Directory -Path $StageSyncDir -Force | Out-Null
    New-Item -ItemType Directory -Path $BackupSyncDir -Force | Out-Null

    $syncMap = New-Object System.Collections.Generic.List[object]
    Get-ChildItem (Join-Path $Root "desktop") -Filter "*.py" | ForEach-Object {
        $syncMap.Add(@{ Src = $_.FullName; Rel = "desktop\$($_.Name)" })
    }
    $syncMap.Add(@{ Src = (Join-Path $Root "desktop\ui\index.html"); Rel = "desktop\ui\index.html" })
    $syncMap.Add(@{ Src = (Join-Path $Root "desktop\ui\tablet.html"); Rel = "desktop\ui\tablet.html" })
    $syncMap.Add(@{ Src = (Join-Path $Root "desktop\ui\tablet.css"); Rel = "desktop\ui\tablet.css" })
    if (Test-Path (Join-Path $Root "desktop\ui\icon.png")) {
        $syncMap.Add(@{ Src = (Join-Path $Root "desktop\ui\icon.png"); Rel = "desktop\ui\icon.png" })
    }
    if (Test-Path (Join-Path $Root "desktop\mc_adb_grab.dex")) {
        $syncMap.Add(@{ Src = (Join-Path $Root "desktop\mc_adb_grab.dex"); Rel = "desktop\mc_adb_grab.dex" })
    }
    if (Test-Path (Join-Path $Root "desktop\vdd_bundle")) {
        Get-ChildItem (Join-Path $Root "desktop\vdd_bundle") -File | ForEach-Object {
            $syncMap.Add(@{ Src = $_.FullName; Rel = "desktop\vdd_bundle\$($_.Name)" })
        }
    }
    if (Test-Path $ApkPath) {
        $syncMap.Add(@{ Src = $ApkPath; Rel = "android_tablet\build\MyComputerTablet.apk" })
        $syncMap.Add(@{ Src = $ApkPath; Rel = "desktop\ui\MyComputerTablet.apk" })
    }
    $syncMap.Add(@{ Src = $OutExe; Rel = "My Computer.exe" })
    if (Test-Path $SetupExe) {
        $syncMap.Add(@{ Src = $SetupExe; Rel = "Uninstall.exe" })
    }

    $expectedHashes = [ordered]@{}
    foreach ($item in $syncMap) {
        $stagePath = Join-Path $StageSyncDir $item.Rel
        New-Item -ItemType Directory -Path (Split-Path -Parent $stagePath) -Force | Out-Null
        Copy-Item -Path $item.Src -Destination $stagePath -Force
        $expectedHashes[$item.Rel] = (Get-FileHash -Path $stagePath -Algorithm SHA256).Hash
    }

    $backedUpRels = @()
    $backedUpHashes = @{}
    $createdNewRels = @()
    foreach ($item in $syncMap) {
        $dstPath = Join-Path $InstalledDir $item.Rel
        if (Test-Path -LiteralPath $dstPath) {
            Assert-NoReparsePointInPath -targetPath $dstPath -rootBoundary $InstalledDir
            $bakPath = Join-Path $BackupSyncDir $item.Rel
            Assert-NoReparsePointInPath -targetPath $bakPath -rootBoundary $BackupSyncDir
            New-Item -ItemType Directory -Path (Split-Path -Parent $bakPath) -Force | Out-Null
            Copy-Item -LiteralPath $dstPath -Destination $bakPath -Force
            $backedUpHashes[$item.Rel] = (Get-FileHash -LiteralPath $bakPath -Algorithm SHA256).Hash
            $backedUpRels += $item.Rel
        } else {
            $createdNewRels += $item.Rel
        }
    }
    $manifestPath = Join-Path $InstalledDir "install-manifest.json"
    $manifestBak = Join-Path $BackupSyncDir "install-manifest.json"
    $manifestExisted = Test-Path -LiteralPath $manifestPath
    $manifestBakHash = $null
    if ($manifestExisted) {
        Assert-NoReparsePointInPath -targetPath $manifestPath -rootBoundary $InstalledDir
        Assert-NoReparsePointInPath -targetPath $manifestBak -rootBoundary $BackupSyncDir
        Copy-Item -LiteralPath $manifestPath -Destination $manifestBak -Force
        $manifestBakHash = (Get-FileHash -LiteralPath $manifestBak -Algorithm SHA256).Hash
    }

    $runningTray = Get-Process -Name "My Computer" -ErrorAction SilentlyContinue
    if ($runningTray) {
        $runningTray | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 400
    }
    try {
        $instNorm = [System.IO.Path]::GetFullPath($InstalledDir).TrimEnd('\') + '\'
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessId -ne $PID -and $_.Name -ne 'powershell.exe' -and $_.Name -ne 'pwsh.exe' -and (
                ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($instNorm, [System.StringComparison]::OrdinalIgnoreCase)) -or
                (($_.Name -in @('python.exe', 'pythonw.exe')) -and $_.CommandLine -and $_.CommandLine.IndexOf($instNorm, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
            )
        } | ForEach-Object {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 300
    } catch { }

    try {
        Assert-NoReparsePointInPath -targetPath $InstalledDir -rootBoundary $null
        foreach ($item in $syncMap) {
            $stagePath = Join-Path $StageSyncDir $item.Rel
            $dstPath = Join-Path $InstalledDir $item.Rel
            Assert-NoReparsePointInPath -targetPath $dstPath -rootBoundary $InstalledDir
            New-Item -ItemType Directory -Path (Split-Path -Parent $dstPath) -Force | Out-Null
            $dstTmp = "$dstPath.$([System.Guid]::NewGuid().ToString('N')).tmp"
            try {
                Copy-Item -Path $stagePath -Destination $dstTmp -Force
                Replace-FileAtomic -tmpPath $dstTmp -targetPath $dstPath
            } finally {
                if (Test-Path -LiteralPath $dstTmp) {
                    Remove-Item -LiteralPath $dstTmp -Force -ErrorAction SilentlyContinue
                }
            }
        }
        foreach ($rel in $expectedHashes.Keys) {
            $dstPath = Join-Path $InstalledDir $rel
            $actualHash = (Get-FileHash -Path $dstPath -Algorithm SHA256).Hash
            if ($actualHash -ne $expectedHashes[$rel]) {
                throw "Installed file hash mismatch after sync: $rel"
            }
        }
        $manifest = [ordered]@{
            version = $Version
            syncedAt = (Get-Date).ToString("o")
            files = $expectedHashes
        }
        $manifestTmp = "$manifestPath.$([System.Guid]::NewGuid().ToString('N')).tmp"
        $manifestJson = $manifest | ConvertTo-Json -Depth 4
        try {
            Assert-NoReparsePointInPath -targetPath $manifestPath -rootBoundary $InstalledDir
            $fsMf = New-Object System.IO.FileStream($manifestTmp, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
            try {
                $mfBytes = $Utf8NoBom.GetBytes($manifestJson)
                $fsMf.Write($mfBytes, 0, $mfBytes.Length)
                $fsMf.Flush($true)
            } finally {
                $fsMf.Dispose()
            }
            $parsedManifest = Get-Content -Path $manifestTmp -Raw -Encoding UTF8 | ConvertFrom-Json
            if (-not $parsedManifest.files -or @($parsedManifest.files.PSObject.Properties).Count -ne $expectedHashes.Count) {
                throw "install-manifest.json.tmp validation failed!"
            }
            Replace-FileAtomic -tmpPath $manifestTmp -targetPath $manifestPath
        } finally {
            if (Test-Path -LiteralPath $manifestTmp) {
                Remove-Item -LiteralPath $manifestTmp -Force -ErrorAction SilentlyContinue
            }
        }
        Remove-Item -Recurse -Force $StageSyncDir -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $BackupSyncDir -ErrorAction SilentlyContinue
        # Prune stale completed backup dirs older than 7 days, never deleting dirs marked .rollback_failed
        $pruneCutoff = (Get-Date).AddDays(-7)
        Get-ChildItem -LiteralPath $InstalledDir -Directory -Filter ".sync_backup_*" -ErrorAction SilentlyContinue | Where-Object {
            ($_.LastWriteTime -lt $pruneCutoff) -and (-not (Test-Path -LiteralPath (Join-Path $_.FullName ".rollback_failed")))
        } | ForEach-Object {
            Remove-Item -Recurse -Force $_.FullName -ErrorAction SilentlyContinue
        }
        Write-Host "  Installed directory synced successfully ($($expectedHashes.Count) files verified, install-manifest.json written atomically + fsync)."
    } catch {
        $rollbackAllOk = $true
        $syncErrMsg = $_.Exception.Message
        Write-Warning "Sync failed ($syncErrMsg), rolling back all $($backedUpRels.Count) backed-up files..."
        foreach ($rel in $backedUpRels) {
            $bakPath = Join-Path $BackupSyncDir $rel
            $dstPath = Join-Path $InstalledDir $rel
            try {
                if (Test-Path -LiteralPath $bakPath) {
                    Assert-NoReparsePointInPath -targetPath $dstPath -rootBoundary $InstalledDir
                    $rbTmp = "$dstPath.$([System.Guid]::NewGuid().ToString('N')).tmp"
                    try {
                        Copy-Item -LiteralPath $bakPath -Destination $rbTmp -Force
                        Replace-FileAtomic -tmpPath $rbTmp -targetPath $dstPath
                    } finally {
                        if (Test-Path -LiteralPath $rbTmp) { Remove-Item -LiteralPath $rbTmp -Force -ErrorAction SilentlyContinue }
                    }
                    $restoredHash = (Get-FileHash -LiteralPath $dstPath -Algorithm SHA256).Hash
                    if ($restoredHash -ne $backedUpHashes[$rel]) {
                        $rollbackAllOk = $false
                        Write-Warning "Rollback hash verification failed for $rel"
                    }
                } else {
                    $rollbackAllOk = $false
                    Write-Warning "Backup missing for $rel"
                }
            } catch {
                $rollbackAllOk = $false
                Write-Warning "Rollback error for $rel : $($_.Exception.Message)"
            }
        }
        try {
            if ($manifestExisted) {
                if (Test-Path -LiteralPath $manifestBak) {
                    Assert-NoReparsePointInPath -targetPath $manifestPath -rootBoundary $InstalledDir
                    $rbMfTmp = "$manifestPath.$([System.Guid]::NewGuid().ToString('N')).tmp"
                    try {
                        Copy-Item -LiteralPath $manifestBak -Destination $rbMfTmp -Force
                        Replace-FileAtomic -tmpPath $rbMfTmp -targetPath $manifestPath
                    } finally {
                        if (Test-Path -LiteralPath $rbMfTmp) { Remove-Item -LiteralPath $rbMfTmp -Force -ErrorAction SilentlyContinue }
                    }
                    $restoredMfHash = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash
                    if ($restoredMfHash -ne $manifestBakHash) {
                        $rollbackAllOk = $false
                        Write-Warning "Rollback hash verification failed for install-manifest.json"
                    }
                } else {
                    $rollbackAllOk = $false
                    Write-Warning "Backup missing for install-manifest.json"
                }
            } elseif (Test-Path -LiteralPath $manifestPath) {
                Remove-Item -LiteralPath $manifestPath -Force -ErrorAction SilentlyContinue
            }
        } catch {
            $rollbackAllOk = $false
            Write-Warning "Rollback error for install-manifest.json : $($_.Exception.Message)"
        }
        foreach ($rel in $createdNewRels) {
            try {
                $dstPath = Join-Path $InstalledDir $rel
                if (Test-Path -LiteralPath $dstPath) { Remove-Item -LiteralPath $dstPath -Force -ErrorAction SilentlyContinue }
            } catch {
                $rollbackAllOk = $false
                Write-Warning "Rollback cleanup error for $rel : $($_.Exception.Message)"
            }
        }
        Remove-Item -Recurse -Force $StageSyncDir -ErrorAction SilentlyContinue
        if ($rollbackAllOk) {
            Remove-Item -Recurse -Force $BackupSyncDir -ErrorAction SilentlyContinue
        } else {
            Set-Content -Path (Join-Path $BackupSyncDir ".rollback_failed") -Value "failedAt=$((Get-Date).ToString('o'))`nerror=$syncErrMsg" -Encoding UTF8 -ErrorAction SilentlyContinue
            Write-Warning "Rollback incomplete; preserving backup directory for manual recovery: $BackupSyncDir"
        }
        throw
    }
}
