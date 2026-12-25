package com.slopdrop

import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattServer
import android.bluetooth.BluetoothGattServerCallback
import android.bluetooth.BluetoothGattService
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.os.Handler
import android.os.Looper
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The Bluetooth connection used for the short "conversation" before Wi-Fi takes over.
 * One characteristic. Messages are tiny (<= 18 bytes) so no MTU tricks are needed:
 *   offer  [1][platform flags][seed 6][sender name <= 10 bytes]   (sender -> receiver)
 *   answer [0x10] accepted / [0x11] declined                       (receiver -> sender)
 *   answer [0x10][1][ip 4][port 2]  accepted, and "connect to me at this address" (see Net.reverseInfo)
 * The client writes its message and polls (reads) for the other side's.
 */
object GattIds {
    val SERVICE: UUID = UUID.fromString("5a1d0001-7a31-4c1e-9d3e-6a6c6f6e7731")
    val CHAR: UUID = UUID.fromString("5a1d0002-7a31-4c1e-9d3e-6a6c6f6e7731")
    const val ACCEPT = 0x10
    const val DECLINE = 0x11
    const val CANCEL = 0x12   // either side: "I cancelled this transfer"
}

class Offer(val plat: Int, val five: Boolean, val seed: String, val name: String, val reverse: Boolean = false) {
    fun toBytes(): ByteArray {
        val n = Wire.fit(name, 10)
        return byteArrayOf(1, (plat or (if (five) 0x10 else 0) or (if (reverse) 0x20 else 0)).toByte()) + Wire.unhex(seed) + n
    }

    companion object {
        fun parse(b: ByteArray): Offer? {
            if (b.size < 8 || b[0].toInt() != 1) return null
            val flags = b[1].toInt() and 0xFF
            val name = String(b, 8, b.size - 8, Charsets.UTF_8).filter { !it.isISOControl() }.trim()
            return Offer(flags and 0x0F, (flags and 0x10) != 0, Wire.hex(b.copyOfRange(2, 8)), name.ifEmpty { "Device" },
                (flags and 0x20) != 0)
        }
    }
}

/** Phone side that is connected TO: shows a value to the client and reports what the client writes. */
@SuppressLint("MissingPermission")
class GattServer(private val ctx: Context, private val onWrite: (ByteArray) -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private var server: BluetoothGattServer? = null
    @Volatile private var value = byteArrayOf(0)

    private val callback = object : BluetoothGattServerCallback() {
        override fun onCharacteristicReadRequest(
            device: BluetoothDevice, requestId: Int, offset: Int, characteristic: BluetoothGattCharacteristic,
        ) {
            val v = value
            val part = if (offset <= v.size) v.copyOfRange(offset, v.size) else ByteArray(0)
            server?.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, offset, part)
        }

        override fun onCharacteristicWriteRequest(
            device: BluetoothDevice, requestId: Int, characteristic: BluetoothGattCharacteristic,
            preparedWrite: Boolean, responseNeeded: Boolean, offset: Int, v: ByteArray,
        ) {
            if (responseNeeded) server?.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, offset, v)
            main.post { onWrite(v.copyOf()) }
        }
    }

    fun open(): Boolean {
        val mgr = ctx.getSystemService(BluetoothManager::class.java)
        val srv = mgr.openGattServer(ctx, callback) ?: return false
        val ch = BluetoothGattCharacteristic(
            GattIds.CHAR,
            BluetoothGattCharacteristic.PROPERTY_READ or BluetoothGattCharacteristic.PROPERTY_WRITE,
            BluetoothGattCharacteristic.PERMISSION_READ or BluetoothGattCharacteristic.PERMISSION_WRITE,
        )
        val svc = BluetoothGattService(GattIds.SERVICE, BluetoothGattService.SERVICE_TYPE_PRIMARY)
        svc.addCharacteristic(ch)
        srv.addService(svc)
        server = srv
        return true
    }

    fun setValue(b: ByteArray) { value = b }

    fun close() {
        try { server?.close() } catch (_: Exception) {}
        server = null
    }
}

