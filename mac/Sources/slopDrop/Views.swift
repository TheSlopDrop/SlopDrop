import SwiftUI
import UniformTypeIdentifiers

private let accent = Color(red: 0.04, green: 0.52, blue: 1.0)
private let fill = Color.secondary.opacity(0.13)

@MainActor
struct ContentView: View {
    @StateObject private var engine = Engine()

    var body: some View {
        VStack(spacing: 0) {
            Header(engine: engine)
            Group {
                if engine.tab == 0 { SendView(engine: engine) } else { ReceiveView(engine: engine) }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .onChange(of: engine.tab) { _ in engine.tabChanged() }
        .onAppear { engine.startScanning() }
        .alert(item: $engine.incoming) { item in
            Alert(title: Text("\(item.offer.name) wants to send you files"),
                  message: Text("They are saved in Downloads/slopDrop."),
                  primaryButton: .default(Text("Accept")) { engine.answer(item, accept: true) },
                  secondaryButton: .cancel(Text("Decline")) { engine.answer(item, accept: false) })
        }
    }
}

@MainActor
private struct Header: View {
    @ObservedObject var engine: Engine
    @State private var editing = false
    @State private var draft = ""

    var body: some View {
        VStack(spacing: 10) {
            HStack {
                Text("slopDrop").font(.title2.bold())
                Text("v" + (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "")).font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button { draft = engine.name; editing = true } label: {
                    Label(engine.name, systemImage: "pencil").font(.footnote.weight(.semibold))
                        .padding(.horizontal, 12).padding(.vertical, 7)
                        .background(fill, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            HStack(spacing: 0) {
                tab("Send", "arrow.up.circle.fill", 0)
                tab("Receive", "arrow.down.circle.fill", 1)
            }
            .padding(4).background(fill, in: Capsule())
        }
        .padding(.horizontal, 20).padding(.top, 14).padding(.bottom, 10)
        .sheet(isPresented: $editing) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Device name").font(.headline)
                Text("This is the name other devices see.").font(.footnote).foregroundStyle(.secondary)
                TextField("Name", text: $draft).textFieldStyle(.roundedBorder)
                    .onSubmit { save() }
                HStack {
                    Spacer()
                    Button("Cancel") { editing = false }.keyboardShortcut(.cancelAction)
                    Button("Save") { save() }.keyboardShortcut(.defaultAction)
                }
            }
            .padding(20).frame(width: 320)
        }
    }

    private func save() {
        let n = draft.trimmingCharacters(in: .whitespaces)
        if !n.isEmpty { engine.name = String(n.prefix(24)) }
        editing = false
        if engine.recvOn && !engine.recvBusy { engine.stopReceiving(); engine.startReceiving() }   // the name is broadcast
    }

    private func tab(_ title: String, _ icon: String, _ i: Int) -> some View {
        Button { engine.tab = i } label: {
            Label(title, systemImage: icon).font(.subheadline.weight(.semibold))
                .frame(maxWidth: .infinity).padding(.vertical, 8)
                .background(engine.tab == i ? accent : Color.clear, in: Capsule())
                .foregroundStyle(engine.tab == i ? Color.white : Color.primary)
        }
        .buttonStyle(.plain)
    }
}

@MainActor
private struct SendView: View {
    @ObservedObject var engine: Engine
    @State private var picking = false
    @State private var sendTo: Peer?          // a device clicked before any file was chosen
    @State private var dropping = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                if engine.bluetoothOff {
                    Text("Bluetooth is off or not allowed. Turn it on (and allow slopDrop in System Settings > Privacy & Security > Bluetooth) so nearby devices can be found.")
                        .font(.footnote).padding(12).frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.orange.opacity(0.18), in: RoundedRectangle(cornerRadius: 12))
                }

                VStack(alignment: .leading, spacing: 8) {
                    Text("Files or folders (or drop them here)").font(.headline)
                    Button { sendTo = nil; picking = true } label: {
                        Label(engine.files.isEmpty ? "Choose files or folders" : "Add more", systemImage: "plus.circle.fill")
                            .frame(maxWidth: .infinity).padding(.vertical, 14)
                            .background(dropping ? accent.opacity(0.25) : fill, in: RoundedRectangle(cornerRadius: 14))
                            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(dropping ? accent : Color.clear, lineWidth: 2))
                    }
                    .buttonStyle(.plain).disabled(engine.sendBusy)
                    if !engine.files.isEmpty && !engine.sendBusy {
                        HStack {
                            Text("\(engine.files.count) selected, \(humanSize(engine.files.reduce(Int64(0)) { $0 + $1.size }))").font(.caption)
                            Spacer()
                            Button("Clear all") { engine.clearFiles() }
                        }
                    }
                    ForEach(engine.files, id: \.url) { f in
                        HStack {
                            Image(systemName: f.url.hasDirectoryPath ? "folder.fill" : "doc.fill").foregroundStyle(accent)
                            VStack(alignment: .leading) {
                                Text(f.name).lineLimit(1).font(.subheadline)
                                Text(humanSize(f.size)).font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            if !engine.sendBusy {
                                Button { engine.remove(f) } label: { Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary) }
                                    .buttonStyle(.plain)
                            }
                        }
                    }
                }

                VStack(alignment: .leading, spacing: 8) {
                    Text("Click a nearby device to send").font(.headline)
                    if engine.peers.isEmpty {
                        HStack(spacing: 10) {
                            ProgressView().controlSize(.small)
                            Text("Searching… the other device must be on Receive.").font(.subheadline).foregroundStyle(.secondary)
                        }.padding(.vertical, 10)
                    }
                    ForEach(engine.peers) { p in
                        Button {
                            if engine.files.isEmpty { sendTo = p; picking = true } else { engine.send(to: p) }
                        } label: {
                            HStack(spacing: 12) {
                                Text(String(p.name.first(where: { $0.isLetter || $0.isNumber })?.uppercased() ?? "?"))
                                    .font(.headline).foregroundStyle(.white)
                                    .frame(width: 40, height: 40).background(accent, in: Circle())
                                VStack(alignment: .leading) {
                                    Text(p.name).font(.body.weight(.semibold)).lineLimit(1)
                                    Text(p.plat == WS.platPC ? "Computer" : "Phone").font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Image(systemName: "paperplane.fill").foregroundStyle(accent)
                            }
                            .padding(12).background(fill, in: RoundedRectangle(cornerRadius: 14))
                        }
                        .buttonStyle(.plain).disabled(engine.sendBusy)
                    }
                }

                if engine.sendBusy || !engine.sendStatus.isEmpty {
                    VStack(spacing: 10) {
                        if let f = engine.sendProgress { ProgressView(value: f).tint(accent) }
                        else if engine.sendBusy { ProgressView().controlSize(.small) }
                        Text(engine.sendStatus).font(.subheadline).multilineTextAlignment(.center)
                            .foregroundStyle(engine.sendFailed ? Color.red : Color.secondary)
                        if engine.sendBusy {
                            Button("Cancel") { engine.cancelSend() }.controlSize(.large)
                        }
                    }
                    .frame(maxWidth: .infinity).padding(14).background(fill, in: RoundedRectangle(cornerRadius: 14))
                }

                Text("Your Mac's Wi-Fi disconnects while the files move (it has one radio) and reconnects afterwards.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            .padding(20)
        }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.item, .folder], allowsMultipleSelection: true) { result in
            let target = sendTo
            sendTo = nil
            if case .success(let urls) = result {
                engine.add(urls: urls)
                if let t = target { engine.send(to: engine.peers.first { $0.id == t.id } ?? t) }
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $dropping) { providers in
            for p in providers {
                _ = p.loadObject(ofClass: URL.self) { url, _ in
                    if let url { DispatchQueue.main.async { engine.add(urls: [url]) } }
                }
            }
            return true
        }
    }
}

