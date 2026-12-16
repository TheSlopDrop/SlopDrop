import Foundation
import CoreBluetooth

// =====================================================================================
// Bluetooth LE: finding receivers, and the tiny offer / answer messages.
//  * BleCentral   scans for Android phones and Linux PCs that are on "Receive".
//  * GattClient   connects to an Android phone's GATT server (write the offer, poll its answer).
//  * GattHost     is OUR GATT server: used when we are the receiver (phones write offers to us) and
//                 when we send to a Linux PC (a PC can't run a GATT server, so it connects to us and
//                 reads the offer from the characteristic).
// The Android / Linux side is described in their Gatt.kt / android.py.
// =====================================================================================

final class BleCentral: NSObject, CBCentralManagerDelegate {
    let queue = DispatchQueue(label: "slopdrop.ble.central")
    private(set) var manager: CBCentralManager!
    var onPeer: ((Peer) -> Void)?
    var onState: ((CBManagerState) -> Void)?
    private var wantScan = false
    private var clients: [UUID: GattClient] = [:]

    override init() {
        super.init()
        manager = CBCentralManager(delegate: self, queue: queue)
    }

    func startScan() {
        wantScan = true
        if manager.state == .poweredOn {
            // nil services is allowed while the app is in the foreground; duplicates let us notice devices that went away
            manager.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
        }
    }

    func stopScan() {
        wantScan = false
        if manager.state == .poweredOn { manager.stopScan() }
    }

    func client(for p: CBPeripheral) -> GattClient {
        let c = GattClient(central: self, peripheral: p)
        clients[p.identifier] = c
        return c
    }

    func forget(_ p: CBPeripheral) { clients[p.identifier] = nil }

    // MARK: CBCentralManagerDelegate
    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        onState?(central.state)
        if central.state == .poweredOn && wantScan { startScan() }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        guard let mfr = advertisementData[CBAdvertisementDataManufacturerDataKey] as? Data,
              let m = Peer.decode(manufacturerData: mfr), !WS.isJoiner(m.plat) else { return }
        onPeer?(Peer(id: m.rid, name: m.name, plat: m.plat, lastSeen: Date(), peripheral: peripheral))
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        clients[peripheral.identifier]?.connected(true)
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral, error: Error?) {
        clients[peripheral.identifier]?.connected(false)
    }

    func centralManager(_ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral, error: Error?) {
        clients[peripheral.identifier]?.disconnected()
    }
}

/// Blocking calls: always call from a background thread / Task, never from the main thread.
final class GattClient: NSObject, CBPeripheralDelegate {
    private unowned let central: BleCentral
    let peripheral: CBPeripheral
    private var chr: CBCharacteristic?
    private var connectSem = DispatchSemaphore(value: 0)
    private var readySem = DispatchSemaphore(value: 0)
    private var opSem = DispatchSemaphore(value: 0)
    private var isConnected = false
    private var opOK = false
    private var readValue: Data?

    init(central: BleCentral, peripheral: CBPeripheral) {
        self.central = central
        self.peripheral = peripheral
        super.init()
        peripheral.delegate = self
    }

    fileprivate func connected(_ ok: Bool) { isConnected = ok; connectSem.signal() }
    fileprivate func disconnected() { isConnected = false; opSem.signal(); readySem.signal() }

    /// Connect and find the characteristic. Two tries: the first connection to a phone sometimes fails.
    func open(timeout: TimeInterval = 10) -> Bool {
        for _ in 0..<2 {
            connectSem = DispatchSemaphore(value: 0)
            readySem = DispatchSemaphore(value: 0)
            central.manager.connect(peripheral, options: nil)
            if connectSem.wait(timeout: .now() + timeout / 2) == .success, isConnected {
                peripheral.discoverServices([WS.service])
                if readySem.wait(timeout: .now() + timeout / 2) == .success, chr != nil { return true }
            }
            central.manager.cancelPeripheralConnection(peripheral)
            Thread.sleep(forTimeInterval: 0.3)
        }
        return false
    }

