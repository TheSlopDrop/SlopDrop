import Foundation
import Network
import CoreBluetooth

// =====================================================================================
// The two sides of a transfer. Both run on background tasks and report through closures.
// =====================================================================================

struct PickedFile {
    let url: URL
    let name: String
    let size: Int64
}

enum SendResult {
    case done(String), cancelled, peerCancelled(String), declined(String), failed(String)
}

private enum Answer { case none, accepted, declined, cancelled }

// -------------------------------------------------------------------------------------
// SENDING (we are the one that has files; the other device creates the Wi-Fi network)
// -------------------------------------------------------------------------------------
final class SendJob {
    private let peer: Peer
    private let files: [PickedFile]
    private let name: String
    private let central: BleCentral
    private let ui: (String, Double?) -> Void

    private let cancelFlag = Flag()
    private let connectedFlag = Flag()
    private let accepted = Flag()
    private var acceptedAt: Date?
    private let startedAt = Date()
    private let answer = Locked<Answer>(.none)
    private var gatt: GattClient?
    private var host: GattHost?
    private let tcpBox = Locked<TCP?>(nil)

    init(peer: Peer, files: [PickedFile], name: String, central: BleCentral, ui: @escaping (String, Double?) -> Void) {
        self.peer = peer; self.files = files; self.name = name; self.central = central; self.ui = ui
    }

    /// The person pressed Cancel. Before the Wi-Fi link exists the other device hears it over Bluetooth;
    /// afterwards the sending loop stops and hangs up (that is how the receiver learns).
    func cancel() {
        cancelFlag.set()
        if !connectedFlag.isSet {
            if let h = host { h.value = Data([WS.cancel]) }
            if let g = gatt { DispatchQueue.global().async { _ = g.write(Data([WS.cancel])) } }
        }
    }

    func run() async -> SendResult {
        let seed = (0..<6).map { _ in UInt8.random(in: 0...255) }.reduce(Data()) { $0 + [$1] }.hex
        let link = deriveLink(seed: seed)
        let offer = Offer(plat: WS.platSelf, five: true, seed: seed, name: name).bytes()
        defer {
            Wifi.leave(ssid: link.ssid)
            gatt?.close()
            host?.stop()
        }
        do {
            ui("Contacting \(peer.name)…", nil)
            // while the person answers, already look for the network (its group may still be coming up)
            Task.detached { [self] in await Wifi.watch(ssid: link.ssid, until: { self.stopped() || self.connectedFlag.isSet || self.accepted.isSet }) }
            try await deliverOffer(offer)
            accepted.set()
            acceptedAt = Date()
            ui("\(peer.name) accepted – joining the Wi-Fi network…", nil)
            try await join(link)
            ui("Connecting to \(peer.name)…", nil)
            let tcp = try await TCP.connect(host: WS.hostIP, port: link.port, within: 40, stop: stopped)
            tcpBox.value = tcp
            defer { tcp.close() }
            try await tcp.send({ var d = Data(); d.appendString(link.token); return d }())
            let ok = try await tcp.receive(exactly: 1)
            guard ok[0] == 1 else { throw ShareError("The other device refused the connection.") }
            connectedFlag.set()
            // Bluetooth is not needed any more: hang up so the radio is quiet while the files move
            gatt?.close(); gatt = nil
            host?.stop(); host = nil
            central.stopScan()
            let ready = Date().timeIntervalSince(startedAt)
            let afterAccept = acceptedAt.map { Date().timeIntervalSince($0) }
            let summary = try await stream(over: tcp)
            return .done(summary + "  ·  ready in " + String(format: "%.1f", ready) + " s"
                         + (afterAccept.map { " (" + String(format: "%.1f", $0) + " s after Accept)" } ?? ""))
        } catch Stop.cancelled {
            return .cancelled
        } catch Stop.peerCancelled {
            return .peerCancelled(peer.name)
        } catch Stop.declined {
            return .declined(peer.name)
        } catch Stop.peerClosed {
            return cancelFlag.isSet ? .cancelled : .failed("The other device closed the connection.")
        } catch {
            if cancelFlag.isSet { return .cancelled }
            if answer.value == .cancelled { return .peerCancelled(peer.name) }
            return .failed(error.localizedDescription)
        }
    }

