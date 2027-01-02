import Foundation

/// Strict RFC-1918 + loopback private LAN URL policy matching Android LanUrlPolicy.java.
enum LanUrlPolicy {
    static func isPrivateOrLoopbackIPv4(_ host: String) -> Bool {
        let trimmed = host.trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = trimmed.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 4 else { return false }
        var octets: [Int] = []
        octets.reserveCapacity(4)
        for p in parts {
            guard !p.isEmpty, p.allSatisfy({ $0.isASCII && $0.isNumber }), let val = Int(p), (0...255).contains(val) else {
                return false
            }
            if p.count > 1 && p.first == "0" { return false }
            octets.append(val)
        }
        let a = octets[0], b = octets[1]
        if a == 10 { return true }
        if a == 127 { return true }
        if a == 192 && b == 168 { return true }
        if a == 172 && (16...31).contains(b) { return true }
        return false
    }

    static func isAllowedLanHttpUrl(_ urlString: String) -> Bool {
        let trimmed = urlString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed),
              let scheme = url.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = url.host,
              !host.isEmpty else {
            return false
        }
        if let port = url.port, !(1...65535).contains(port) {
            return false
        }
        if host.lowercased() == "localhost" {
            return true
        }
        return isPrivateOrLoopbackIPv4(host)
    }
}
