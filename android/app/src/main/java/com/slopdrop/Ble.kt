package com.slopdrop

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothManager
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelUuid
import android.os.SystemClock
import java.io.ByteArrayOutputStream

/**
 * Bluetooth Low Energy is used ONLY for discovery (phones and Linux PCs use the same format).
 * Layout (manufacturer data, company id 0x5753):
 *   receiver: [0x57][1][rid 4][platform][name <= 16 bytes]
 *   offer:    [0x57][2][rid 4][salt 6][platform][name <= 10 bytes]
 *   platform byte: low nibble 1 = Android, 2 = PC; 0x10 = can use 5 GHz
 */
object Wire {
    const val COMPANY = 0x5753
    const val RECEIVER = 1
    const val OFFER = 2
    const val ANDROID = 1
    const val PC = 2
    const val MAC = 4   // Mac: can only JOIN a network, so the phone creates it
    private const val F5 = 0x10
    private const val FREV = 0x20   // offer from a sender behind a VPN / firewall: "I will connect to you"

    class Msg(val type: Int, val rid: String, val salt: String, val plat: Int, val five: Boolean, val name: String,
              val reverse: Boolean = false) {
        var mac: String = ""   // Bluetooth address it was heard from (needed to connect)
    }

    fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }
    fun unhex(s: String) = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    /** UTF-8 bytes of [name], cut on a character boundary to at most [limit] bytes. */
    fun fit(name: String, limit: Int): ByteArray {
        val sb = StringBuilder()
        var n = 0
        var i = 0
        while (i < name.length) {
            val cp = name.codePointAt(i)
            val part = String(Character.toChars(cp))
            val len = part.toByteArray(Charsets.UTF_8).size
            if (n + len > limit) break
            sb.append(part); n += len
            i += Character.charCount(cp)
        }
        return sb.toString().toByteArray(Charsets.UTF_8)
    }

    fun encode(type: Int, rid: String, salt: String?, plat: Int, five: Boolean, name: String, reverse: Boolean = false): ByteArray {
        val o = ByteArrayOutputStream()
        o.write(0x57); o.write(type); o.write(unhex(rid))
        if (type == OFFER) o.write(unhex(salt ?: "000000000000"))
        o.write(plat or (if (five) F5 else 0) or (if (reverse) FREV else 0))
        o.write(fit(name, if (type == RECEIVER) 16 else 10))
        return o.toByteArray()
    }

    fun decode(b: ByteArray?): Msg? {
        if (b == null || b.size < 7 || b[0] != 0x57.toByte()) return null
        val type = b[1].toInt()
        val rid = hex(b.copyOfRange(2, 6))
        val salt: String
        val pb: Int
        val nameOff: Int
        when {
            type == RECEIVER -> { salt = ""; pb = b[6].toInt() and 0xFF; nameOff = 7 }
            type == OFFER && b.size >= 13 -> { salt = hex(b.copyOfRange(6, 12)); pb = b[12].toInt() and 0xFF; nameOff = 13 }
            else -> return null
        }
        val name = String(b, nameOff, b.size - nameOff, Charsets.UTF_8).filter { !it.isISOControl() }.trim()
        return Msg(type, rid, salt, pb and 0x0F, (pb and F5) != 0, name.ifEmpty { "Device" }, (pb and FREV) != 0)
    }

    /** A Mac receiver: it can't send manufacturer data, so it advertises our GATT service UUID + local name
     *  "wm1" + 8 hex rid + name. Always 5 GHz capable. */
    fun decodeIos(localName: String?): Msg? {
        val n = localName ?: return null
        if (n.length < 11 || !n.startsWith("wm1")) return null
        val rid = n.substring(3, 11).lowercase()
        if (!rid.all { it in '0'..'9' || it in 'a'..'f' }) return null
        return Msg(RECEIVER, rid, "", MAC, true, n.substring(11).trim().ifEmpty { "Mac" })
    }

    fun baseName(): String =
        (Build.MODEL ?: "Android").filter { it.code in 32..126 }.trim().ifEmpty { "Android" }
}