    private func stopped() -> Bool { cancelFlag.isSet || answer.value == .cancelled || answer.value == .declined }

    // ---- Bluetooth: deliver the offer and wait for Accept
    private func deliverOffer(_ offer: Data) async throws {
        if peer.plat == WS.platPC {
            // A PC can't be a GATT server: we advertise, it connects to us, reads the offer and writes its answer.
            let h = GattHost()
            h.value = offer
            h.onWrite = { [weak self] v in
                guard let self, v.count == 1 else { return }
                switch v[0] {
                case WS.accept: self.answer.value = .accepted
                case WS.decline: self.answer.value = .declined
                case WS.cancel: self.answer.value = .cancelled
                default: break
                }
            }
            let problem = Locked<String?>(nil)
            h.onProblem = { problem.value = $0 }
            host = h
            h.start(localName: WS.namePrefix + "2" + peer.id)
            try await waitForAnswer(problem: problem)
        } else {
            guard let p = peer.peripheral else { throw ShareError("\(peer.name) went out of range. Try again.") }
            let g = central.client(for: p)
            gatt = g
            let opened = await Task.detached { g.open(timeout: 12) && g.write(offer) }.value
            guard opened else { throw ShareError("Couldn't reach \(peer.name) over Bluetooth. Keep it on Receive, close by.") }
            // keep polling its answer on a background task until the Wi-Fi connection exists (it can still cancel)
            Task.detached { [weak self] in
                while let self, !self.connectedFlag.isSet, !self.cancelFlag.isSet, self.answer.value != .declined,
                      self.answer.value != .cancelled {
                    if let v = g.read(), let b = v.first {
                        if b == WS.accept, self.answer.value == .none { self.answer.value = .accepted }
                        if b == WS.decline { self.answer.value = .declined }
                        if b == WS.cancel { self.answer.value = .cancelled }
                    }
                    try? await Task.sleep(nanoseconds: 80_000_000)
                }
            }
            try await waitForAnswer(problem: Locked<String?>(nil))
        }
    }

    private func waitForAnswer(problem: Locked<String?>) async throws {
        let end = Date().addingTimeInterval(WS.acceptTimeout)
        ui("Waiting for \(peer.name) to accept…", nil)
        while true {
            if cancelFlag.isSet { throw Stop.cancelled }
            switch answer.value {
            case .accepted: return
            case .declined: throw Stop.declined
            case .cancelled: throw Stop.peerCancelled
            case .none: break
            }
            if let p = problem.value { throw ShareError(p) }
            if Date() > end { throw ShareError("\(peer.name) didn't answer.") }
            try? await Task.sleep(nanoseconds: 60_000_000)
        }
    }

    // ---- Wi-Fi
    /// The other device's network can take a while to come up (a PC creates it only after Accept): keep trying.
    private func join(_ link: LinkInfo) async throws {
        let end = Date().addingTimeInterval(90)
        var last: Error = ShareError("Couldn't join the temporary Wi-Fi network.")
        while Date() < end {
            if stopped() { throw cancelFlag.isSet ? Stop.cancelled : Stop.peerCancelled }
            do { try await Wifi.join(ssid: link.ssid, psk: link.psk); return }
            catch let e as ShareError { throw e }          // e.g. the person tapped "Cancel" on the system prompt
            catch { last = error; try? await Task.sleep(nanoseconds: 500_000_000) }
        }
        throw last
    }

