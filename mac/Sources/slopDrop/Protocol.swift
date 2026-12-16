import Foundation
import CryptoKit
import CoreBluetooth

// =====================================================================================
// Same protocol as the Android app and the Linux app (see their sources):
//  * Bluetooth LE finds the other device and carries a tiny offer / answer (GATT characteristic).
//  * A Mac can't create a Wi-Fi network from an app, only join one, so the Android phone or the PC
//    always creates it. SSID, password, token and port are derived from the 6-byte seed (HMAC),
//    nothing is typed.
//  * Files then go over one TCP connection:
//      client -> host : token string          host -> client : 1 byte (1 = OK)
//      sender -> receiver : int32 count, then per file: string name, int64 size, then all the bytes
//      receiver -> sender : 1 byte (1) when everything arrived
//    Cancel: the receiver writes one byte (2) to the sender and hangs up; the sender just hangs up.
// =====================================================================================

enum WS {
    static let service = CBUUID(string: "5A1D0001-7A31-4C1E-9D3E-6A6C6F6E7731")
    static let characteristic = CBUUID(string: "5A1D0002-7A31-4C1E-9D3E-6A6C6F6E7731")
    static let accept: UInt8 = 0x10
    static let decline: UInt8 = 0x11
    static let cancel: UInt8 = 0x12
    static let tcpCancel: UInt8 = 2
    static let platAndroid = 1, platPC = 2, platMac = 4
    /// What WE are, and the prefix of our Bluetooth local name ("wm1<rid>name" receiving, "wm2<rid>" offering).
    static let platSelf = platMac
    static let namePrefix = "wm"
    /// Devices that can only JOIN a Wi-Fi network: the other device (Android phone / Linux PC) creates it.
    static func isJoiner(_ plat: Int) -> Bool { plat == platMac }
    static let flag5G: UInt8 = 0x10
    static let hostIP = "192.168.49.1"
    static let acceptTimeout: TimeInterval = 150
}

struct ShareError: LocalizedError {
    let text: String
    init(_ text: String) { self.text = text }
    var errorDescription: String? { text }
}

/// Reasons a transfer ends that are not failures.
enum Stop: Error { case cancelled, peerCancelled, declined, peerClosed }

final class Locked<T> {
    private let lock = NSLock()
    private var v: T
    init(_ v: T) { self.v = v }
    var value: T {
        get { lock.lock(); defer { lock.unlock() }; return v }
        set { lock.lock(); v = newValue; lock.unlock() }
    }
}

final class Flag {
    private let l = Locked(false)
    var isSet: Bool { l.value }
    func set() { l.value = true }
    func reset() { l.value = false }
}

extension Data {
    init?(hex: String) {
        guard hex.count % 2 == 0 else { return nil }
        var d = Data(); var i = hex.startIndex
        while i < hex.endIndex {
            let j = hex.index(i, offsetBy: 2)
            guard let b = UInt8(hex[i..<j], radix: 16) else { return nil }
            d.append(b); i = j
        }
        self = d
    }
    var hex: String { map { String(format: "%02x", $0) }.joined() }
    mutating func appendInt32(_ v: Int32) { var b = v.bigEndian; Swift.withUnsafeBytes(of: &b) { append(contentsOf: $0) } }
    mutating func appendInt64(_ v: Int64) { var b = v.bigEndian; Swift.withUnsafeBytes(of: &b) { append(contentsOf: $0) } }
    mutating func appendString(_ s: String) { let u = Data(s.utf8); appendInt32(Int32(u.count)); append(u) }
    func int32(at i: Int) -> Int32 {
        var v: UInt32 = 0
        for k in 0..<4 { v = (v << 8) | UInt32(self[startIndex + i + k]) }
        return Int32(bitPattern: v)
    }
    func int64(at i: Int) -> Int64 {
        var v: UInt64 = 0
        for k in 0..<8 { v = (v << 8) | UInt64(self[startIndex + i + k]) }
        return Int64(bitPattern: v)
    }
}

/// UTF-8 bytes of `s`, cut on a character boundary to at most `limit` bytes.
func fitUTF8(_ s: String, limit: Int) -> Data {
    var out = Data()
    for ch in s {
        let b = Data(String(ch).utf8)
        if out.count + b.count > limit { break }
        out.append(b)
    }
    return out
}

