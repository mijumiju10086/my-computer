$ErrorActionPreference='Continue'
$Root='D:\Work\PivotLink'; Set-Location $Root
$BT='D:\Tools\Android\sdk\build-tools\34.0.0'
$AJ='D:\Tools\Android\sdk\platforms\android-34\android.jar'
$JAVA='D:\Program Files\Huawei\DevEco Studio\jbr\bin\java.exe'
$JAVAC='D:\Program Files\Huawei\DevEco Studio\jbr\bin\javac.exe'
$env:JAVA_HOME='D:\Program Files\Huawei\DevEco Studio\jbr'
Copy-Item desktop\ui\tablet.html android_tablet\assets\tablet.html -Force
$B='android_tablet\build\work'; if(Test-Path $B){Remove-Item -Recurse -Force $B}; New-Item -ItemType Directory -Force $B,"$B\gen","$B\classes","$B\dex" | Out-Null
& "$BT\aapt2.exe" compile --dir android_tablet\res -o "$B\res.zip"; if($LASTEXITCODE){throw 'aapt2 compile'}
& "$BT\aapt2.exe" link -o "$B\unsigned.apk" -I $AJ --manifest android_tablet\AndroidManifest.xml -A android_tablet\assets --java "$B\gen" "$B\res.zip"; if($LASTEXITCODE){throw 'aapt2 link'}
$src=Get-ChildItem android_tablet\src -Recurse -Filter *.java | Select-Object -ExpandProperty FullName
$gen=Get-ChildItem "$B\gen" -Recurse -Filter *.java | Select-Object -ExpandProperty FullName
($src+$gen) | Set-Content "$B\sources.txt"; & $JAVAC -encoding UTF-8 --release 11 -cp $AJ -d "$B\classes" "@$B\sources.txt"; if($LASTEXITCODE){throw 'javac'}
$cls=Get-ChildItem "$B\classes" -Recurse -Filter *.class | Select-Object -ExpandProperty FullName
& $JAVA -cp 'D:\Tools\Android\r8-9.6.3.jar' com.android.tools.r8.D8 --lib $AJ --min-api 24 --output "$B\dex" @cls; if($LASTEXITCODE){throw 'd8'}
Copy-Item "$B\unsigned.apk" "$B\withdex.apk"
Push-Location "$B\dex"; & "$BT\aapt.exe" add ..\withdex.apk classes.dex | Out-Null; Pop-Location; if($LASTEXITCODE){throw 'aapt add'}
& "$BT\zipalign.exe" -f -p 4 "$B\withdex.apk" "$B\aligned.apk"; if($LASTEXITCODE){throw 'zipalign'}
$pwFile = Join-Path $Root '.signing-local\apk_ks_pass.txt'
$clearEnv = $false
if (-not $env:APK_KS_PASS -and (Test-Path $pwFile)) {
    $env:APK_KS_PASS = (Get-Content -Raw $pwFile).Trim()
    $clearEnv = $true
}
if (-not $env:APK_KS_PASS) {
    throw 'Missing APK signing password: set $env:APK_KS_PASS or create gitignored .signing-local\apk_ks_pass.txt'
}
try {
    & "$BT\apksigner.bat" sign --ks android_tablet\build\mycomputer_tablet.jks --ks-pass env:APK_KS_PASS --key-pass env:APK_KS_PASS --out "$B\signed.apk" "$B\aligned.apk"
    if ($LASTEXITCODE -ne 0) { throw 'apksigner failed' }
} finally {
    if ($clearEnv) { Remove-Item Env:APK_KS_PASS -ErrorAction SilentlyContinue }
}
Write-Host 'signed ok'
& "$BT\apksigner.bat" verify --verbose "$B\signed.apk"
Copy-Item "$B\signed.apk" android_tablet\build\MyComputerTablet.apk -Force
Copy-Item "$B\signed.apk" desktop\ui\MyComputerTablet.apk -Force
Copy-Item "$B\signed.apk" MyComputerTablet.apk -Force
Copy-Item "$B\signed.apk" dist\MyComputer-v2.2.4-android.apk -Force
Get-Item dist\MyComputer-v2.2.4-android.apk | Select-Object Name,Length
Write-Host APK_OK
