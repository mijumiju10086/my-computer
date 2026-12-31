param(
    [switch]$NoSyncInstalled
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

$ApkPath = Join-Path $Root "android_tablet\build\MyComputerTablet.apk"
if (Test-Path $ApkPath) {
    Copy-Item -Path $ApkPath -Destination (Join-Path $Root "desktop\ui\MyComputerTablet.apk") -Force
    Copy-Item -Path $ApkPath -Destination (Join-Path $Root "MyComputerTablet.apk") -Force
    $apkHash = (Get-FileHash $ApkPath -Algorithm SHA256).Hash
    Write-Host "  MyComputerTablet.apk SHA256: $apkHash"
}

Write-Host "[2/5] Building My Computer.exe tray binary..."
$Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $Csc)) {
    $Csc = "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path $Csc)) {
    throw "csc.exe not found under C:\Windows\Microsoft.NET\Framework*"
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
$PyExe = "D:\Python310\python.exe"
if (-not (Test-Path $PyExe)) { $PyExe = "python" }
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
if (Test-Path (Join-Path $Root "启动 My Computer.bat")) {
    Copy-Item (Join-Path $Root "启动 My Computer.bat") $StageDir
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

$ChecksumsPath = Join-Path $DistDir "SHA256SUMS.txt"
$sumTargets = @($ZipPath, $SetupExe)
if (Test-Path $ApkPath) {
    $sumTargets += $ApkPath
}
$sumLines = foreach ($f in $sumTargets) {
    $fh = (Get-FileHash -Path $f -Algorithm SHA256).Hash
    "$fh  $(Split-Path -Leaf $f)"
}
$sumLines | Set-Content -Path $ChecksumsPath -Encoding UTF8
Write-Host "  SHA256SUMS written: $ChecksumsPath ($($sumLines.Count) entries)"

$InstalledDir = Join-Path $env:LOCALAPPDATA "Programs\MyComputer"
if ((-not $NoSyncInstalled) -and (Test-Path $InstalledDir)) {
    Write-Host "[Sync] Updating installed app directory: $InstalledDir"
    New-Item -ItemType Directory -Path (Join-Path $InstalledDir "desktop\ui") -Force | Out-Null
    Get-ChildItem (Join-Path $Root "desktop") -Filter "*.py" | Copy-Item -Destination (Join-Path $InstalledDir "desktop") -Force
    Copy-Item (Join-Path $Root "desktop\ui\index.html") (Join-Path $InstalledDir "desktop\ui") -Force
    Copy-Item (Join-Path $Root "desktop\ui\tablet.html") (Join-Path $InstalledDir "desktop\ui") -Force
    if (Test-Path (Join-Path $Root "desktop\ui\icon.png")) {
        Copy-Item (Join-Path $Root "desktop\ui\icon.png") (Join-Path $InstalledDir "desktop\ui\icon.png") -Force
    }
    if (Test-Path (Join-Path $Root "desktop\mc_adb_grab.dex")) {
        Copy-Item (Join-Path $Root "desktop\mc_adb_grab.dex") (Join-Path $InstalledDir "desktop\mc_adb_grab.dex") -Force
    }
    if (Test-Path (Join-Path $Root "desktop\vdd_bundle")) {
        $InstVdd = Join-Path $InstalledDir "desktop\vdd_bundle"
        if (Test-Path $InstVdd) { Remove-Item -Recurse -Force $InstVdd }
        Copy-Item -Path (Join-Path $Root "desktop\vdd_bundle") -Destination $InstVdd -Recurse -Force
    }
    if (Test-Path $ApkPath) {
        New-Item -ItemType Directory -Path (Join-Path $InstalledDir "android_tablet\build") -Force | Out-Null
        Copy-Item $ApkPath (Join-Path $InstalledDir "android_tablet\build\MyComputerTablet.apk") -Force
        Copy-Item $ApkPath (Join-Path $InstalledDir "desktop\ui\MyComputerTablet.apk") -Force
    }
    $InstExe = Join-Path $InstalledDir "My Computer.exe"
    $BackupExe = "$InstExe.bak"
    $runningTray = Get-Process -Name "My Computer" -ErrorAction SilentlyContinue
    if ($runningTray) {
        $runningTray | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 400
    }
    if (Test-Path $InstExe) {
        Copy-Item -Path $InstExe -Destination $BackupExe -Force
    }
    try {
        Copy-Item -Path $OutExe -Destination $InstExe -Force
        $srcExeHash = (Get-FileHash -Path $OutExe -Algorithm SHA256).Hash
        $dstExeHash = (Get-FileHash -Path $InstExe -Algorithm SHA256).Hash
        if ($srcExeHash -ne $dstExeHash) {
            throw "My Computer.exe hash mismatch after sync!"
        }
        if (Test-Path $BackupExe) { Remove-Item -Path $BackupExe -Force -ErrorAction SilentlyContinue }
    } catch {
        if (Test-Path $BackupExe) {
            Copy-Item -Path $BackupExe -Destination $InstExe -Force
            Remove-Item -Path $BackupExe -Force -ErrorAction SilentlyContinue
        }
        throw
    }

    $manifestEntries = [ordered]@{}
    $relCandidates = @(
        "My Computer.exe",
        "desktop\ui\index.html",
        "desktop\ui\tablet.html",
        "desktop\ui\icon.png",
        "desktop\mc_adb_grab.dex",
        "desktop\ui\MyComputerTablet.apk",
        "android_tablet\build\MyComputerTablet.apk"
    )
    Get-ChildItem (Join-Path $InstalledDir "desktop") -Filter "*.py" | ForEach-Object {
        $relCandidates += "desktop\$($_.Name)"
    }
    if (Test-Path (Join-Path $InstalledDir "desktop\vdd_bundle")) {
        Get-ChildItem (Join-Path $InstalledDir "desktop\vdd_bundle") -File | ForEach-Object {
            $relCandidates += "desktop\vdd_bundle\$($_.Name)"
        }
    }
    foreach ($rel in ($relCandidates | Select-Object -Unique)) {
        $full = Join-Path $InstalledDir $rel
        if (Test-Path $full) {
            $manifestEntries[$rel] = (Get-FileHash -Path $full -Algorithm SHA256).Hash
        }
    }
    $manifest = [ordered]@{
        version = $Version
        syncedAt = (Get-Date).ToString("o")
        files = $manifestEntries
    }
    $manifestPath = Join-Path $InstalledDir "install-manifest.json"
    $manifest | ConvertTo-Json -Depth 4 | Set-Content -Path $manifestPath -Encoding UTF8
    Write-Host "  Installed directory synced successfully (including My Computer.exe & install-manifest.json)."
}
