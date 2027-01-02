import Foundation
import CryptoKit
import Security

/// URLSession manager enforcing per-host SHA-256 certificate pinning and fail-closed TLS downgrade protection.
final class PinnedSessionManager: NSObject, URLSessionDelegate {
    private let lock = NSLock()
    private var hostPins: [String: String] = [:]
    private var globalPin: String = ""
    private lazy var session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.waitsForConnectivity = false
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.urlCache = nil
        cfg.httpCookieAcceptPolicy = .never
        cfg.httpShouldSetCookies = false
        cfg.timeoutIntervalForRequest = 10
        cfg.timeoutIntervalForResource = 30
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    func setPinnedFingerprint(_ hex: String) {
        let clean = Self.normalizeSha256(hex)
        lock.lock()
        globalPin = clean
        lock.unlock()
    }

    func setPinnedFingerprintForHost(_ host: String, hex: String) {
        let h = host.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let clean = Self.normalizeSha256(hex)
        guard !h.isEmpty else { return }
        lock.lock()
        if clean.isEmpty {
            hostPins.removeValue(forKey: h)
        } else {
            hostPins[h] = clean
        }
        lock.unlock()
    }

    func expectedPin(for host: String) -> String {
        let h = host.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        lock.lock()
        let pin = hostPins[h] ?? globalPin
        lock.unlock()
        return pin
    }

    func isHostTlsLocked(_ host: String) -> Bool {
        let h = host.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        lock.lock()
        let locked = !(hostPins[h] ?? "").isEmpty
        lock.unlock()
        return locked
    }

    static func normalizeSha256(_ raw: String) -> String {
        let hex = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: ":", with: "")
            .lowercased()
        guard hex.count == 64, hex.allSatisfy({ ("0"..."9").contains($0) || ("a"..."f").contains($0) }) else {
            return ""
        }
        return hex
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        let host = challenge.protectionSpace.host.lowercased()
        let expected = expectedPin(for: host)
        guard !expected.isEmpty else {
            // Fail-closed: never accept self-signed LAN TLS without an explicit 64-hex SHA-256 pin.
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        let der = SecCertificateCopyData(leaf) as Data
        let digest = SHA256.hash(data: der)
        let actualHex = digest.map { String(format: "%02x", $0) }.joined()
        if actualHex == expected {
            completionHandler(.useCredential, URLCredential(trust: trust))
        } else {
            completionHandler(.cancelAuthenticationChallenge, nil)
        }
    }

    func nativeFetch(
        urlString: String,
        method: String,
        headers: [String: String],
        body: String?,
        timeoutMs: Int,
        completion: @escaping (_ status: Int, _ ok: Bool, _ body: String, _ error: String) -> Void
    ) {
        guard LanUrlPolicy.isAllowedLanHttpUrl(urlString), let url = URL(string: urlString) else {
            completion(0, false, "", "blocked_non_lan_url")
            return
        }
        let host = (url.host ?? "").lowercased()
        let scheme = (url.scheme ?? "").lowercased()
        let path = url.path
        // Fail-closed downgrade guard: once a host is TLS-pinned, block plaintext HTTP except /api/info & /api/pair.
        if scheme == "http" && isHostTlsLocked(host) && path != "/api/info" && path != "/api/pair" {
            completion(0, false, "", "tls_downgrade_blocked")
            return
        }

        var req = URLRequest(url: url)
        req.httpMethod = method.isEmpty ? "GET" : method.uppercased()
        req.timeoutInterval = max(1.0, min(60.0, Double(timeoutMs) / 1000.0))
        for (k, v) in headers {
            if k.lowercased() == "host" || k.lowercased() == "content-length" { continue }
            req.setValue(v, forHTTPHeaderField: k)
        }
        if let b = body, req.httpMethod != "GET" && req.httpMethod != "HEAD" {
            req.httpBody = b.data(using: .utf8)
            if req.value(forHTTPHeaderField: "Content-Type") == nil {
                req.setValue("application/json; charset=utf-8", forHTTPHeaderField: "Content-Type")
            }
        }

        let task = session.dataTask(with: req) { data, response, err in
            if let err = err {
                completion(0, false, "", err.localizedDescription)
                return
            }
            guard let httpResp = response as? HTTPURLResponse else {
                completion(0, false, "", "invalid_http_response")
                return
            }
            let txt = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
            let ok = (200...299).contains(httpResp.statusCode)
            completion(httpResp.statusCode, ok, txt, "")
        }
        task.resume()
    }

    func sendCmd(
        urlString: String,
        token: String,
        body: String,
        completion: @escaping (_ status: Int, _ uipiBlocked: Bool, _ error: String) -> Void
    ) {
        var headers: [String: String] = ["Content-Type": "application/json; charset=utf-8"]
        if !token.isEmpty {
            headers["X-Tablet-Token"] = token
            headers["X-MyComputer-Token"] = token
        }
        nativeFetch(urlString: urlString, method: "POST", headers: headers, body: body, timeoutMs: 2500) { status, _, respBody, err in
            if status == 0 {
                completion(0, false, err)
                return
            }
            var uipi = false
            if let d = respBody.data(using: .utf8),
               let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
               let flag = obj["uipiBlocked"] as? Bool {
                uipi = flag
            }
            completion(status, uipi, status == 401 || status == 403 ? "unauthorized" : "")
        }
    }

    func invalidate() {
        session.invalidateAndCancel()
    }
}
