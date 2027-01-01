# Reproducible build script for desktop/mc_adb_grab.dex from McGrab.java
# Requires JDK (javac) + Android SDK build-tools (d8) + platforms/android-*/android.jar
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent (Split-Path -Parent $ScriptDir)
$SdkRoot = if ($env:ANDROID_SDK_ROOT) { $env:ANDROID_SDK_ROOT } else { $env:ANDROID_HOME }
if (-not $SdkRoot -or -not (Test-Path $SdkRoot)) {
    throw "ANDROID_SDK_ROOT / ANDROID_HOME not found. Install Android SDK build-tools (d8) and platform android.jar."
}

$AndroidJar = Get-ChildItem -Path (Join-Path $SdkRoot "platforms") -Filter "android.jar" -Recurse |
    Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
$D8 = Get-ChildItem -Path (Join-Path $SdkRoot "build-tools") -Filter "d8.bat" -Recurse |
    Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
if (-not $AndroidJar -or -not $D8) {
    throw "android.jar or d8.bat not found under $SdkRoot"
}

$Work = Join-Path $ScriptDir "build"
if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
New-Item -ItemType Directory -Force -Path $Work | Out-Null

javac --release 8 -cp $AndroidJar -d $Work (Join-Path $ScriptDir "McGrab.java")
& $D8 --min-api 1 --output $Work (Join-Path $Work "McGrab.class")
$OutDex = Join-Path $Work "classes.dex"
$Hash = (Get-FileHash -Algorithm SHA256 -Path $OutDex).Hash
Write-Host "Built $OutDex SHA256: $Hash"