    // ---- the files
    private func stream(over tcp: TCP) async throws -> String {
        let total = files.reduce(Int64(0)) { $0 + $1.size }
        let meter = Meter(total: total)

        // the receiver talks back with exactly one byte: 1 = got it, 2 = I cancelled
        let ctl = Locked<UInt8?>(nil)
        let ctlEOF = Flag()
        Task.detached {
            do {
                if let d = try await tcp.receive(max: 1), let b = d.first { ctl.value = b } else { ctlEOF.set() }
            } catch { ctlEOF.set() }
        }
        func check() throws {
            if cancelFlag.isSet { throw Stop.cancelled }
            if ctl.value == WS.tcpCancel { throw Stop.peerCancelled }
            if ctlEOF.isSet && ctl.value == nil { throw ShareError("The other device closed the connection.") }
        }

        do {
            var head = Data()
            head.appendInt32(Int32(files.count))
            for f in files { head.appendString(f.name); head.appendInt64(f.size) }
            try await tcp.send(head)

            var sent: Int64 = 0
            for f in files {
                guard let h = try? FileHandle(forReadingFrom: f.url) else { throw ShareError("Couldn't open \(f.name).") }
                defer { try? h.close() }
                var left = f.size
                while left > 0 {
                    try check()
                    let want = Int(min(Int64(1 << 19), left))
                    guard let chunk = try h.read(upToCount: want), !chunk.isEmpty else {
                        throw ShareError("\(f.name) changed while sending.")
                    }
                    try await tcp.send(chunk)
                    left -= Int64(chunk.count); sent += Int64(chunk.count)
                    if let (frac, text) = meter.update(sent, verb: "Sending") { ui(text, frac) }
                }
            }
            // wait for the receiver's "got it"
            let end = Date().addingTimeInterval(60)
            while ctl.value == nil && Date() < end {
                try check()
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
            if ctl.value == WS.tcpCancel { throw Stop.peerCancelled }
            guard ctl.value == 1 else {
                throw ShareError("Everything was sent, but the other device didn't confirm it saved the files. Check there before deleting anything.")
            }
            return meter.summary(count: files.count)
        } catch {
            // a clean hang-up in the middle of the files is how the other side learns about a cancel
            tcp.finish()
            try? await Task.sleep(nanoseconds: 300_000_000)
            throw error
        }
    }
}

// -------------------------------------------------------------------------------------
// RECEIVING (we advertise, phones/PCs send us offers; the other device creates the Wi-Fi network)
// -------------------------------------------------------------------------------------
struct IncomingOffer: Identifiable {
    let id = UUID()
    let offer: Offer
}

final class Receiver {
    private let name: String
    private let rid: String
    private let host = GattHost()
    private let busy = Locked(false)
    private let seen = Locked(Set<String>())
    private let cancelFlag = Flag()
    private let senderCancelled = Flag()
    private let accepted = Flag()
    private let joining = Flag()
    private let stoppedFlag = Flag()
    private let keepStatus = Flag()          // "Received…" / "Failed…" is on screen
    private let tcpBox = Locked<TCP?>(nil)

    var onOffer: ((Offer) -> Void)?
    var onOfferWithdrawn: (() -> Void)?     // the sender cancelled while the Accept question was showing
    /// status text, is a transfer running, progress 0...1, is it an error
    var onStatus: ((String, Bool, Double?, Bool) -> Void)?

    init(name: String, rid: String) { self.name = name; self.rid = rid }

    func start() {
        host.onProblem = { [weak self] msg in self?.onStatus?(msg, false, nil, true) }
        host.onAdvertising = { [weak self] in
            guard let self, !self.busy.value else { return }
            if self.keepStatus.isSet { self.keepStatus.reset(); return }    // don't overwrite the last result
            self.onStatus?("Waiting for a sender…\nOn the other device, choose \"\(self.name)\".", false, nil, false)
        }
        host.onWrite = { [weak self] v in self?.handleWrite(v) }
        host.value = Data([0])
        host.start(localName: WS.namePrefix + "1" + rid + String(decoding: fitUTF8(name, limit: 12), as: UTF8.self))
    }

    func stop() {
        stoppedFlag.set()
        cancelFlag.set()
        host.stop()
        tcpBox.value?.close()
    }

    private func handleWrite(_ v: Data) {
        if v.count == 1, v[0] == WS.cancel {                 // the sender gave up before the Wi-Fi link existed
            guard busy.value else { return }
            if accepted.isSet {
                senderCancelled.set()                        // the session notices and ends
            } else {                                         // still on the Accept question
                busy.value = false
                host.value = Data([0])
                onOfferWithdrawn?()
                onStatus?("The sender cancelled. Waiting for a sender…", false, nil, false)
            }
            return
        }
        guard let o = Offer.parse(v), !busy.value else { return }
        var s = seen.value
        let fresh = s.insert(o.seed).inserted
        seen.value = s
        guard fresh else { return }
        busy.value = true
        senderCancelled.reset()
        accepted.reset()
        host.value = Data([0])
        // while the Accept question is showing, already look for the sender's network so joining is instant
        let ssid = deriveLink(seed: o.seed).ssid
        Task.detached { [self] in
            await Wifi.watch(ssid: ssid, until: { !self.busy.value || self.joining.isSet || self.cancelFlag.isSet })
        }
        onOffer?(o)
    }