// ---- link parameters (identical to derive_x in the Linux app / Crypto.derive in the Android app)
struct LinkInfo {
    let ssid: String, psk: String, token: String
    let port: UInt16
}

private func hmacHex(_ label: String, _ seed: String) -> String {
    let key = SymmetricKey(data: Data("wifishare-v4".utf8))
    let mac = HMAC<SHA256>.authenticationCode(for: Data("\(label):\(seed)".utf8), using: key)
    return mac.map { String(format: "%02x", $0) }.joined()
}

func deriveLink(seed: String) -> LinkInfo {
    let p = Int(seed.prefix(4), radix: 16) ?? 0
    return LinkInfo(ssid: "DIRECT-ws-" + String(hmacHex("ssid", seed).prefix(8)),
                    psk: String(hmacHex("psk", seed).prefix(20)),
                    token: String(hmacHex("token", seed).prefix(20)),
                    port: UInt16(47000 + p % 1000))
}

// ---- Bluetooth messages
/// [1][platform | 0x10 if 5 GHz][seed 6 bytes][sender name <= 10 bytes]
struct Offer {
    let plat: Int
    let five: Bool
    let seed: String
    let name: String

    func bytes() -> Data {
        var d = Data([1, UInt8(plat) | (five ? WS.flag5G : 0)])
        d.append(Data(hex: seed) ?? Data(count: 6))
        d.append(fitUTF8(name, limit: 10))
        return d
    }

    static func parse(_ d: Data) -> Offer? {
        guard d.count >= 8, d[d.startIndex] == 1 else { return nil }
        let flags = d[d.startIndex + 1]
        let seed = d.subdata(in: (d.startIndex + 2)..<(d.startIndex + 8)).hex
        let name = String(decoding: d.dropFirst(8), as: UTF8.self)
            .filter { !$0.isNewline && $0.asciiValue.map { $0 >= 32 } ?? true }
            .trimmingCharacters(in: .whitespaces)
        return Offer(plat: Int(flags & 0x0F), five: flags & WS.flag5G != 0, seed: seed, name: name.isEmpty ? "Device" : name)
    }
}

/// A receiver seen over Bluetooth. Android and Linux put [0x57][1][rid 4][platform][name] in manufacturer data.
struct Peer: Identifiable, Equatable {
    let id: String               // rid: 8 hex characters
    var name: String
    var plat: Int
    var lastSeen: Date
    var peripheral: CBPeripheral?
    static func == (a: Peer, b: Peer) -> Bool { a.id == b.id && a.name == b.name && a.plat == b.plat }

    static func decode(manufacturerData d: Data) -> (rid: String, plat: Int, name: String)? {
        let b = [UInt8](d)
        guard b.count >= 9, b[0] == 0x53, b[1] == 0x57,          // company id 0x5753, little endian
              b[2] == 0x57, b[3] == 1 else { return nil }
        let rid = b[4..<8].map { String(format: "%02x", $0) }.joined()
        let name = String(decoding: b[9...], as: UTF8.self).trimmingCharacters(in: .controlCharacters)
        return (rid, Int(b[8] & 0x0F), name.isEmpty ? "Device" : name)
    }
}

// ---- display helpers
func humanSize(_ n: Int64) -> String {
    ByteCountFormatter.string(fromByteCount: n, countStyle: .file)
}

/// Progress + speed.
final class Meter {
    private let total: Int64
    private let start = Date()
    private var last = Date.distantPast
    init(total: Int64) { self.total = max(total, 1) }

    /// Returns (fraction, text) at most ~4 times a second, nil in between.
    func update(_ done: Int64, verb: String) -> (Double, String)? {
        let now = Date()
        guard now.timeIntervalSince(last) > 0.25 || done >= total else { return nil }
        last = now
        let secs = max(now.timeIntervalSince(start), 0.001)
        let rate = Double(done) / secs
        return (min(Double(done) / Double(total), 1),
                "\(verb) \(Int(Double(done) / Double(total) * 100))%  ·  \(humanSize(Int64(rate)))/s")
    }

    func summary(count: Int) -> String {
        let secs = max(Date().timeIntervalSince(start), 0.001)
        return "\(count) file\(count == 1 ? "" : "s") (\(humanSize(total))) in \(String(format: "%.1f", secs)) s – \(humanSize(Int64(Double(total) / secs)))/s"
    }
}
