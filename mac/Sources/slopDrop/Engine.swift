import Foundation
import SwiftUI
import CoreBluetooth
import AppKit

/// Everything the screens show, and the glue between them and the transfer code.
@MainActor
final class Engine: ObservableObject {
    // ---- shared
    @Published var tab = 0
    @Published var name: String {
        didSet { UserDefaults.standard.set(name, forKey: "deviceName") }
    }
    let rid: String

    // ---- send
    @Published var peers: [Peer] = []
    @Published var files: [PickedFile] = []
    @Published var sendBusy = false
    @Published var sendStatus = ""
    @Published var sendProgress: Double?
    @Published var sendFailed = false
    @Published var bluetoothOff = false

    // ---- receive
    @Published var recvOn = false
    @Published var recvBusy = false
    @Published var recvStatus = ""
    @Published var recvProgress: Double?
    @Published var recvFailed = false
    @Published var incoming: IncomingOffer?
    @Published var hasReceived = false

    private let central = BleCentral()
    private var job: SendJob?
    private var receiver: Receiver?
    private var pruneTimer: Timer?
    private var awake: NSObjectProtocol?

    /// Don't let the Mac sleep in the middle of a transfer.
    private func keepAwake(_ on: Bool) {
        if on, awake == nil {
            awake = ProcessInfo.processInfo.beginActivity(options: [.idleSystemSleepDisabled, .userInitiated],
                                                          reason: "slopDrop transfer")
        } else if !on, let a = awake {
            ProcessInfo.processInfo.endActivity(a); awake = nil
        }
    }