    func respond(to o: Offer, accept: Bool) {
        guard busy.value else { return }     // the sender withdrew while the question was on screen
        host.value = Data([accept ? WS.accept : WS.decline])
        if !accept {
            busy.value = false
            onStatus?("Declined. Waiting for a sender…", false, nil, false)
            return
        }
        cancelFlag.reset()
        accepted.set()
        onStatus?("Connecting… getting ready for \(o.name)", true, nil, false)
        Task.detached { [self] in await session(o) }
    }

    /// The person pressed Cancel here: tell the sender (Bluetooth before the Wi-Fi link, the link itself after).
    func cancelSession() {
        guard busy.value, !cancelFlag.isSet else { return }
        cancelFlag.set()
        if let t = tcpBox.value {
            Task { try? await t.send(Data([WS.tcpCancel])); t.finish() }
        } else {
            host.value = Data([WS.cancel])
        }
        onStatus?("Cancelling…", true, nil, false)
    }

    private func session(_ o: Offer) async {
        let link = deriveLink(seed: o.seed)
        var message = ""
        var failed = false
        let t0 = Date()
        joining.set()
        do {
            if senderCancelled.isSet { throw Stop.peerCancelled }
            onStatus?("Joining the Wi-Fi network from \(o.name)…", true, nil, false)
            try await joinNetwork(link)
            onStatus?("Connecting to \(o.name)…", true, nil, false)
            let tcp = try await TCP.connect(host: WS.hostIP, port: link.port, within: 45, stop: { [self] in
                cancelFlag.isSet || senderCancelled.isSet })
            tcpBox.value = tcp
            defer { tcp.close(); tcpBox.value = nil }
            var hello = Data(); hello.appendString(link.token)
            try await tcp.send(hello)
            let answer = try await tcp.receive(exactly: 1)[0]
            if answer == WS.tcpCancel { throw Stop.peerCancelled }     // the sender gave up while we were still joining
            guard answer == 1 else { throw ShareError("The sender refused the connection.") }
            host.stop()                                       // Bluetooth is not needed while files move
            let ready = Date().timeIntervalSince(t0)          // Accept -> connected: the automatic part of the wait
            let summary = try await receiveFiles(tcp)
            message = "Received \(summary)  ·  ready \(String(format: "%.1f", ready)) s after Accept\nSaved in Downloads/slopDrop.\nStill waiting for more – turn receiving off when you're done."
        } catch Stop.cancelled {
            message = "Cancelled. Waiting for a sender…"
        } catch Stop.peerCancelled, Stop.peerClosed {
            message = cancelFlag.isSet ? "Cancelled. Waiting for a sender…" : "The sender cancelled."
        } catch {
            if cancelFlag.isSet { message = "Cancelled. Waiting for a sender…" }
            else { message = "Failed: \(Receiver.readable(error))"; failed = true }
        }
        Wifi.leave(ssid: link.ssid)
        // listen again; after our own Cancel give the sender a moment to read it over Bluetooth first
        let delay: UInt64 = cancelFlag.isSet ? 1_500_000_000 : 0
        try? await Task.sleep(nanoseconds: delay)
        busy.value = false
        accepted.reset()
        joining.reset()
        senderCancelled.reset()
        if !stoppedFlag.isSet {
            cancelFlag.reset()
            keepStatus.set()
            restartHost()
        }
        onStatus?(message, false, nil, failed)
    }

    private func joinNetwork(_ link: LinkInfo) async throws {
        let end = Date().addingTimeInterval(60)
        var last: Error = ShareError("Couldn't join the temporary Wi-Fi network.")
        while Date() < end {
            if cancelFlag.isSet { throw Stop.cancelled }
            if senderCancelled.isSet { throw Stop.peerCancelled }
            do { try await Wifi.join(ssid: link.ssid, psk: link.psk); return }
            catch let e as ShareError { throw e }
            catch { last = error; try? await Task.sleep(nanoseconds: 1_500_000_000) }
        }
        throw last
    }

