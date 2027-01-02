import UIKit
import WebKit
import UniformTypeIdentifiers

/// Main WKWebView host rendering the unified tablet.html/tablet.css UI with native iOS LAN,
/// TLS pinning, CoreMotion fly-mouse (iPhone-only), UIDocumentPicker file transfer, and AVFoundation QR scan.
final class WebViewController: UIViewController, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate, UIDocumentPickerDelegate {
    private var webView: WKWebView!
    private let sessionManager = PinnedSessionManager()
    private let discoveryManager = LanDiscoveryManager()
    private let flyMouse = FlyMouseEngine()
    private let lightImpact = UIImpactFeedbackGenerator(style: .light)
    private let mediumImpact = UIImpactFeedbackGenerator(style: .medium)

    private var darkStatusBar = false
    private var preferredOrientationsMask: UIInterfaceOrientationMask = .allButUpsideDown
    private var bundledWebDirUrl: URL?
    private var pendingUploadBaseUrl: String = ""
    private var pendingUploadToken: String = ""

    override var preferredStatusBarStyle: UIStatusBarStyle {
        darkStatusBar ? .lightContent : .darkContent
    }

    override var supportedInterfaceOrientations: UIInterfaceOrientationMask {
        preferredOrientationsMask
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        bundledWebDirUrl = Bundle.main.url(forResource: "Web", withExtension: nil)?.standardizedFileURL

        let isTablet = UIDevice.current.userInterfaceIdiom != .phone
        let modelName = UIDevice.current.name.isEmpty
            ? (isTablet ? "iPad" : "iPhone")
            : UIDevice.current.name
        let initialClip = UIPasteboard.general.string ?? ""

        let config = WKWebViewConfiguration()
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = .all // Default silent policy
        let ucc = WKUserContentController()
        let shimJs = WebBridgeScript.build(
            deviceModel: modelName,
            isTablet: isTablet,
            hasFlyMouseSensors: flyMouse.isAvailable,
            initialClipboard: initialClip,
            initialDiscoveredJson: discoveryManager.currentPcsJson()
        )
        ucc.addUserScript(WKUserScript(source: shimJs, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        ucc.add(self, name: "iosBridge")
        config.userContentController = ucc

        webView = WKWebView(frame: view.bounds, configuration: config)
        webView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.scrollView.bounces = false
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        view.addSubview(webView)

        setupCallbacks()
        loadBundledWebUi()

        NotificationCenter.default.addObserver(
            self,
            selector: #selector(onDidBecomeActive),
            name: UIApplication.didBecomeActiveNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(onWillResignActive),
            name: UIApplication.willResignActiveNotification,
            object: nil
        )
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
        flyMouse.stop()
        sessionManager.invalidate()
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "iosBridge")
    }

    private func setupCallbacks() {
        discoveryManager.onDiscoveredUpdate = { [weak self] _ in
            guard let self = self else { return }
            let jsonStr = self.discoveryManager.currentPcsJson()
            let lit = WebBridgeScript.jsStringLiteral(jsonStr)
            self.evalJs("window.__iosUpdateCache && window.__iosUpdateCache('discoveredJson', \(lit));")
            self.evalJs("window.__onDiscoveredPcs && window.__onDiscoveredPcs(\(jsonStr));")
        }

        flyMouse.onDelta = { [weak self] dx, dy in
            DispatchQueue.main.async {
                self?.evalJs("window.__onFlyMouseDelta && window.__onFlyMouseDelta(\(dx), \(dy));")
            }
        }

        flyMouse.onTelemetry = { [weak self] statusText, metricText in
            DispatchQueue.main.async {
                let payload: [String: String] = ["statusText": statusText, "metricText": metricText]
                if let data = try? JSONSerialization.data(withJSONObject: payload),
                   let raw = String(data: data, encoding: .utf8) {
                    let lit = WebBridgeScript.jsStringLiteral(raw)
                    self?.evalJs("window.__onFlyMouseTelemetry && window.__onFlyMouseTelemetry(\(lit));")
                }
            }
        }
    }

    private func loadBundledWebUi() {
        if let webDir = bundledWebDirUrl {
            let htmlUrl = webDir.appendingPathComponent("tablet.html")
            if FileManager.default.fileExists(atPath: htmlUrl.path) {
                webView.loadFileURL(htmlUrl, allowingReadAccessTo: webDir)
                discoveryManager.scanOnce()
                return
            }
        }
        let fallback = "<html><body style='font-family:-apple-system;padding:24px;'><h3>My Computer iOS</h3><p>Missing bundled tablet.html resource.</p></body></html>"
        webView.loadHTMLString(fallback, baseURL: nil)
    }

    @objc private func onDidBecomeActive() {
        refreshClipboardCache()
        discoveryManager.scanOnce()
    }

    @objc private func onWillResignActive() {
        flyMouse.stop()
        evalJs("window.__onNativePause && window.__onNativePause();")
    }

    private func refreshClipboardCache() {
        let txt = UIPasteboard.general.string ?? ""
        let lit = WebBridgeScript.jsStringLiteral(txt)
        evalJs("window.__iosUpdateCache && window.__iosUpdateCache('clipboard', \(lit));")
    }

    private func evalJs(_ js: String) {
        if Thread.isMainThread {
            webView?.evaluateJavaScript(js, completionHandler: nil)
        } else {
            DispatchQueue.main.async { [weak self] in
                self?.webView?.evaluateJavaScript(js, completionHandler: nil)
            }
        }
    }

    private func emitFilePickResult(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj),
              let raw = String(data: data, encoding: .utf8) else { return }
        let lit = WebBridgeScript.jsStringLiteral(raw)
        evalJs("window.__onFilePickResult && window.__onFilePickResult(\(lit));")
    }

