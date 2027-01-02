# My Computer iOS (iPhone / iPad)

iPhone / iPad client for **My Computer** (`D:\Work\PivotLink`), connecting to Windows PCs over LAN (`19801` HTTP / `19802` SHA-256 pinned HTTPS + UDP `19812` HMAC-SHA256 discovery). **macOS / Mac Catalyst is intentionally disabled** (`SUPPORTS_MACCATALYST: NO`, `SUPPORTS_MAC_DESIGNED_FOR_IPHONE_IPAD: NO`).

## Architecture
- Native Swift / UIKit `WKWebView` shell (`ios/MyComputeriOS/`) reusing the single-source-of-truth `desktop/ui/tablet.html` & `tablet.css` (synced into `ios/MyComputeriOS/Resources/Web/`).
- Native modules:
  - `LanUrlPolicy.swift`: RFC-1918 + loopback private IPv4 allowlist.
  - `PinnedSessionManager.swift`: Per-host SHA-256 certificate pinning + fail-closed TLS downgrade guard.
  - `LanDiscoveryManager.swift`: UDP `19812` `MYCOMPUTER_DISCOVER_V2` HMAC-SHA256 PC discovery.
  - `FlyMouseEngine.swift`: CoreMotion 90Hz gyro/accel fly-mouse (**strictly iPhone only**; disabled on iPad).
  - `WebBridgeScript.swift` & `WebViewController.swift`: JS bridge, haptics, clipboard, orientation, status bar, default silent.

## Platform Constraints (iOS)
1. **Local Network Permission**: iOS 14+ prompts on first LAN UDP/HTTP access via `NSLocalNetworkUsageDescription` + `NSBonjourServices`.
2. **Background Execution**: iOS suspends background sockets and CoreMotion; entering background pauses fly-mouse and releases held buttons (`window.__onNativePause`).
3. **Clipboard**: iOS restricts background `UIPasteboard` reads and shows a paste banner on programmatic read; clipboard sync works in foreground.
4. **No Classic Bluetooth SPP**: Apple iOS does not expose third-party Classic Bluetooth RFCOMM/SPP without MFi hardware, so Bluetooth SPP UI is intentionally hidden on iOS.
5. **Signing & Distribution**: Unsigned `.ipa` cannot be installed on stock iOS devices. GitHub Actions (`macos-15` job `ios-build`) verifies compilation (`xcodegen` + `xcodebuild CODE_SIGNING_ALLOWED=NO`). Real-device installation requires either:
   - Paid Apple Developer Program ($99/yr) + Distribution Certificate + Provisioning Profile for TestFlight / App Store / Ad-Hoc, or
   - Free Apple ID personal signing (7-day expiry, 3-app limit) via Xcode on a Mac or AltStore / SideStore.