    private func restartHost() {
        host.stop()
        host.value = Data([0])
        host.start(localName: WS.namePrefix + "1" + rid + String(decoding: fitUTF8(name, limit: 12), as: UTF8.self))
    }

    private func receiveFiles(_ tcp: TCP) async throws -> String {
        let count = Int(try await tcp.receive(exactly: 4).int32(at: 0))
        guard count > 0, count <= 10_000 else { throw ShareError("Bad data from the other device.") }
        var items: [(String, Int64)] = []
        // the header is interleaved: name, size, name, size, ...
        for _ in 0..<count {
            let n = Int(try await tcp.receive(exactly: 4).int32(at: 0))
            guard n >= 0, n <= 4096 else { throw ShareError("Bad data from the other device.") }
            let nm = String(decoding: try await tcp.receive(exactly: n), as: UTF8.self)
            let sz = try await tcp.receive(exactly: 8).int64(at: 0)
            guard sz >= 0 else { throw ShareError("Bad data from the other device.") }
            items.append((nm, sz))
        }
        let total = items.reduce(Int64(0)) { $0 + $1.1 }
        let meter = Meter(total: total)
        let dir = try Receiver.folder()
        var got: Int64 = 0
        for (rawName, size) in items {
            let dest = Receiver.uniqueURL(in: dir, for: rawName)
            FileManager.default.createFile(atPath: dest.path, contents: nil)
            let h = try FileHandle(forWritingTo: dest)
            var left = size
            do {
                defer { try? h.close() }
                while left > 0 {
                    if cancelFlag.isSet { throw Stop.cancelled }
                    guard let part = try await tcp.receive(max: Int(min(Int64(1 << 20), left))) else { throw Stop.peerClosed }
                    try h.write(contentsOf: part)
                    left -= Int64(part.count); got += Int64(part.count)
                    if let (frac, text) = meter.update(got, verb: "Receiving") { onStatus?(text, true, frac, false) }
                }
            } catch {
                try? FileManager.default.removeItem(at: dest)      // never keep half a file
                if cancelFlag.isSet { await drain(tcp) }           // let the sender read our cancel before we hang up
                throw error
            }
        }
        let summary = meter.summary(count: items.count)
        try await tcp.send(Data([1]))                              // "got it"
        // Don't hang up (or leave the Wi-Fi) until the sender has read it: dropping the network right after the write
        // can lose the byte, and the sender then waits for it (stuck at 99%).
        tcp.finish()
        let watchdog = Task { try? await Task.sleep(nanoseconds: 2_000_000_000); tcp.close() }
        await drain(tcp)
        watchdog.cancel()
        return summary
    }

    private func drain(_ tcp: TCP) async {
        let end = Date().addingTimeInterval(1.5)
        while Date() < end {
            if let d = try? await tcp.receive(max: 1 << 16), d.isEmpty == false { continue }
            return
        }
    }

    /// The OS text for a dead connection is "Software caused connection abort"; say what happened instead.
    static func readable(_ error: Error) -> String {
        if let e = error as? NWError, case .posix(let code) = e,
           code == .ECONNABORTED || code == .ECONNRESET || code == .EPIPE || code == .ENOTCONN {
            return "the Wi-Fi connection to the sender was lost."
        }
        return error.localizedDescription
    }

    // ---- where files go: ~/Downloads/slopDrop
    static func folder() throws -> URL {
        let downloads = try FileManager.default.url(for: .downloadsDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
        let dir = downloads.appendingPathComponent("slopDrop", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    static func uniqueURL(in dir: URL, for raw: String) -> URL {
        var parts = raw.replacingOccurrences(of: "\\", with: "/").split(separator: "/").map(String.init)
            .filter { $0 != "." && $0 != ".." }
        var base = (parts.popLast() ?? "file").trimmingCharacters(in: .whitespaces)
        if base.isEmpty { base = "file" }
        let dir = parts.reduce(dir) { $0.appendingPathComponent($1, isDirectory: true) }
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let ext = (base as NSString).pathExtension
        let stem = (base as NSString).deletingPathExtension
        var url = dir.appendingPathComponent(base)
        var n = 1
        while FileManager.default.fileExists(atPath: url.path) {
            n += 1
            url = dir.appendingPathComponent(ext.isEmpty ? "\(stem) (\(n))" : "\(stem) (\(n)).\(ext)")
        }
        return url
    }
}