@MainActor
private struct ReceiveView: View {
    @ObservedObject var engine: Engine

    var body: some View {
        ScrollView {
            VStack(spacing: 22) {
                Button { engine.toggleReceiving() } label: {
                    Image(systemName: engine.recvOn ? "stop.fill" : "dot.radiowaves.left.and.right")
                        .font(.system(size: 44, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 120, height: 120)
                        .background(engine.recvOn ? Color.red.opacity(0.85) : accent, in: Circle())
                }
                .buttonStyle(.plain).disabled(engine.recvBusy)
                .padding(.top, 30)

                Text(engine.recvOn ? "Receiving is on" : "Click to start receiving").font(.title3.weight(.semibold))

                if !engine.recvStatus.isEmpty {
                    VStack(spacing: 10) {
                        if let f = engine.recvProgress { ProgressView(value: f).tint(accent) }
                        Text(engine.recvStatus).font(.subheadline).multilineTextAlignment(.center)
                            .foregroundStyle(engine.recvFailed ? Color.red : Color.secondary)
                        if engine.recvBusy { Button("Cancel") { engine.cancelReceiving() }.controlSize(.large) }
                    }
                    .frame(maxWidth: .infinity).padding(14).background(fill, in: RoundedRectangle(cornerRadius: 14))
                }

                if engine.hasReceived && !engine.recvBusy {
                    Button { engine.openFolder() } label: { Label("Show in Finder", systemImage: "folder.fill") }
                        .controlSize(.large)
                }
                Text("Files are saved in Downloads/slopDrop. Your Mac's Wi-Fi disconnects while files arrive and reconnects afterwards.")
                    .font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center)
            }
            .padding(20)
        }
    }
}
