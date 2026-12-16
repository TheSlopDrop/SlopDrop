import Foundation
import Network
import CoreWLAN
import CoreLocation

// =====================================================================================
// Wi-Fi: join the temporary network the OTHER device created (CoreWLAN), then one TCP connection.
// =====================================================================================

/// macOS asks for Location permission before an app may look for Wi-Fi networks (an Apple rule, we don't use the location).
final class LocationPermission: NSObject, CLLocationManagerDelegate {
    static let shared = LocationPermission()
    private let manager = CLLocationManager()
    func ask() {
        manager.delegate = self
        if manager.authorizationStatus == .notDetermined { manager.requestWhenInUseAuthorization() }
    }
}

enum Wifi {
    private static let joined = Locked(Set<String>())
    private static let found = Locked([String: CWNetwork]())     // networks already seen by watch()

    /// Look for the other device's network in the background while the person is still answering, so that joining
    /// after "Accept" doesn't have to scan first. A scan doesn't disturb the current connection.
    static func watch(ssid: String, until stop: @escaping () -> Bool) async {
        while !stop() {
            if found.value[ssid] != nil { return }
            let hit: CWNetwork? = await Task.detached {
                guard let iface = CWWiFiClient.shared().interface() else { return nil }
                return (try? iface.scanForNetworks(withSSID: Data(ssid.utf8)))?.first
            }.value
            if let hit { found.value[ssid] = hit; return }
            try? await Task.sleep(nanoseconds: 400_000_000)
        }
    }

    /// Join `ssid`. Uses CoreWLAN; if that can't find or join it, falls back to `networksetup`.
    static func join(ssid: String, psk: String) async throws {
        try await Task.detached { try joinBlocking(ssid: ssid, psk: psk) }.value
    }

    private static func joinBlocking(ssid: String, psk: String) throws {
        guard let iface = CWWiFiClient.shared().interface() else { throw ShareError("This Mac has no Wi-Fi adapter.") }
        if !iface.powerOn() { try? iface.setPower(true) }
        // the network found earlier by watch(), else scan now; if the early result has gone stale, scan again
        if let cached = found.value[ssid] {
            if (try? iface.associate(to: cached, password: psk)) != nil { joined.value.insert(ssid); return }
            found.value[ssid] = nil
        }
        do {
            let scan = try iface.scanForNetworks(withSSID: Data(ssid.utf8))
            if let net = scan.first {
                try iface.associate(to: net, password: psk)
                joined.value.insert(ssid)
                return
            }
        } catch { /* fall through to networksetup */ }
        let r = run("/usr/sbin/networksetup", ["-setairportnetwork", iface.interfaceName ?? "en0", ssid, psk])
        let out = r.output.lowercased()
        if r.status == 0 && !out.contains("failed") && !out.contains("error") {
            joined.value.insert(ssid)
            return
        }
        throw NSError(domain: "slopDrop", code: 1, userInfo: [NSLocalizedDescriptionKey:
            "Couldn't join the temporary Wi-Fi network. If macOS asked for Location access or a password, allow it."])
    }

    /// Leave the temporary network and let macOS reconnect to your usual Wi-Fi.
    static func leave(ssid: String) {
        found.value[ssid] = nil
        guard joined.value.contains(ssid) else { return }          // never touch the Wi-Fi if we never joined
        joined.value.remove(ssid)
        guard let iface = CWWiFiClient.shared().interface() else { return }
        let name = iface.interfaceName ?? "en0"
        iface.disassociate()
        DispatchQueue.global().async {
            // switching the adapter off and on makes macOS rejoin the network you normally use
            _ = run("/usr/sbin/networksetup", ["-setairportpower", name, "off"])
            Thread.sleep(forTimeInterval: 1)
            _ = run("/usr/sbin/networksetup", ["-setairportpower", name, "on"])
        }
    }

    private static func run(_ path: String, _ args: [String]) -> (status: Int32, output: String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        let pipe = Pipe()
        p.standardOutput = pipe; p.standardError = pipe
        do { try p.run() } catch { return (-1, "\(error)") }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (p.terminationStatus, String(decoding: data, as: UTF8.self))
    }
}

/// Resumes a continuation at most once.
private final class Once {
    private let lock = NSLock()
    private var done = false
    func run(_ f: () -> Void) {
        lock.lock(); let first = !done; done = true; lock.unlock()
        if first { f() }
    }
}

final class TCP {
    private let conn: NWConnection
    private let q = DispatchQueue(label: "slopdrop.tcp")

    private init(host: String, port: UInt16) {
        let params = NWParameters.tcp
        params.requiredInterfaceType = .wifi          // the temporary network has no internet; don't fall back to cellular
        if let o = params.defaultProtocolStack.transportProtocol as? NWProtocolTCP.Options { o.noDelay = true }
        conn = NWConnection(host: NWEndpoint.Host(host), port: NWEndpoint.Port(rawValue: port)!, using: params)
    }

    /// One connection attempt (a failed NWConnection can't be reused, so the caller retries with a new one).
    static func open(host: String, port: UInt16, timeout: TimeInterval) async throws -> TCP {
        let t = TCP(host: host, port: port)
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
            let once = Once()
            t.conn.stateUpdateHandler = { state in
                switch state {
                case .ready: once.run { c.resume() }
                case .failed(let e): once.run { c.resume(throwing: e) }
                case .cancelled: once.run { c.resume(throwing: ShareError("Connection cancelled.")) }
                default: break          // .waiting: no route yet, keep trying until the timeout
                }
            }
            t.conn.start(queue: t.q)
            t.q.asyncAfter(deadline: .now() + timeout) {
                var timedOut = false
                once.run { timedOut = true; c.resume(throwing: ShareError("Couldn't reach the other device.")) }
                if timedOut { t.conn.cancel() }       // only if it never connected
            }
        }
        t.conn.stateUpdateHandler = nil
        return t
    }

    func send(_ data: Data) async throws {
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
            conn.send(content: data, completion: .contentProcessed { err in
                if let err { c.resume(throwing: err) } else { c.resume() }
            })
        }
    }

    /// Up to `max` bytes (at least 1). nil = the other side closed the connection cleanly.
    func receive(max: Int) async throws -> Data? {
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Data?, Error>) in
            conn.receive(minimumIncompleteLength: 1, maximumLength: max) { data, _, isComplete, error in
                if let error { c.resume(throwing: error) }
                else if let data, !data.isEmpty { c.resume(returning: data) }
                else if isComplete { c.resume(returning: nil) }
                else { c.resume(returning: Data()) }
            }
        }
    }

    /// Exactly `n` bytes; a clean close before that is `Stop.peerClosed` (that is what the other side's Cancel looks like).
    func receive(exactly n: Int) async throws -> Data {
        var buf = Data()
        while buf.count < n {
            guard let part = try await receive(max: n - buf.count) else { throw Stop.peerClosed }
            buf.append(part)
        }
        return buf
    }

    /// Tell the other side we are done sending (a clean close, not a reset).
    func finish() {
        conn.send(content: nil, contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { _ in })
    }

    func close() { conn.cancel() }

    /// Retry for a while: the other device's network can take several seconds to appear and hand out an address.
    static func connect(host: String, port: UInt16, within seconds: TimeInterval,
                        stop: () -> Bool) async throws -> TCP {
        let end = Date().addingTimeInterval(seconds)
        var last: Error = ShareError("Couldn't reach the other device.")
        while Date() < end {
            if stop() { throw Stop.cancelled }
            do { return try await open(host: host, port: port, timeout: 3) }
            catch { last = error; try? await Task.sleep(nanoseconds: 250_000_000) }
        }
        throw last
    }
}