    func write(_ d: Data) -> Bool {
        guard isConnected, let c = chr else { return false }
        opSem = DispatchSemaphore(value: 0); opOK = false
        peripheral.writeValue(d, for: c, type: .withResponse)
        _ = opSem.wait(timeout: .now() + 5)
        return opOK
    }

    func read() -> Data? {
        guard isConnected, let c = chr else { return nil }
        opSem = DispatchSemaphore(value: 0); readValue = nil
        peripheral.readValue(for: c)
        _ = opSem.wait(timeout: .now() + 5)
        return readValue
    }

    func close() {
        central.manager.cancelPeripheralConnection(peripheral)
        central.forget(peripheral)
    }

    // MARK: CBPeripheralDelegate
    func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
        guard error == nil, let s = p.services?.first(where: { $0.uuid == WS.service }) else { readySem.signal(); return }
        p.discoverCharacteristics([WS.characteristic], for: s)
    }

    func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor s: CBService, error: Error?) {
        chr = s.characteristics?.first(where: { $0.uuid == WS.characteristic })
        readySem.signal()
    }

    func peripheral(_ p: CBPeripheral, didWriteValueFor c: CBCharacteristic, error: Error?) {
        opOK = (error == nil); opSem.signal()
    }

    func peripheral(_ p: CBPeripheral, didUpdateValueFor c: CBCharacteristic, error: Error?) {
        readValue = (error == nil) ? c.value : nil
        opSem.signal()
    }
}

/// Our own GATT server + advertisement.
///  value: what a connected device reads (offer / our answer). onWrite: what it writes to us.
final class GattHost: NSObject, CBPeripheralManagerDelegate {
    private let queue = DispatchQueue(label: "slopdrop.ble.peripheral")
    private var pm: CBPeripheralManager?
    private var localName = ""
    private let stored = Locked(Data([0]))
    var onWrite: ((Data) -> Void)?
    var onProblem: ((String) -> Void)?
    var onAdvertising: (() -> Void)?

    var value: Data {
        get { stored.value }
        set { stored.value = newValue }
    }

    /// localName: "ws1" + rid + name when receiving, "ws2" + rid when offering files to a PC.
    func start(localName: String) {
        self.localName = localName
        pm = CBPeripheralManager(delegate: self, queue: queue)
    }

    func stop() {
        pm?.stopAdvertising()
        pm?.removeAllServices()
        pm?.delegate = nil
        pm = nil
    }

    func peripheralManagerDidUpdateState(_ p: CBPeripheralManager) {
        switch p.state {
        case .poweredOn:
            let c = CBMutableCharacteristic(type: WS.characteristic, properties: [.read, .write], value: nil,
                                            permissions: [.readable, .writeable])
            let s = CBMutableService(type: WS.service, primary: true)
            s.characteristics = [c]
            p.add(s)
        case .unauthorized:
            onProblem?("Bluetooth is not allowed for slopDrop. Turn it on in Settings > slopDrop.")
        case .poweredOff:
            onProblem?("Bluetooth is off. Turn it on to use slopDrop.")
        default: break
        }
    }

    func peripheralManager(_ p: CBPeripheralManager, didAdd service: CBService, error: Error?) {
        if let error { onProblem?("Bluetooth service failed: \(error.localizedDescription)"); return }
        p.startAdvertising([CBAdvertisementDataServiceUUIDsKey: [WS.service],
                            CBAdvertisementDataLocalNameKey: localName])
    }

    func peripheralManagerDidStartAdvertising(_ p: CBPeripheralManager, error: Error?) {
        if let error { onProblem?("Bluetooth broadcast failed: \(error.localizedDescription)") } else { onAdvertising?() }
    }

    func peripheralManager(_ p: CBPeripheralManager, didReceiveRead request: CBATTRequest) {
        let v = value
        if request.offset > v.count {
            p.respond(to: request, withResult: .invalidOffset)
            return
        }
        request.value = v.subdata(in: request.offset..<v.count)
        p.respond(to: request, withResult: .success)
    }

    func peripheralManager(_ p: CBPeripheralManager, didReceiveWrite requests: [CBATTRequest]) {
        for r in requests { if let v = r.value { onWrite?(v) } }
        if let first = requests.first { p.respond(to: first, withResult: .success) }
    }
}