    init() {
        let d = UserDefaults.standard
        if let r = d.string(forKey: "rid") { rid = r } else {
            let r = (0..<4).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
            d.set(r, forKey: "rid"); rid = r
        }
        let base = (Host.current().localizedName ?? "").filter { $0.isASCII && !$0.isNewline }.trimmingCharacters(in: .whitespaces)
        name = d.string(forKey: "deviceName") ?? (base.isEmpty ? "Mac" : String(base.prefix(24)))
        LocationPermission.shared.ask()      // macOS only lets an app look for Wi-Fi networks with Location permission

        central.onPeer = { [weak self] p in Task { @MainActor in self?.merge(p) } }
        central.onState = { [weak self] s in
            Task { @MainActor in self?.bluetoothOff = (s == .poweredOff || s == .unauthorized) }
        }
        pruneTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.prune() }
        }
    }

    // MARK: tabs + scanning
    func tabChanged() {
        if tab == 0 {
            // visible to others while the Receive screen is up; a transfer in progress is never cut off
            if recvOn && !recvBusy && incoming == nil { stopReceiving() }
            startScanning()
        } else {
            central.stopScan()
            if !sendBusy { startReceiving() }        // does nothing if it is already on
        }
    }

    func startScanning() {
        guard !sendBusy else { return }
        central.startScan()
    }

    private func merge(_ p: Peer) {
        if let i = peers.firstIndex(where: { $0.id == p.id }) {
            var q = p; q.lastSeen = Date()
            if peers[i] != q || p.peripheral !== peers[i].peripheral { peers[i] = q }
            else if q.lastSeen.timeIntervalSince(peers[i].lastSeen) > 1 { peers[i].lastSeen = q.lastSeen }  // not on every advert: each change redraws
        } else {
            peers.append(p)
            peers.sort { $0.name.localizedCompare($1.name) == .orderedAscending }
        }
    }

    private func prune() {
        let cutoff = Date().addingTimeInterval(-12)
        if peers.contains(where: { $0.lastSeen < cutoff }) { peers.removeAll { $0.lastSeen < cutoff } }
    }

    // MARK: files
    func add(urls: [URL]) {
        for u in urls {
            _ = u.startAccessingSecurityScopedResource()      // true for the file picker; plain URLs (drag & drop) just work
            let size = Engine.expand(u).reduce(Int64(0)) { $0 + $1.size }
            if !files.contains(where: { $0.url == u }) { files.append(PickedFile(url: u, name: u.lastPathComponent, size: size)) }
            else { u.stopAccessingSecurityScopedResource() }
        }
    }

    /// A file is itself; a folder becomes its files, named "folder/sub/file".
    static func expand(_ u: URL) -> [PickedFile] {
        func size(_ f: URL) -> Int64 { Int64((try? f.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0) }
        var isDir: ObjCBool = false
        FileManager.default.fileExists(atPath: u.path, isDirectory: &isDir)
        if !isDir.boolValue { return [PickedFile(url: u, name: u.lastPathComponent, size: size(u))] }
        let base = u.standardizedFileURL.pathComponents.count
        let all = FileManager.default.enumerator(at: u, includingPropertiesForKeys: [.isRegularFileKey], options: [.skipsHiddenFiles])
        var out: [PickedFile] = []
        while let f = all?.nextObject() as? URL {
            guard (try? f.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true else { continue }
            let rel = f.standardizedFileURL.pathComponents.dropFirst(base).joined(separator: "/")
            out.append(PickedFile(url: f, name: u.lastPathComponent + "/" + rel, size: size(f)))
        }
        return out
    }

    func remove(_ f: PickedFile) {
        f.url.stopAccessingSecurityScopedResource()
        files.removeAll { $0.url == f.url }
    }

    func clearFiles() {
        files.forEach { $0.url.stopAccessingSecurityScopedResource() }
        files.removeAll()
    }

    // MARK: sending
    func send(to peer: Peer) {
        guard !sendBusy, !files.isEmpty else { return }
        if recvBusy {
            sendStatus = "Files are still arriving. Wait for them, or cancel on the Receive screen."
            return
        }
        if recvOn { stopReceiving() }                // an offer accepted now would switch Wi-Fi under the send
        let all = files.flatMap { Engine.expand($0.url) }
        guard !all.isEmpty else { sendStatus = "Those folders have no files to send."; return }
        sendBusy = true; sendFailed = false; sendProgress = nil
        sendStatus = "Contacting \(peer.name)…"
        keepAwake(true)
        central.stopScan()
        let j = SendJob(peer: peer, files: all, name: name, central: central) { [weak self] text, frac in
            Task { @MainActor in self?.sendStatus = text; self?.sendProgress = frac }
        }
        job = j
        Task.detached { [weak self] in
            let r = await j.run()
            await MainActor.run { self?.finishSend(r) }
        }
    }

    func cancelSend() {
        guard sendBusy else { return }
        sendStatus = "Cancelling…"
        job?.cancel()
    }

    private func finishSend(_ r: SendResult) {
        sendBusy = false; sendProgress = nil; job = nil
        keepAwake(recvBusy)
        switch r {
        case .done(let s): sendStatus = "Done. \(s)"; clearFiles()
        case .cancelled: sendStatus = "Cancelled."
        case .peerCancelled(let n): sendStatus = "Cancelled by \(n)."
        case .declined(let n): sendStatus = "\(n) declined."
        case .failed(let m): sendStatus = "Failed: \(m)"; sendFailed = true
        }
        if tab == 0 { startScanning() }
    }

    // MARK: receiving
    func toggleReceiving() { recvOn ? stopReceiving() : startReceiving() }

    func startReceiving() {
        guard !recvOn else { return }
        let r = Receiver(name: name, rid: rid)
        r.onOffer = { [weak self] o in Task { @MainActor in self?.incoming = IncomingOffer(offer: o) } }
        r.onOfferWithdrawn = { [weak self] in Task { @MainActor in self?.incoming = nil } }
        r.onStatus = { [weak self] text, busy, frac, failed in
            Task { @MainActor in
                guard let self else { return }
                self.recvStatus = text; self.recvBusy = busy; self.recvProgress = frac; self.recvFailed = failed
                if text.hasPrefix("Received") { self.hasReceived = true }
                self.keepAwake(busy || self.sendBusy)
            }
        }
        receiver = r
        recvOn = true
        recvStatus = "Starting…"
        recvFailed = false
        r.start()
    }

    func stopReceiving() {
        receiver?.stop(); receiver = nil
        recvOn = false; recvBusy = false; recvProgress = nil; recvFailed = false
        recvStatus = ""
        incoming = nil
        keepAwake(sendBusy)
    }

    func answer(_ item: IncomingOffer, accept: Bool) {
        incoming = nil
        receiver?.respond(to: item.offer, accept: accept)
    }

    func cancelReceiving() {
        guard recvBusy else { return }
        receiver?.cancelSession()
    }

    func openFolder() {
        if let dir = try? Receiver.folder() { NSWorkspace.shared.open(dir) }
    }
}