    private func emitBridgeResult(action: String, payload: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let raw = String(data: data, encoding: .utf8) else { return }
        let actLit = WebBridgeScript.jsStringLiteral(action)
        let rawLit = WebBridgeScript.jsStringLiteral(raw)
        evalJs("window.__onIosBridgeResult && window.__onIosBridgeResult(\(actLit), \(rawLit));")
    }

    private func parseHeadersJson(_ headersJson: String) -> [String: String] {
        var headers: [String: String] = [:]
        if let hd = headersJson.data(using: .utf8),
           let parsed = try? JSONSerialization.jsonObject(with: hd) as? [String: Any] {
            for (k, v) in parsed {
                headers[k] = String(describing: v)
            }
        }
        return headers
    }

    private func presentDocumentPicker(imagesOnly: Bool) {
        let types: [UTType] = imagesOnly ? [.image] : [.item]
        let picker = UIDocumentPickerViewController(forOpeningContentTypes: types, asCopy: false)
        picker.delegate = self
        picker.allowsMultipleSelection = true
        present(picker, animated: true)
    }

    private func presentQrScanner() {
        let scanner = QrScannerViewController()
        scanner.modalPresentationStyle = .fullScreen
        scanner.onQrScanned = { [weak self] rawCode in
            let lit = WebBridgeScript.jsStringLiteral(rawCode)
            self?.evalJs("window.__onQrResult && window.__onQrResult(\(lit));")
            self?.emitBridgeResult(action: "scanQr", payload: ["ok": true, "raw": rawCode])
        }
        scanner.onCancelled = { [weak self] errMsg in
            if let err = errMsg, !err.isEmpty {
                let lit = WebBridgeScript.jsStringLiteral(err)
                self?.evalJs("window.showToast && window.showToast(\(lit));")
                self?.emitBridgeResult(action: "scanQr", payload: ["ok": false, "error": err])
            } else {
                self?.emitBridgeResult(action: "scanQr", payload: ["ok": false, "cancelled": true])
            }
        }
        present(scanner, animated: true)
    }

    private func uploadSelectedFilesSequentially(_ urls: [URL], baseUrl: String, token: String) {
        let total = urls.count
        var okCount = 0
        var firstError = ""

        func next(_ idx: Int) {
            if idx >= total {
                self.emitFilePickResult([
                    "phase": "done",
                    "ok": okCount == total && total > 0,
                    "okCount": okCount,
                    "total": total,
                    "error": firstError
                ])
                return
            }
            let fileUrl = urls[idx]
            let fname = fileUrl.lastPathComponent
            self.emitFilePickResult([
                "phase": "progress",
                "index": idx + 1,
                "total": total,
                "filename": fname
            ])
            self.sessionManager.uploadFile(baseUrl: baseUrl, token: token, fileUrl: fileUrl) { ok, _, err in
                if ok {
                    okCount += 1
                } else if firstError.isEmpty {
                    firstError = err.isEmpty ? fname : "\(err)（\(fname)）"
                }
                next(idx + 1)
            }
        }
        next(0)
    }