@SuppressLint("MissingPermission")
class BleRadio(ctx: Context) {
    private val adapter: BluetoothAdapter? =
        (ctx.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager).adapter
    private var adCb: AdvertiseCallback? = null
    private var scCb: ScanCallback? = null

    fun advertise(payload: ByteArray, connectable: Boolean, onFail: (String) -> Unit) {
        stopAdvertising()
        val adv = adapter?.bluetoothLeAdvertiser
            ?: return onFail("This phone can't broadcast over Bluetooth LE.")
        val settings = AdvertiseSettings.Builder()
            .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
            .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
            .setConnectable(connectable)
            .setTimeout(0)
            .build()
        val data = AdvertiseData.Builder()
            .setIncludeDeviceName(false)
            .setIncludeTxPowerLevel(false)
            .addManufacturerData(Wire.COMPANY, payload)
            .build()
        val cb = object : AdvertiseCallback() {
            override fun onStartFailure(errorCode: Int) = onFail("Bluetooth broadcast failed (code $errorCode).")
        }
        adCb = cb
        try { adv.startAdvertising(settings, data, cb) } catch (e: Exception) { onFail("Bluetooth broadcast failed: ${e.message}") }
    }

    fun scan(onMsg: (Wire.Msg) -> Unit, onFail: (String) -> Unit) {
        stopScan()
        val sc = adapter?.bluetoothLeScanner ?: return onFail("Bluetooth scanning isn't available.")
        val filter = ScanFilter.Builder()
            .setManufacturerData(Wire.COMPANY, byteArrayOf(0x57), byteArrayOf(0xFF.toByte()))
            .build()
        // Macs can't send manufacturer data: they advertise our GATT service UUID + a local name
        val iosFilter = ScanFilter.Builder().setServiceUuid(ParcelUuid(GattIds.SERVICE)).build()
        val settings = ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build()
        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) {
                val rec = result.scanRecord
                (Wire.decode(rec?.getManufacturerSpecificData(Wire.COMPANY)) ?: Wire.decodeIos(rec?.deviceName))?.let {
                    it.mac = result.device.address
                    onMsg(it)
                }
            }
            override fun onScanFailed(errorCode: Int) = onFail("Bluetooth scan failed (code $errorCode).")
        }
        scCb = cb
        startWithinLimit(cb) {
            try { sc.startScan(listOf(filter, iosFilter), settings, cb) }
            catch (e: Exception) { onFail("Bluetooth scan failed: ${e.message}") }
        }
    }

    /** Android silently drops the results of an app that starts more than 5 scans in 30 s (flipping between the tabs
     *  is enough). Past that, wait for a free slot instead of starting a scan that would never report anything. */
    private fun startWithinLimit(cb: ScanCallback, start: () -> Unit) {
        if (scCb !== cb) return                 // stopped again while waiting
        val now = SystemClock.elapsedRealtime()
        while (starts.isNotEmpty() && now - starts.first() > 30_000) starts.removeFirst()
        if (starts.size >= 5) {
            main.postDelayed({ startWithinLimit(cb, start) }, starts.first() + 30_100 - now)
            return
        }
        starts.addLast(now)
        start()
    }

    private companion object {                  // the limit counts per app, so shared by all radios (main thread only)
        val starts = ArrayDeque<Long>()
        val main = Handler(Looper.getMainLooper())
    }

    fun stopAdvertising() {
        adCb?.let { try { adapter?.bluetoothLeAdvertiser?.stopAdvertising(it) } catch (_: Exception) {} }
        adCb = null
    }

    fun stopScan() {
        scCb?.let { try { adapter?.bluetoothLeScanner?.stopScan(it) } catch (_: Exception) {} }
        scCb = null
    }

    fun stop() { stopAdvertising(); stopScan() }
}