/** Phone side that connects: used when an Android sender talks to an Android receiver. */
@SuppressLint("MissingPermission")
class GattClient(private val ctx: Context, private val addr: String) {
    private var gatt: BluetoothGatt? = null
    private var chr: BluetoothGattCharacteristic? = null
    @Volatile private var ready = CountDownLatch(1)
    @Volatile private var ok = false
    @Volatile private var op: CountDownLatch? = null
    @Volatile private var opStatus = -1
    @Volatile private var readBytes: ByteArray? = null

    private val cb = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED && status == BluetoothGatt.GATT_SUCCESS) {
                try { g.requestConnectionPriority(BluetoothGatt.CONNECTION_PRIORITY_HIGH) } catch (_: Exception) {}
                g.discoverServices()
            } else { ok = false; ready.countDown(); op?.countDown() }
        }

        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
            chr = g.getService(GattIds.SERVICE)?.getCharacteristic(GattIds.CHAR)
            ok = chr != null && status == BluetoothGatt.GATT_SUCCESS
            ready.countDown()
        }

        override fun onCharacteristicWrite(g: BluetoothGatt, c: BluetoothGattCharacteristic, status: Int) {
            opStatus = status; op?.countDown()
        }

        @Suppress("DEPRECATION")
        @Deprecated("Deprecated in Java")
        override fun onCharacteristicRead(g: BluetoothGatt, c: BluetoothGattCharacteristic, status: Int) {
            readBytes = if (status == BluetoothGatt.GATT_SUCCESS) c.value else null
            op?.countDown()
        }

        override fun onCharacteristicRead(g: BluetoothGatt, c: BluetoothGattCharacteristic, value: ByteArray, status: Int) {
            readBytes = if (status == BluetoothGatt.GATT_SUCCESS) value else null
            op?.countDown()
        }
    }

    /** Connect and find the characteristic; two tries because the first one often fails with status 133. */
    fun open(timeoutMs: Long): Boolean {
        val mgr = ctx.getSystemService(BluetoothManager::class.java)
        val dev = try { mgr.adapter.getRemoteDevice(addr) } catch (e: Exception) { return false }
        for (attempt in 1..2) {
            ready = CountDownLatch(1); ok = false
            gatt = dev.connectGatt(ctx, false, cb, BluetoothDevice.TRANSPORT_LE)
            ready.await(timeoutMs / 2, TimeUnit.MILLISECONDS)
            if (ok) return true
            try { gatt?.close() } catch (_: Exception) {}
            gatt = null
        }
        return false
    }

    @Synchronized
    @Suppress("DEPRECATION")
    fun write(b: ByteArray): Boolean {
        val g = gatt ?: return false
        val c = chr ?: return false
        val l = CountDownLatch(1)
        op = l; opStatus = -1
        c.writeType = BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
        c.value = b
        if (!g.writeCharacteristic(c)) return false
        l.await(5, TimeUnit.SECONDS)
        return opStatus == BluetoothGatt.GATT_SUCCESS
    }

    @Synchronized
    fun read(): ByteArray? {
        val g = gatt ?: return null
        val c = chr ?: return null
        val l = CountDownLatch(1)
        op = l; readBytes = null
        if (!g.readCharacteristic(c)) return null
        l.await(5, TimeUnit.SECONDS)
        return readBytes
    }

    /** Keep the Bluetooth link but make it as quiet as possible while the files move over Wi-Fi. */
    fun lowPower() {
        try { gatt?.requestConnectionPriority(BluetoothGatt.CONNECTION_PRIORITY_LOW_POWER) } catch (_: Exception) {}
    }

    fun close() {
        try { gatt?.disconnect(); gatt?.close() } catch (_: Exception) {}
        gatt = null
    }
}
