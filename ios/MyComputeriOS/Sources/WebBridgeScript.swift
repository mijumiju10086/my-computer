import Foundation

/// Generates the WKUserScript shim injected at document start to bridge tablet.html with native iOS APIs.
/// Intentionally omits Bluetooth SPP and hardware volume-button remapping (unsupported on iOS) so no dead UI appears.
enum WebBridgeScript {
    static func build(
        deviceModel: String,
        isTablet: Bool,
        hasFlyMouseSensors: Bool,
        initialClipboard: String,
        initialDiscoveredJson: String
    ) -> String {
        let modelLit = jsStringLiteral(deviceModel)
        let clipLit = jsStringLiteral(initialClipboard)
        let discLit = jsStringLiteral(initialDiscoveredJson)
        let tabletLit = isTablet ? "true" : "false"
        let flyLit = (!isTablet && hasFlyMouseSensors) ? "true" : "false"

        return """
        (function() {
          window.__MC_IOS__ = true;
          var _state = {
            deviceModel: \(modelLit),
            isTablet: \(tabletLit),
            hasFlyMouse: \(flyLit),
            clipboard: \(clipLit),
            discoveredJson: \(discLit)
          };
          window.__iosUpdateCache = function(key, val) {
            _state[key] = val;
          };
          function post(action, payload) {
            try {
              if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.iosBridge) {
                window.webkit.messageHandlers.iosBridge.postMessage({
                  action: action,
                  payload: payload || {}
                });
              }
            } catch (_) {}
          }
          window.AndroidBridge = {
            getDeviceModel: function() { return _state.deviceModel; },
            isTabletDevice: function() { return !!_state.isTablet; },
            hasFlyMouseSensors: function() { return !_state.isTablet && !!_state.hasFlyMouse; },
            vibrate: function(ms) { post('vibrate', { ms: Number(ms || 12) }); },
            setTheme: function(dark) { post('setTheme', { dark: !!dark }); },
            setOrientation: function(mode) { post('setOrientation', { mode: String(mode || 'auto') }); },
            setPinnedFingerprint: function(fp) { post('setPinnedFingerprint', { fp: String(fp || '') }); },
            setPinnedFingerprintForHost: function(host, fp) {
              post('setPinnedFingerprintForHost', { host: String(host || ''), fp: String(fp || '') });
            },
            setPairedPc: function(url, tok) {
              post('setPairedPc', { url: String(url || ''), token: String(tok || '') });
            },
            scanPcs: function() { post('scanPcs', {}); },
            getDiscoveredPcs: function() { return _state.discoveredJson || '[]'; },
            nativeFetchAsync: function(reqId, url, method, headersJson, body, timeoutMs) {
              post('nativeFetchAsync', {
                reqId: String(reqId || ''),
                url: String(url || ''),
                method: String(method || 'GET'),
                headersJson: String(headersJson || ''),
                body: body === undefined || body === null ? null : String(body),
                timeoutMs: Number(timeoutMs || 2500)
              });
            },
            sendCmd: function(url, token, body) {
              post('sendCmd', {
                url: String(url || ''),
                token: String(token || ''),
                body: String(body || '')
              });
            },
            clearCmdSession: function() { post('clearCmdSession', {}); },
            setClipboardText: function(txt) {
              _state.clipboard = String(txt || '');
              post('setClipboardText', { text: _state.clipboard });
              return true;
            },
            getClipboardText: function() {
              post('refreshClipboardCache', {});
              return _state.clipboard || '';
            },
            startFlyMouse: function(engine) {
              if (_state.isTablet || !_state.hasFlyMouse) {
                return '飞鼠功能仅支持 iPhone，iPad 不可用';
              }
              post('startFlyMouse', { engine: String(engine || 'gyro') });
              return '';
            },
            stopFlyMouse: function() { post('stopFlyMouse', {}); },
            setFlyMouseDpi: function(dpi) { post('setFlyMouseDpi', { dpi: Number(dpi || 1.0) }); },
            setFlyMouseInvertAxes: function(inv) { post('setFlyMouseInvertAxes', { invert: !!inv }); },
            recalibrateFlyMouse: function() { post('recalibrateFlyMouse', {}); },
            notifyFlyMouseClickImpulse: function() { post('notifyFlyMouseClickImpulse', {}); }
          };
        })();
        """
    }

    static func jsStringLiteral(_ str: String) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: [str], options: []),
              let arrStr = String(data: data, encoding: .utf8),
              arrStr.count >= 2 else {
            return "\"\""
        }
        return String(arrStr.dropFirst().dropLast())
    }
}
