import hashlib
import pathlib
import plistlib
import re
import unittest

DESKTOP_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = DESKTOP_DIR.parent
IOS_DIR = REPO_ROOT / "ios"
IOS_APP_DIR = IOS_DIR / "MyComputeriOS"


class IosClientRegressionTests(unittest.TestCase):
    def test_ios_project_and_info_plist_security_and_permissions(self) -> None:
        proj_yml = (IOS_DIR / "project.yml").read_text(encoding="utf-8")
        self.assertIn('TARGETED_DEVICE_FAMILY: "1,2"', proj_yml)
        self.assertIn("SUPPORTS_MACCATALYST: NO", proj_yml)
        self.assertIn("SUPPORTS_MAC_DESIGNED_FOR_IPHONE_IPAD: NO", proj_yml)
        self.assertNotIn("ENABLE_APP_SANDBOX", proj_yml)
        self.assertFalse(list(IOS_DIR.rglob("*.entitlements")))

        with open(IOS_APP_DIR / "Info.plist", "rb") as f:
            plist = plistlib.load(f)

        srv_src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        v_srv = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', srv_src).group(1)
        self.assertEqual(plist["CFBundleShortVersionString"], v_srv)

        self.assertTrue(plist.get("NSLocalNetworkUsageDescription"))
        self.assertIn("_mycomputer._tcp", plist.get("NSBonjourServices", []))
        self.assertTrue(plist.get("NSMotionUsageDescription"))
        self.assertTrue(plist.get("NSCameraUsageDescription"))
        self.assertIn("UILaunchScreen", plist)
        self.assertIn("arm64", plist.get("UIRequiredDeviceCapabilities", []))
        orientations = plist.get("UISupportedInterfaceOrientations", [])
        self.assertIn("UIInterfaceOrientationPortrait", orientations)
        self.assertIn("UIInterfaceOrientationLandscapeLeft", orientations)
        self.assertIn("UIInterfaceOrientationLandscapeRight", orientations)
        self.assertGreaterEqual(len(plist.get("UISupportedInterfaceOrientations~ipad", [])), 4)

        ats = plist.get("NSAppTransportSecurity", {})
        self.assertTrue(ats.get("NSAllowsLocalNetworking"))
        self.assertFalse(ats.get("NSAllowsArbitraryLoads", False))

    def test_ios_web_resources_parity_and_device_type_detection(self) -> None:
        for fname in ("tablet.html", "tablet.css"):
            src = (DESKTOP_DIR / "ui" / fname).read_bytes()
            ios_copy = (IOS_APP_DIR / "Resources" / "Web" / fname).read_bytes()
            self.assertEqual(
                hashlib.sha256(src).hexdigest(),
                hashlib.sha256(ios_copy).hexdigest(),
                f"ios/MyComputeriOS/Resources/Web/{fname} out of sync with desktop/ui/{fname}",
            )

        html = (DESKTOP_DIR / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertIn("window.__MC_IOS__", html)
        self.assertIn("window.__MC_IOS_DEVICE_TYPE__", html)
        self.assertIn("return isTab ? 'ios_tablet' : 'ios_phone';", html)
        self.assertIn("window.__onQrResult", html)
        self.assertIn("window.__onFilePickResult", html)
        self.assertIn("mycomputer:\\/\\/pair", html)
        self.assertIn("window.AndroidBridge.scanQr()", html)
        # iOS unsupported UI guards: hide Classic Bluetooth SPP & hardware volume-key mouse controls
        self.assertIn("hasBtSppSupport", html)
        self.assertIn("hasVolumeMouseSupport", html)
        self.assertIn("['btnHomeBt', 'btSppSection', 'btnCollapseMouseBtns', 'mouseBtnsCollapsedPill', 'flyCollapseBtn']", html)
        self.assertIn("当前设备不支持经典蓝牙 SPP 直连", html)

    def test_ios_redlines_iphone_only_flymouse_no_bt_spp_and_tls_pinning(self) -> None:
        fly_swift = (IOS_APP_DIR / "Sources" / "FlyMouseEngine.swift").read_text(encoding="utf-8")
        self.assertIn("UIDevice.current.userInterfaceIdiom == .phone", fly_swift)
        self.assertIn("飞鼠功能仅支持 iPhone，iPad 不可用", fly_swift)
        self.assertIn("func setPaused(", fly_swift)

        bridge_swift = (IOS_APP_DIR / "Sources" / "WebBridgeScript.swift").read_text(encoding="utf-8")
        self.assertIn("window.__MC_IOS__ = true;", bridge_swift)
        self.assertIn("window.__MC_IOS_DEVICE_TYPE__", bridge_swift)
        self.assertIn("window.__onIosBridgeResult", bridge_swift)
        self.assertIn("getDeviceType:", bridge_swift)
        self.assertIn("uploadFilesNative:", bridge_swift)
        self.assertIn("sendFile:", bridge_swift)
        self.assertIn("downloadFile:", bridge_swift)
        self.assertIn("nativeFetchBinaryAsync:", bridge_swift)
        self.assertIn("scanQr:", bridge_swift)
        self.assertIn("setFlyMousePaused:", bridge_swift)
        self.assertNotIn("listBluetoothDevices", bridge_swift)
        self.assertNotIn("connectBluetoothAsync", bridge_swift)
        self.assertNotIn("setVolumeMouseMode", bridge_swift)

        tls_swift = (IOS_APP_DIR / "Sources" / "PinnedSessionManager.swift").read_text(encoding="utf-8")
        self.assertIn("SHA256.hash(data: der)", tls_swift)
        self.assertIn("tls_downgrade_blocked", tls_swift)
        self.assertIn("blocked_non_lan_url", tls_swift)
        self.assertIn("func uploadFile(", tls_swift)
        self.assertIn("startAccessingSecurityScopedResource()", tls_swift)
        self.assertIn("stopAccessingSecurityScopedResource()", tls_swift)
        self.assertIn("func downloadFile(", tls_swift)
        self.assertIn("func nativeFetchBinary(", tls_swift)
        self.assertIn("empty_binary_response", tls_swift)
        self.assertIn("http_\\(status): \\(detail)", tls_swift)

        disc_swift = (IOS_APP_DIR / "Sources" / "LanDiscoveryManager.swift").read_text(encoding="utf-8")
        self.assertIn("MYCOMPUTER_DISCOVER_V2", disc_swift)
        self.assertIn("pivotlink-discovery-v2", disc_swift)
        self.assertIn("HMAC<SHA256>", disc_swift)
        self.assertIn("resendInterval: TimeInterval = 0.30", disc_swift)
        self.assertIn("sendProbePacket()", disc_swift)

    def test_ios_native_file_qr_and_strict_navigation_policy(self) -> None:
        vc_swift = (IOS_APP_DIR / "Sources" / "WebViewController.swift").read_text(encoding="utf-8")
        self.assertIn("mediaTypesRequiringUserActionForPlayback = .all", vc_swift)
        self.assertIn("window.__onNativePause", vc_swift)
        self.assertIn("UIDocumentPickerDelegate", vc_swift)
        self.assertIn("UIDocumentPickerViewController", vc_swift)
        self.assertIn("window.__onFilePickResult", vc_swift)
        self.assertIn("window.__onQrResult", vc_swift)
        self.assertIn("window.__onNativeBinaryDone", vc_swift)
        self.assertIn("QrScannerViewController", vc_swift)
        self.assertIn("bundledWebDirUrl", vc_swift)
        # Strict navigation guard: WebViewController must NOT allow top-level remote LAN HTTP navigation
        nav_idx = vc_swift.index("decidePolicyFor navigationAction")
        nav_section = vc_swift[nav_idx:nav_idx + 1200]
        self.assertNotIn("LanUrlPolicy.isAllowedLanHttpUrl", nav_section)
        self.assertIn("url.isFileURL", nav_section)
        self.assertIn("decisionHandler(.cancel)", nav_section)

        qr_swift = (IOS_APP_DIR / "Sources" / "QrScannerViewController.swift").read_text(encoding="utf-8")
        self.assertIn("AVCaptureSession", qr_swift)
        self.assertIn("AVCaptureMetadataOutput", qr_swift)
        self.assertIn("metadataObjectTypes = [.qr]", qr_swift)
        self.assertIn("AVCaptureDevice.authorizationStatus(for: .video)", qr_swift)

    def test_ci_has_macos_ios_build_job(self) -> None:
        ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("ios-build:", ci)
        self.assertIn("runs-on: macos-15", ci)
        self.assertIn("which xcodegen || brew install xcodegen", ci)
        self.assertIn("xcodegen generate", ci)
        self.assertIn("-destination 'generic/platform=iOS'", ci)
        self.assertIn("CODE_SIGNING_ALLOWED=NO", ci)
        self.assertIn("Release-iphoneos/MyComputeriOS.app", ci)
        self.assertIn('test -d "$APP_DIR"', ci)


if __name__ == "__main__":
    unittest.main()
