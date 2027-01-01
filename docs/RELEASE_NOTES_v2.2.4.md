# My Computer v2.2.4 Release Notes

## Highlights

- **Fly-mouse calibration state machine (Android/Web)**: Clicking Recalibrate while stopped now starts the fly-mouse session directly instead of silently returning; clicking while paused synchronously resets UI state and prevents async native callbacks from overwriting calibration telemetry.
- **HarmonyOS power optimization**: `startActiveMouseEngine` now checks `this.pcConnected` before registering 100 Hz IMU sensors, matching Android behavior.
- **Release upload automation**: `scripts/upload_release.py` now aligns asset filenames with `build_apk.ps1` and `docs/index.html` (`MyComputer-v{ver}-android.apk`, `MyComputer-v{ver}-harmony-release.zip`), fails closed on missing local artifacts, and URL-encodes upload query names.
- **LAN server hardening & security headers**: Added bounded concurrency limits (`_MAX_ACTIVE_CONNS = 64`, `_MAX_CONNS_PER_IP = 16` on LAN HTTP/HTTPS servers) and `Content-Security-Policy` + `Referrer-Policy: no-referrer` on HTML responses served by `tablet_server.py`.
- **Discovery beacon stability**: Fixed `discovery_beacon.py` `socket.timeout` handling (`break` → `continue`) so passing `stop_event` preserves the 2.5 s broadcast cadence.
- **Tray log rotation**: `MyComputerTray.cs` rotates `tray.log` to `tray.log.1` at 2 MB.
- **Accessibility & supply-chain provenance**: Added dialog ARIA attributes (`role="dialog"`, `aria-modal="true"`) to `#flyMouseModal`, published `THIRD_PARTY_NOTICES.md` with bundled binary SHA-256 digests, and expanded CI gates for fly-mouse state-machine invariants.

## Artifacts

- `MyComputer-v2.2.4-win64.zip`
- `MyComputer-Setup-v2.2.4-win64.exe`
- `MyComputer-v2.2.4-android.apk`
- `MyComputer-v2.2.4-harmony-release.zip`
- `SHA256SUMS.txt`
