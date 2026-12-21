param(
  [switch]$Release
)
$ErrorActionPreference = "Stop"
$ide = $env:DEVECO_HOME
if ([string]::IsNullOrWhiteSpace($ide)) {
  $ide = "D:\Program Files\Huawei\DevEco Studio"
}
$node   = Join-Path $ide "tools\node\node.exe"
$hvigor = Join-Path $ide "tools\hvigor\bin\hvigorw.js"
$proj   = Split-Path -Parent $MyInvocation.MyCommand.Path

$env:PATH = (Join-Path $ide "jbr\bin") + ";" + $env:PATH
$env:DEVECO_SDK_HOME = Join-Path $ide "sdk"
Set-Location -LiteralPath $proj

$mode = if ($Release) { "release" } else { "debug" }
Write-Host "=== Building PivotLink entry@default ($mode) ===" -ForegroundColor Cyan
& $node $hvigor assembleHap --mode module -p product=default -p module=entry@default -p buildMode=$mode --no-daemon
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$hap = Join-Path $proj "entry\build\default\outputs\default\entry-default-unsigned.hap"
if (Test-Path -LiteralPath $hap) {
  $kb = [math]::Round((Get-Item -LiteralPath $hap).Length / 1KB, 1)
  Write-Host "OK: $hap ($kb KB)" -ForegroundColor Green
} else {
  Write-Host "Missing output HAP" -ForegroundColor Red
  exit 1
}
