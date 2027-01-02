import UIKit
import WebKit

/// Main WKWebView host rendering the unified tablet.html/tablet.css UI with native iOS LAN, TLS pinning, and CoreMotion fly-mouse.
final class WebViewController: UIViewController, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate {
    private var webView: WKWebView!
    private let sessionManager = PinnedSessionManager()
    private let discoveryManager = LanDiscoveryManager()
    private let flyMouse = FlyMouseEngine()
    private let lightImpact = UIImpactFeedbackGenerator(style: .light)
    private let mediumImpact = UIImpactFeedbackGenerator(style: .medium)

    private var darkStatusBar = false
    private var preferredOrientationsMask: UIInterfaceOrientationMask = .allButUpsideDown

    override var preferredStatusBarStyle: UIStatusBarStyle {
        darkStatusBar ? .lightContent : .darkContent
    }

    override var supportedInterfaceOrientations: UIInterfaceOrientationMask {
        preferredOrientationsMask
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground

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
        discoveryManager.onDiscoveredUpdate = { [weak self] pcs in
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
        if let webDir = Bundle.main.url(forResource: "Web", withExtension: nil) {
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

        case "nativeFetchAsync":
            let reqId = (payload["reqId"] as? String) ?? ""
            let url = (payload["url"] as? String) ?? ""
            let method = (payload["method"] as? String) ?? "GET"
            let headersJson = (payload["headersJson"] as? String) ?? ""
            let body = payload["body"] as? String
            let timeoutMs = (payload["timeoutMs"] as? Int) ?? 2500
            var headers: [String: String] = [:]
            if let hd = headersJson.data(using: .utf8),
               let parsed = try? JSONSerialization.jsonObject(with: hd) as? [String: Any] {
                for (k, v) in parsed {
                    headers[k] = String(describing: v)
                }
            }
            sessionManager.nativeFetch(urlString: url, method: method, headers: headers, body: body, timeoutMs: timeoutMs) { [weak self] status, ok, respBody, err in
                let resObj: [String: Any] = ["status": status, "ok": ok, "body": respBody, "error": err]
                guard let data = try? JSONSerialization.data(withJSONObject: resObj),
                      let raw = String(data: data, encoding: .utf8) else { return }
                let idLit = WebBridgeScript.jsStringLiteral(reqId)
                let rawLit = WebBridgeScript.jsStringLiteral(raw)
                self?.evalJs("window.__onNativeFetchDone && window.__onNativeFetchDone(\(idLit), \(rawLit));")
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

        case "refreshClipboardCache":
            refreshClipboardCache()

        case "startFlyMouse":
            let engine = (payload["engine"] as? String) ?? "gyro"
            let err = flyMouse.start(mode: engine)
            let ok = err.isEmpty
            let errLit = WebBridgeScript.jsStringLiteral(err)
            evalJs("window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(\(ok ? "true" : "false"), \(errLit));")

        case "stopFlyMouse":
            flyMouse.stop()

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
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.isFileURL {
            decisionHandler(.allow)
            return
        }
        if LanUrlPolicy.isAllowedLanHttpUrl(url.absoluteString) {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
        }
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