    // MARK: - UIDocumentPickerDelegate
    func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
        guard !urls.isEmpty else {
            emitFilePickResult(["phase": "cancelled", "ok": false, "total": 0, "okCount": 0, "error": ""])
            return
        }
        uploadSelectedFilesSequentially(urls, baseUrl: pendingUploadBaseUrl, token: pendingUploadToken)
    }

    func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) {
        emitFilePickResult(["phase": "cancelled", "ok": false, "total": 0, "okCount": 0, "error": ""])
    }

    // MARK: - WKScriptMessageHandler
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "iosBridge",
              let dict = message.body as? [String: Any],
              let action = dict["action"] as? String else {
            return
        }
        let payload = (dict["payload"] as? [String: Any]) ?? [:]

        switch action {
        case "vibrate":
            let ms = (payload["ms"] as? Double) ?? 12
            if ms >= 18 {
                mediumImpact.impactOccurred()
            } else {
                lightImpact.impactOccurred()
            }

        case "setTheme":
            darkStatusBar = (payload["dark"] as? Bool) ?? false
            setNeedsStatusBarAppearanceUpdate()

        case "setOrientation":
            let mode = (payload["mode"] as? String) ?? "auto"
            preferredOrientationsMask = (mode == "landscape") ? .landscape : .allButUpsideDown
            if #available(iOS 16.0, *) {
                setNeedsUpdateOfSupportedInterfaceOrientations()
            }

        case "setPinnedFingerprint":
            let fp = (payload["fp"] as? String) ?? ""
            sessionManager.setPinnedFingerprint(fp)

        case "setPinnedFingerprintForHost":
            let host = (payload["host"] as? String) ?? ""
            let fp = (payload["fp"] as? String) ?? ""
            sessionManager.setPinnedFingerprintForHost(host, hex: fp)

        case "setPairedPc":
            break

        case "scanPcs":
            discoveryManager.scanOnce()

        case "scanQr":
            presentQrScanner()

        case "nativeFetchAsync":
            let reqId = (payload["reqId"] as? String) ?? ""
            let url = (payload["url"] as? String) ?? ""
            let method = (payload["method"] as? String) ?? "GET"
            let headersJson = (payload["headersJson"] as? String) ?? ""
            let body = payload["body"] as? String
            let timeoutMs = (payload["timeoutMs"] as? Int) ?? 2500
            let headers = parseHeadersJson(headersJson)
            sessionManager.nativeFetch(urlString: url, method: method, headers: headers, body: body, timeoutMs: timeoutMs) { [weak self] status, ok, respBody, err in
                let resObj: [String: Any] = ["status": status, "ok": ok, "body": respBody, "error": err]
                guard let data = try? JSONSerialization.data(withJSONObject: resObj),
                      let raw = String(data: data, encoding: .utf8) else { return }
                let idLit = WebBridgeScript.jsStringLiteral(reqId)
                let rawLit = WebBridgeScript.jsStringLiteral(raw)
                self?.evalJs("window.__onNativeFetchDone && window.__onNativeFetchDone(\(idLit), \(rawLit));")
            }

        case "nativeFetchBinaryAsync":
            let reqId = (payload["reqId"] as? String) ?? ""
            let url = (payload["url"] as? String) ?? ""
            let method = (payload["method"] as? String) ?? "GET"
            let headersJson = (payload["headersJson"] as? String) ?? ""
            let base64Body = payload["base64Body"] as? String
            let timeoutMs = (payload["timeoutMs"] as? Int) ?? 12000
            let headers = parseHeadersJson(headersJson)
            sessionManager.nativeFetchBinary(urlString: url, method: method, headers: headers, base64Body: base64Body, timeoutMs: timeoutMs) { [weak self] status, ok, b64Out, err in
                let isSuccess = ok && (200...299).contains(status)
                let resObj: [String: Any] = [
                    "status": status,
                    "ok": isSuccess,
                    "base64": isSuccess ? b64Out : "",
                    "error": isSuccess ? "" : (err.isEmpty ? "http_\(status)" : err)
                ]
                guard let data = try? JSONSerialization.data(withJSONObject: resObj),
                      let raw = String(data: data, encoding: .utf8) else { return }
                let idLit = WebBridgeScript.jsStringLiteral(reqId)
                let rawLit = WebBridgeScript.jsStringLiteral(raw)
                self?.evalJs("window.__onNativeBinaryDone && window.__onNativeBinaryDone(\(idLit), \(rawLit));")
            }

        case "uploadFilesNative":
            pendingUploadBaseUrl = (payload["serverUrl"] as? String) ?? ""
            pendingUploadToken = (payload["token"] as? String) ?? ""
            let imagesOnly = (payload["imagesOnly"] as? Bool) ?? false
            presentDocumentPicker(imagesOnly: imagesOnly)

        case "downloadFile":
            let url = (payload["url"] as? String) ?? ""
            let token = (payload["token"] as? String) ?? ""
            let filename = (payload["filename"] as? String) ?? "download.bin"
            sessionManager.downloadFile(urlString: url, token: token, filename: filename) { [weak self] localUrl, err in
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    guard let localUrl = localUrl else {
                        self.emitFilePickResult([
                            "phase": "download_error",
                            "ok": false,
                            "filename": filename,
                            "error": err.isEmpty ? "下载失败" : err
                        ])
                        return
                    }
                    let ac = UIActivityViewController(activityItems: [localUrl], applicationActivities: nil)
                    if let pop = ac.popoverPresentationController {
                        pop.sourceView = self.view
                        pop.sourceRect = CGRect(x: self.view.bounds.midX, y: self.view.bounds.midY, width: 1, height: 1)
                        pop.permittedArrowDirections = []
                    }
                    ac.completionWithItemsHandler = { _, completed, _, _ in
                        if completed {
                            self.emitFilePickResult([
                                "phase": "download_done",
                                "ok": true,
                                "filename": filename,
                                "error": ""
                            ])
                        }
                    }
                    self.present(ac, animated: true)
                }
            }

        case "sendCmd":
            let url = (payload["url"] as? String) ?? ""
            let token = (payload["token"] as? String) ?? ""
            let body = (payload["body"] as? String) ?? ""
            sessionManager.sendCmd(urlString: url, token: token, body: body) { [weak self] status, uipi, err in
                let errLit = WebBridgeScript.jsStringLiteral(err)
                self?.evalJs("window.__onNativeCmdResult && window.__onNativeCmdResult(\(status), \(uipi ? "true" : "false"), \(errLit));")
            }

        case "clearCmdSession":
            break

        case "setClipboardText":
            let txt = (payload["text"] as? String) ?? ""
            UIPasteboard.general.string = txt
            emitBridgeResult(action: "clipboard", payload: ["text": txt])

        case "refreshClipboardCache":
            refreshClipboardCache()

        case "startFlyMouse":
            let engine = (payload["engine"] as? String) ?? "gyro"
            let err = flyMouse.start(mode: engine)
            let ok = err.isEmpty
            let errLit = WebBridgeScript.jsStringLiteral(err)
            evalJs("window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(\(ok ? "true" : "false"), \(errLit));")
            emitBridgeResult(action: "startFlyMouse", payload: ["ok": ok, "error": err])

        case "stopFlyMouse":
            flyMouse.stop()

        case "setFlyMousePaused":
            let paused = (payload["paused"] as? Bool) ?? false
            flyMouse.setPaused(paused)

        case "setFlyMouseDpi":
            let dpi = (payload["dpi"] as? Double) ?? 1.0
            flyMouse.setDpi(dpi)

        case "setFlyMouseInvertAxes":
            let inv = (payload["invert"] as? Bool) ?? false
            flyMouse.setInvertAxes(inv)

        case "recalibrateFlyMouse":
            flyMouse.recalibrate()

        case "notifyFlyMouseClickImpulse":
            flyMouse.notifyClickImpulse()

        default:
            break
        }
    }

    // MARK: - WKNavigationDelegate
    // Security policy: allow ONLY bundled local Web resources (file:// inside Bundle.main/Web) and internal about:blank.
    // Cancel all remote http(s) top-level navigations so the WebView never escapes the local shell (LAN API traffic goes via nativeFetchAsync).
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.isFileURL, let webDir = bundledWebDirUrl {
            let targetPath = url.standardizedFileURL.path
            let basePath = webDir.path.hasSuffix("/") ? webDir.path : (webDir.path + "/")
            if targetPath == webDir.path || targetPath.hasPrefix(basePath) {
                decisionHandler(.allow)
                return
            }
            decisionHandler(.cancel)
            return
        }
        if url.absoluteString == "about:blank" && navigationAction.navigationType == .other {
            decisionHandler(.allow)
            return
        }
        decisionHandler(.cancel)
    }

    // MARK: - WKUIDelegate (alert / confirm / prompt)
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let ac = UIAlertController(title: "My Computer", message: message, preferredStyle: .alert)
        ac.addAction(UIAlertAction(title: "好", style: .default) { _ in completionHandler() })
        present(ac, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let ac = UIAlertController(title: "My Computer", message: message, preferredStyle: .alert)
        ac.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(false) })
        ac.addAction(UIAlertAction(title: "确定", style: .default) { _ in completionHandler(true) })
        present(ac, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let ac = UIAlertController(title: "My Computer", message: prompt, preferredStyle: .alert)
        ac.addTextField { $0.text = defaultText }
        ac.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(nil) })
        ac.addAction(UIAlertAction(title: "确定", style: .default) { _ in completionHandler(ac.textFields?.first?.text) })
        present(ac, animated: true)
    }
}
