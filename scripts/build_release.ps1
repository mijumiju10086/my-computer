$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "[1/4] Syncing tablet.html single source of truth..."
$SrcTablet = Join-Path $Root "desktop\ui\tablet.html"
$DstTablet = Join-Path $Root "android_tablet\assets\tablet.html"
Copy-Item -Path $SrcTablet -Destination $DstTablet -Force

$h1 = (Get-FileHash $SrcTablet -Algorithm SHA256).Hash
$h2 = (Get-FileHash $DstTablet -Algorithm SHA256).Hash
if ($h1 -ne $h2) {
    throw "tablet.html hash mismatch after sync!"
}
Write-Host "  tablet.html SHA256: $h1"

Write-Host "[2/4] Building My Computer.exe tray binary..."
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

Write-Host "[3/4] Running full unit tests and AST static gates..."
python (Join-Path $Root "desktop\tests\test_pivotlink.py")
if ($LASTEXITCODE -ne 0) {
    throw "Unit tests failed with exit code $LASTEXITCODE"
}

Write-Host "[4/4] Packaging clean green release zip..."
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
Copy-Item $IconPath (Join-Path $StageDir "desktop")
Copy-Item (Join-Path $Root "desktop\ui\index.html") (Join-Path $StageDir "desktop\ui")
Copy-Item (Join-Path $Root "desktop\ui\tablet.html") (Join-Path $StageDir "desktop\ui")
if (Test-Path (Join-Path $Root "desktop\ui\icon.png")) {
    Copy-Item (Join-Path $Root "desktop\ui\icon.png") (Join-Path $StageDir "desktop\ui")
}

$ApkPath = Join-Path $Root "android_tablet\build\MyComputerTablet.apk"
if (Test-Path $ApkPath) {
    New-Item -ItemType Directory -Path (Join-Path $StageDir "android_tablet\build") -Force | Out-Null
    Copy-Item $ApkPath (Join-Path $StageDir "android_tablet\build")
}

$EmbedRuntime = Join-Path $Root "runtime_cache\python-embed"
if (Test-Path (Join-Path $EmbedRuntime "pythonw.exe")) {
    Write-Host "  Bundling self-contained Python runtime..."
    $RuntimeDst = Join-Path $StageDir "runtime"
    Copy-Item -Path $EmbedRuntime -Destination $RuntimeDst -Recurse -Force
}

Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipPath -Force
Remove-Item -Recurse -Force $StageDir
Write-Host "  Release zip ready: $ZipPath ($((Get-Item $ZipPath).Length) bytes)"
