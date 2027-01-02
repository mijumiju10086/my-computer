import Foundation
import CryptoKit
import Darwin

struct DiscoveredPc: Codable, Equatable {
    let pcName: String
    let host: String
    let port: Int
    let version: String
    let url: String
}

/// UDP LAN discovery client (port 19812) supporting proto=2 HMAC-SHA256 verification and v1 sender-IP fallback.
final class LanDiscoveryManager {
    private static let discoveryPort: UInt16 = 19812
    private static let discoveryKey = SymmetricKey(data: Data("pivotlink-discovery-v2".utf8))
    private static let maxSkewSeconds: Int64 = 300

    private let queue = DispatchQueue(label: "com.pivotlink.ios.discovery", qos: .utility)
    private let lock = NSLock()
    private var foundByHost: [String: DiscoveredPc] = [:]
    private var isScanning = false
    var onDiscoveredUpdate: (([DiscoveredPc]) -> Void)?

    func currentPcs() -> [DiscoveredPc] {
        lock.lock()
        let list = Array(foundByHost.values).sorted { $0.pcName.localizedCaseInsensitiveCompare($1.pcName) == .orderedAscending }
        lock.unlock()
        return list
    }

    func currentPcsJson() -> String {
        let list = currentPcs()
        guard let data = try? JSONEncoder().encode(list),
              let str = String(data: data, encoding: .utf8) else {
            return "[]"
        }
        return str
    }

    func scanOnce() {
        lock.lock()
        if isScanning {
            lock.unlock()
            return
        }
        isScanning = true
        lock.unlock()

        queue.async { [weak self] in
            guard let self = self else { return }
            defer {
                self.lock.lock()
                self.isScanning = false
                self.lock.unlock()
            }
            self.runUdpProbeCycle()
        }
    }

    private func runUdpProbeCycle() {
        let fd = Darwin.socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP)
        guard fd >= 0 else { return }
        defer { Darwin.close(fd) }

        var yes: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &yes, socklen_t(MemoryLayout<Int32>.size))
        _ = setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))

        var tv = timeval(tv_sec: 0, tv_usec: 150_000)
        _ = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

        let nonce = Self.randomHexNonce(bytes: 8)
        let probe = "MYCOMPUTER_DISCOVER_V2 \(nonce)"
        let probeBytes = Array(probe.utf8)

        var bcastAddr = sockaddr_in()
        bcastAddr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        bcastAddr.sin_family = sa_family_t(AF_INET)
        bcastAddr.sin_port = Self.discoveryPort.bigEndian
        bcastAddr.sin_addr = in_addr(s_addr: INADDR_BROADCAST)

        func sendProbePacket() {
            withUnsafePointer(to: &bcastAddr) { ptr in
                ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                    _ = sendto(fd, probeBytes, probeBytes.count, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
        }

        // Brief settle before first broadcast + periodic 300ms re-broadcast across the timeout window
        // so iOS 14+ Local Network permission prompts or single-packet UDP drops do not yield empty [].
        Thread.sleep(forTimeInterval: 0.05)
        let startTs = Date()
        let deadline = startTs.addingTimeInterval(2.1)
        let resendInterval: TimeInterval = 0.30
        var lastSendTs = Date.distantPast
        var recvBuf = [UInt8](repeating: 0, count: 2048)

        while Date() < deadline {
            let now = Date()
            if now.timeIntervalSince(lastSendTs) >= resendInterval {
                sendProbePacket()
                lastSendTs = now
            }
            var srcAddr = sockaddr_in()
            var srcLen = socklen_t(MemoryLayout<sockaddr_in>.size)
            let n = withUnsafeMutablePointer(to: &srcAddr) { ptr -> Int in
                ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                    recvfrom(fd, &recvBuf, recvBuf.count, 0, sa, &srcLen)
                }
            }
            if n <= 0 { continue }
            var ipBuf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
            var addrCopy = srcAddr.sin_addr
            guard inet_ntop(AF_INET, &addrCopy, &ipBuf, socklen_t(INET_ADDRSTRLEN)) != nil else { continue }
            let senderIp = String(cString: ipBuf)
            let data = Data(recvBuf[0..<n])
            if let pc = Self.parseAndVerifyPacket(data, senderIp: senderIp, expectedNonce: nonce) {
                var didChange = false
                lock.lock()
                if foundByHost[pc.host] != pc {
                    foundByHost[pc.host] = pc
                    didChange = true
                }
                lock.unlock()
                if didChange {
                    let snapshot = currentPcs()
                    DispatchQueue.main.async { [weak self] in
                        self?.onDiscoveredUpdate?(snapshot)
                    }
                }
            }
        }
    }

    static func parseAndVerifyPacket(_ data: Data, senderIp: String, expectedNonce: String) -> DiscoveredPc? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let service = obj["service"] as? String,
              service == "mycomputer_pc",
              let port = obj["port"] as? Int,
              (1...65535).contains(port) else {
            return nil
        }
        let version = (obj["version"] as? String) ?? ""
        let rawHost = ((obj["host"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedHost = rawHost.isEmpty ? senderIp : rawHost
        guard LanUrlPolicy.isPrivateOrLoopbackIPv4(resolvedHost) else { return nil }

        let proto = (obj["proto"] as? Int) ?? 1
        if proto >= 2 {
            guard let auth = obj["auth"] as? String, auth == "hmac-sha256",
                  let tsNum = obj["ts"] as? Int64 ?? (obj["ts"] as? Int).map(Int64.init),
                  let nonce = obj["nonce"] as? String,
                  let sig = obj["sig"] as? String else {
                return nil
            }
            let now = Int64(Date().timeIntervalSince1970)
            if abs(now - tsNum) > maxSkewSeconds { return nil }
            if !expectedNonce.isEmpty && !nonce.isEmpty && nonce != expectedNonce {
                // Allow unsolicited periodic beacon if HMAC verifies, or strict match on probe replies
                if nonce.count != 16 { return nil }
            }
            let canonical = "v2|\(service)|\(version)|\(rawHost)|\(port)|\(tsNum)|\(nonce)"
            let mac = HMAC<SHA256>.authenticationCode(for: Data(canonical.utf8), using: discoveryKey)
            let expectedHex = mac.map { String(format: "%02x", $0) }.joined()
            guard expectedHex == sig.lowercased() else { return nil }
        } else {
            // v1 fallback: require advertised host to match sender IP to prevent LAN spoofing
            guard rawHost == senderIp else { return nil }
        }

        let pcName = ((obj["pcName"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let name = pcName.isEmpty ? "Windows PC (\(resolvedHost))" : pcName
        return DiscoveredPc(
            pcName: name,
            host: resolvedHost,
            port: port,
            version: version,
            url: "http://\(resolvedHost):\(port)"
        )
    }

    private static func randomHexNonce(bytes: Int) -> String {
        var raw = [UInt8](repeating: 0, count: bytes)
        _ = SecRandomCopyBytes(kSecRandomDefault, bytes, &raw)
        return raw.map { String(format: "%02x", $0) }.joined()
    }
}
