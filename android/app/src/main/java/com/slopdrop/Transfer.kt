package com.slopdrop

import android.content.ContentValues
import android.content.Context
import android.net.Network
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.DocumentsContract
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import java.io.BufferedOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.EOFException
import java.io.IOException
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.security.MessageDigest
import java.util.Locale

interface Callbacks {
    fun status(t: String)
    fun progress(done: Long, total: Long, speed: Double)
    fun done(ok: Boolean, msg: String)
}

class Item(val uri: Uri, val name: String, val size: Long)

fun human(n: Double): String {
    var v = n
    val u = arrayOf("B", "KB", "MB", "GB", "TB")
    var i = 0
    while (v >= 1024 && i < u.size - 1) { v /= 1024; i++ }
    return if (i == 0) String.format(Locale.US, "%.0f %s", v, u[i]) else String.format(Locale.US, "%.1f %s", v, u[i])
}
fun human(n: Long) = human(n.toDouble())

fun loadItem(ctx: Context, uri: Uri): Item? {
    var name = "file"
    var size = -1L
    try {
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                val si = c.getColumnIndex(OpenableColumns.SIZE)
                if (ni >= 0) name = c.getString(ni) ?: name
                if (si >= 0 && !c.isNull(si)) size = c.getLong(si)
            }
        }
        if (size < 0) size = ctx.contentResolver.openAssetFileDescriptor(uri, "r")?.use { it.length } ?: -1L
    } catch (_: Exception) {}
    return if (size < 0) null else Item(uri, name, size)
}

/** Progress with a smoothed speed, reported at most 5 times a second. */
class Meter(private val cb: Callbacks, private val total: Long) {
    private val t0 = System.nanoTime()
    private var last = 0L
    private val hist = ArrayDeque<Pair<Long, Long>>().also { it.addLast(t0 to 0L) }

    fun update(done: Long, force: Boolean = false) {
        val now = System.nanoTime()
        if (!force && now - last < 200_000_000L) return
        last = now
        hist.addLast(now to done)
        while (hist.size > 2 && now - hist.first().first > 3_000_000_000L) hist.removeFirst()
        val (t, b) = hist.first()
        val speed = if (now > t) (done - b) * 1e9 / (now - t) else 0.0
        cb.progress(done, total, speed)
    }

    fun summary(): String {
        update(total, true)
        val secs = maxOf((System.nanoTime() - t0) / 1e9, 0.001)
        return String.format(Locale.US, "%s in %.1fs (%s/s)", human(total), secs, human(total / secs))
    }
}

// Strings on the wire are int32 length + UTF-8 (same as the PC program).
private fun DataOutputStream.writeStr(s: String) {
    val b = s.toByteArray(Charsets.UTF_8)
    writeInt(b.size); write(b)
}

private fun DataInputStream.readStr(max: Int = 4096): String {
    val n = readInt()
    if (n < 0 || n > max) throw IOException("bad string")
    val b = ByteArray(n)
    readFully(b)
    return String(b, Charsets.UTF_8)
}

// =====================================================================================
// Protocol (same as the Linux app, android.py). Who hosts the Wi-Fi network and who sends are separate:
//   1. the CLIENT (the device that joined the network) connects and sends int32 len + token
//   2. the HOST answers one byte: 1 = ok, 0 = refused
//   3. the SENDER sends: int32 count; per file int32 len+name, int64 size; then the bytes
//   4. the RECEIVER answers one byte (1) when everything arrived
//   Cancel while files move: the RECEIVER writes one byte (2) back to the sender and then hangs up (the sender checks
//   for it between chunks). The SENDER just closes the connection: a clean close in the middle of a file means
//   "the sender cancelled" on the receiving side. Before the Wi-Fi connection exists, Bluetooth carries the cancel.
// =====================================================================================

/** The receiver told the sender it cancelled. */
class PeerCancel : Exception()

/** The sender answered our Wi-Fi handshake with "cancelled" (we were still joining when it gave up). */
class SenderCancelled : Exception()

private const val TCP_CANCEL = 2

/** Never blocks: did the receiver send its cancel byte? */
private fun peerSaidCancel(sock: Socket): Boolean = try {
    val ins = sock.getInputStream()
    ins.available() > 0 && ins.read() == TCP_CANCEL
} catch (_: Exception) { false }

/** After sending our cancel byte, read until the other side hangs up: closing with unread data would reset the
 *  connection and could swallow the cancel byte before the other device reads it. */
private fun drainQuietly(s: Socket, ms: Long = 1500) {
    try {
        s.soTimeout = 300
        val buf = ByteArray(1 shl 16)
        val end = System.currentTimeMillis() + ms
        val ins = s.getInputStream()
        while (System.currentTimeMillis() < end) {
            try { if (ins.read(buf) < 0) return } catch (_: SocketTimeoutException) { /* keep waiting */ }
        }
    } catch (_: Exception) {}
}

/** Hang up politely: send our FIN, then wait (briefly) for the other side to hang up too. Closing at once, or taking the
 *  Wi-Fi network down under an open connection, can reset it; the other device then reports "Software caused connection
 *  abort" instead of the real reason (a cancel) or loses the final "got it" byte (a transfer stuck at 99%). */
private fun lingerClose(s: Socket?) {
    if (s == null) return
    try { s.shutdownOutput() } catch (_: Exception) {}
    drainQuietly(s)
    try { s.close() } catch (_: Exception) {}
}

/** After a cancel, a receiver may still be joining the Wi-Fi network. Answer it with "cancelled" (the byte 2 in place of
 *  the handshake's 1/0) for a moment, instead of vanishing: otherwise it only sees a refused or dropped connection and
 *  reports a failure. */
private fun farewell(ss: ServerSocket, ms: Long) {
    val end = System.currentTimeMillis() + ms
    while (System.currentTimeMillis() < end) {
        val s = try { ss.soTimeout = 300; ss.accept() }
                catch (_: SocketTimeoutException) { continue }
                catch (_: Exception) { return }
        try {
            s.soTimeout = 1500
            try { DataInputStream(s.getInputStream()).readStr(256) } catch (_: Exception) {}   // read its token first
            s.getOutputStream().apply { write(TCP_CANCEL); flush() }
            s.shutdownOutput()
            drainQuietly(s, 500)
        } catch (_: Exception) {}
        try { s.close() } catch (_: Exception) {}
    }
}

/** A readable reason for a connection that died under us (instead of the OS text, e.g. "Software caused connection abort"). */
private fun lostMessage(e: IOException): String {
    val m = (e.message ?: "").lowercase(Locale.ROOT)
    return when {
        e is SocketTimeoutException -> "The sender stopped responding."
        "abort" in m || "reset" in m || "broken pipe" in m || "closed" in m || "unreachable" in m ->
            "The Wi-Fi connection to the sender was lost."
        else -> e.message ?: e.javaClass.simpleName
    }
}

/** HOST side: wait for a client that knows the token. */
private fun acceptClient(
    ss: ServerSocket, token: String, timeoutMs: Long,
    cancelled: () -> Boolean, failure: () -> String?, timeoutMsg: String,
    /** Polled between accepts: a connection that WE opened instead (the other phone asked us to connect to it). */
    alternative: () -> Socket? = { null },
): Socket {
    val end = System.currentTimeMillis() + timeoutMs
    while (true) {
        if (cancelled()) throw Cancel()
        failure()?.let { throw ShareError(it) }
        alternative()?.let { return it }
        val left = end - System.currentTimeMillis()
        if (left <= 0) throw ShareError(timeoutMsg)
        ss.soTimeout = minOf(left, 300L).toInt()
        val s = try { ss.accept() }
        catch (e: SocketTimeoutException) { continue }
        catch (e: SocketException) { if (cancelled()) throw Cancel() else throw e }
        var ok = false
        try {
            s.soTimeout = 10_000
            val t = DataInputStream(s.getInputStream()).readStr(256)
            ok = MessageDigest.isEqual(t.toByteArray(), token.toByteArray())
        } catch (_: IOException) {}
        try { s.getOutputStream().apply { write(if (ok) 1 else 0); flush() } } catch (_: IOException) { ok = false }
        if (ok) { s.tcpNoDelay = true; return s }
        try { s.close() } catch (_: Exception) {}
    }
}

/** CLIENT side. */
private fun handshakeClient(sock: Socket, token: String) {
    sock.soTimeout = 15_000
    val out = DataOutputStream(sock.getOutputStream())
    out.writeStr(token); out.flush()
    val answer = sock.getInputStream().read()
    if (answer == TCP_CANCEL) throw SenderCancelled()
    if (answer != 1) throw ShareError("The other device refused the connection.")
    sock.tcpNoDelay = true
}

private fun sendStream(ctx: Context, sock: Socket, items: List<Item>, cb: Callbacks, cancelled: () -> Boolean): String {
    sock.soTimeout = 60_000
    val total = items.sumOf { it.size }
    val meter = Meter(cb, total)
    val out = DataOutputStream(BufferedOutputStream(sock.getOutputStream(), 1 shl 18))
    try {
        out.writeInt(items.size)
        for (item in items) { out.writeStr(item.name); out.writeLong(item.size) }
        out.flush()
    } catch (e: IOException) { if (peerSaidCancel(sock)) throw PeerCancel() else throw e }
    var sent = 0L
    val buf = ByteArray(1 shl 18)
    for (item in items) {
        var left = item.size
        val input = ctx.contentResolver.openInputStream(item.uri) ?: throw ShareError("Couldn't open ${item.name}.")
        input.use {
            while (left > 0) {
                if (cancelled()) throw Cancel()
                if (peerSaidCancel(sock)) throw PeerCancel()
                val n = it.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
                if (n < 0) throw ShareError("${item.name} changed while sending.")
                try { out.write(buf, 0, n) } catch (e: IOException) { if (peerSaidCancel(sock)) throw PeerCancel() else throw e }
                left -= n; sent += n
                meter.update(sent)
            }
        }
    }
    try { out.flush() } catch (e: IOException) { if (peerSaidCancel(sock)) throw PeerCancel() else throw e }
    // Every byte is on its way: show 100% now instead of sitting at 99% while the receiver finishes.
    meter.update(total, true)
    cb.status("Finishing…")
    // The receiver's "got it". Wait in short slices so Cancel still works. Without it we can't claim success: a receiver
    // that fails to save the last file also just hangs up. (Every receiver stays connected until we have read it.)
    var ack = -1
    sock.soTimeout = 300
    val ackEnd = System.currentTimeMillis() + 60_000     // it may still be writing to a slow card
    val ins = sock.getInputStream()
    while (System.currentTimeMillis() < ackEnd) {
        if (cancelled()) throw Cancel()
        try { ack = ins.read(); break }
        catch (_: SocketTimeoutException) { continue }
        catch (_: Exception) { break }
    }
    if (ack == TCP_CANCEL) throw PeerCancel()
    if (ack != 1) throw ShareError("Everything was sent, but the other device didn't confirm it saved the files. " +
        "Check there before deleting anything.")
    return meter.summary()
}

private fun recvStream(ctx: Context, prefs: Prefs, sock: Socket, cb: Callbacks, cancelled: () -> Boolean = { false }): Pair<Int, String> {
    sock.soTimeout = 30_000
    val din = DataInputStream(sock.getInputStream().buffered(1 shl 18))
    val n = din.readInt()
    if (n < 0 || n > 10000) throw ShareError("The sender sent a bad file list.")
    val names = ArrayList<String>()
    val sizes = ArrayList<Long>()
    repeat(n) { names.add(din.readStr()); sizes.add(din.readLong()) }
    if (sizes.any { it < 0 }) throw ShareError("The sender sent a bad file list.")
    val meter = Meter(cb, sizes.sum())
    var got = 0L
    for (i in 0 until n) {
        saveOne(ctx, prefs, din, names[i], sizes[i]) {
            if (cancelled()) throw Cancel()
            got += it; meter.update(got)
        }
    }
    val summary = meter.summary()                // before the linger below, so the speed isn't diluted
    val out = DataOutputStream(sock.getOutputStream())
    out.writeByte(1); out.flush()
    // Don't hang up, or let the session leave the Wi-Fi, until the sender has read the ack: dropping the network
    // right after the write can lose it, and the sender then waits for it (stuck at 99%).
    try { sock.shutdownOutput() } catch (_: Exception) {}
    drainQuietly(sock, 2000)
    return n to summary
}

/** Writes one received file into the folder the user picked, or Downloads/slopDrop. */
/** Finds or creates the sub-folder [name] inside [parent]. */
private fun childDir(ctx: Context, tree: Uri, parent: Uri, name: String): Uri {
    val kids = DocumentsContract.buildChildDocumentsUriUsingTree(tree, DocumentsContract.getDocumentId(parent))
    val cols = arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME,
        DocumentsContract.Document.COLUMN_MIME_TYPE)
    ctx.contentResolver.query(kids, cols, null, null, null)?.use { c ->
        while (c.moveToNext()) if (c.getString(1) == name && c.getString(2) == DocumentsContract.Document.MIME_TYPE_DIR)
            return DocumentsContract.buildDocumentUriUsingTree(tree, c.getString(0))
    }
    return DocumentsContract.createDocument(ctx.contentResolver, parent, DocumentsContract.Document.MIME_TYPE_DIR, name)
        ?: throw ShareError("Couldn't create the folder $name.")
}

private fun saveOne(ctx: Context, prefs: Prefs, din: DataInputStream, rawName: String, size: Long, onBytes: (Int) -> Unit) {
    val parts = rawName.replace('\\', '/').split('/').map { it.trim() }.filter { it != "" && it != "." && it != ".." }
    val name = parts.lastOrNull() ?: "file"
    val dirs = parts.dropLast(1)
    val ext = name.substringAfterLast('.', "").lowercase()
    val mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "application/octet-stream"
    val res = ctx.contentResolver
    var uri: Uri? = null
    var viaTree = false
    prefs.tree?.let { t ->
        try {
            val tree = Uri.parse(t)
            var parent = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree))
            for (d in dirs) parent = childDir(ctx, tree, parent, d)
            uri = DocumentsContract.createDocument(res, parent, mime, name)
            viaTree = uri != null
        } catch (_: Exception) { uri = null }
    }
    val values = ContentValues().apply {
        put(MediaStore.MediaColumns.DISPLAY_NAME, name)
        put(MediaStore.MediaColumns.MIME_TYPE, mime)
        put(MediaStore.MediaColumns.RELATIVE_PATH, (listOf(Environment.DIRECTORY_DOWNLOADS, "slopDrop") + dirs).joinToString("/"))
        put(MediaStore.MediaColumns.IS_PENDING, 1)
    }
    if (uri == null) uri = res.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
    val target = uri ?: throw ShareError("Couldn't create the file $name.")
    try {
        val out = res.openOutputStream(target) ?: throw ShareError("Couldn't write $name.")
        out.use {
            val buf = ByteArray(1 shl 18)
            var left = size
            while (left > 0) {
                val r = din.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
                if (r < 0) throw EOFException("$name arrived incomplete.")
                it.write(buf, 0, r)
                left -= r
                onBytes(r)
            }
        }
        if (!viaTree) {
            values.clear()
            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
            res.update(target, values, null, null)
        }
    } catch (e: Exception) {
        try {
            if (viaTree) DocumentsContract.deleteDocument(res, target) else res.delete(target, null, null)
        } catch (_: Exception) {}
        throw e
    }
}

const val DECLINED = "declined"
const val PEER_CANCELLED = "peer-cancelled"

/** Asks Android to keep Wi-Fi in its fastest, lowest-latency mode (no power saving) while we transfer. */
class PerfLock(ctx: Context) {
    private val lock = try {
        ctx.applicationContext.getSystemService(WifiManager::class.java)
            .createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "slopdrop:transfer")
            .also { it.setReferenceCounted(false) }
    } catch (e: Exception) { null }

    fun acquire() { try { lock?.acquire() } catch (_: Exception) {} }
    fun release() { try { lock?.let { if (it.isHeld) it.release() } } catch (_: Exception) {} }
}

// =====================================================================================
// SENDER. The phone always hosts the Wi-Fi Direct group, and it is ALREADY RUNNING (see Hotspot) when the
// user taps a device. What is left is a short Bluetooth conversation:
//   to a phone    : we connect (GATT client), write the offer, and read "accepted"/"declined"
//   to a computer : we serve the offer (GATT server); the computer connects, and writes its answer
// The offer is also broadcast as a fallback (the receiver ignores whichever copy arrives second).
// =====================================================================================
class Sender(
    private val ctx: Context,
    private val items: List<Item>,
    private val myName: String,
    private val peer: Wire.Msg,
    private val cb: Callbacks,
    private var hot: Hotspot,
) {
    @Volatile private var cancelled = false
    @Volatile private var declined = false
    @Volatile private var peerCancelled = false     // the receiver pressed Cancel
    @Volatile private var advError: String? = null
    @Volatile private var talkFailed = false        // the direct Bluetooth connection didn't work
    @Volatile private var client: Socket? = null
    @Volatile private var reverseTarget: Pair<String, Int>? = null   // where the receiver asked us to connect
    @Volatile private var pending: Socket? = null                     // a connection we are opening to it right now
    private var reverseTries = 0
    private var nextReverse = 0L
    private val radio = BleRadio(ctx)
    @Volatile private var gattClient: GattClient? = null
    @Volatile private var gattServer: GattServer? = null
    private val wm = ctx.applicationContext.getSystemService(WifiManager::class.java)
    private val perf = PerfLock(ctx)

    fun start() { Thread { run() }.start() }

    /** Cancel now: stop our side at once, and tell the other device over Bluetooth so it stops too. */
    fun cancel() {
        if (cancelled) return
        cancelled = true
        // Stop the data stream with a clean FIN (not a reset): the receiver then sees "the sender cancelled". run() keeps
        // the Wi-Fi network up until the receiver has hung up (lingerClose); a hard close is only the fallback.
        try { client?.shutdownOutput() } catch (_: Exception) {}
        try { pending?.close() } catch (_: Exception) {}
        Thread { try { Thread.sleep(3000) } catch (_: InterruptedException) {}; try { client?.close() } catch (_: Exception) {} }.start()
        Thread {
            val cancelByte = byteArrayOf(GattIds.CANCEL.toByte())
            gattClient?.let { g ->                             // Android receiver: write it (retry), then disconnect
                var sent = false
                for (attempt in 1..3) {
                    sent = try { g.write(cancelByte) } catch (_: Exception) { false }
                    if (sent) break
                    if (attempt == 1) try { Thread.sleep(300) } catch (_: InterruptedException) {}
                    else { g.close(); try { g.open(3000) } catch (_: Exception) {} }   // the link dropped: reconnect once
                }
                g.close()
            }
            gattServer?.let { s ->                             // computer receiver: it reads the value
                s.setValue(cancelByte)
                try { Thread.sleep(1500) } catch (_: InterruptedException) {}
                s.close()
            }
            radio.stop()
        }.start()
    }

    private fun onAnswer(v: ByteArray) {
        when (if (v.isEmpty()) -1 else v[0].toInt() and 0xFF) {
            GattIds.ACCEPT -> { if (acceptedAt == 0L) acceptedAt = System.currentTimeMillis(); cb.status("${peer.name} accepted – connecting…") }
            GattIds.DECLINE -> declined = true
            GattIds.CANCEL -> peerCancelled = true
        }
    }

    /** Phone receiver: connect over Bluetooth, hand over the offer, then watch for the answer. */
    private fun talk(offer: Offer) {
        val g = GattClient(ctx, peer.mac)
        gattClient = g
        if (cancelled) { g.close(); return }
        if (!g.open(8000) || !g.write(offer.toBytes())) { talkFailed = true; return }   // phones also hear the broadcast
        val end = System.currentTimeMillis() + 150_000
        var accepted = false
        // keep listening after "accepted" until the Wi-Fi connection exists: the receiver can still cancel
        while (!cancelled && client == null && System.currentTimeMillis() < end) {
            val v = g.read()
            if (v != null && v.isNotEmpty()) {
                Net.parseReverse(v)?.let { reverseTarget = it }       // "connect to me at ip:port"
                val b = v[0].toInt() and 0xFF
                if (b == GattIds.ACCEPT && !accepted) { accepted = true; onAnswer(v) }
                else if (b == GattIds.DECLINE || b == GattIds.CANCEL) { onAnswer(v); return }
            }
            Thread.sleep(120)
        }
    }

    @Volatile private var acceptedAt = 0L

    /**
     * The receiver can't reach us (our firewall / VPN blocks connections coming in) and listens instead: open the
     * connection from this side. Called between accepts, so this never blocks for long.
     */
    private fun tryReverse(): Socket? {
        val target = reverseTarget ?: return null
        val now = System.currentTimeMillis()
        if (now < nextReverse || reverseTries >= 40) return null
        nextReverse = now + 500
        reverseTries++
        val s = Socket()
        pending = s
        return try {
            s.connect(InetSocketAddress(target.first, target.second), 1500)
            handshakeClient(s, hot.link.token)
            s
        } catch (e: Exception) {            // not reachable (yet): the normal way, them connecting to us, stays open
            try { s.close() } catch (_: Exception) {}
            null
        } finally { pending = null }
    }

    private fun run() {
        val t0 = System.currentTimeMillis()
        try {
            cb.status("Preparing the connection…")
            hot.warm()                       // no-op when it is already warm / starting (Send tab warms it)
            // Only when the receiver can't use 5 GHz does the group's channel matter before we make the offer.
            // Otherwise the offer goes out AT ONCE and the group finishes coming up while the receiver answers
            // (it used to wait for the group first, which is the slow part when the person taps quickly).
            if (!peer.five && hot.band != 2) {
                if (!hot.awaitUp(25_000)) throw ShareError(hot.error ?: "Wi-Fi Direct didn't start. Make sure Wi-Fi is on.")
                if (hot.freq == 0 || hot.freq >= 5000) {          // receiver can't see 5 GHz
                    cb.status("Switching to 2.4 GHz for ${peer.name}…")
                    hot.cool()
                    hot = Hotspot(ctx, 2).also { it.warm() }
                }
            }
            if (cancelled) throw Cancel()
            val five = wm.is5GHzBandSupported
            // Behind a VPN / lockdown / firewall apps, connections coming IN are the ones that get blocked, so this
            // phone asks to be the one that opens the connection (a phone that doesn't know this just connects to us).
            val vpn = peer.plat == Wire.ANDROID && Net.vpnActive(ctx)
            val offer = Offer(Wire.ANDROID, five, hot.seed, myName, vpn)
            val announce = Wire.encode(Wire.OFFER, peer.rid, hot.seed, Wire.ANDROID, five, myName, vpn)
            cb.status(if (vpn) "Waiting for ${peer.name} to accept… (VPN is on: this phone will connect to it)"
                      else "Waiting for ${peer.name} to accept…")
            if (peer.plat == Wire.PC) {
                val srv = GattServer(ctx) { v -> onAnswer(v) }
                gattServer = srv
                srv.open()
                srv.setValue(offer.toBytes())
                radio.advertise(announce, true) { advError = it }
            } else {
                radio.advertise(announce, false) { advError = it }
                Thread { talk(offer) }.start()
            }
            val sock = acceptClient(hot.server, hot.link.token, 150_000, { cancelled },
                { if (declined) DECLINED else if (peerCancelled) PEER_CANCELLED
                  else if (hot.state == 3) (hot.error ?: "Wi-Fi Direct didn't start. Make sure Wi-Fi is on.")
                  else if (peer.plat == Wire.PC) advError
                  // a Mac only hears us over the direct connection; a phone also hears the broadcast
                  else if (talkFailed && (peer.plat == Wire.MAC || advError != null))
                      "Couldn't reach ${peer.name} over Bluetooth. Keep it on Receive, close by."
                  else null },
                "${peer.name} didn't connect. It may have declined, or its Wi-Fi couldn't join this phone's " +
                    "network – try again with the devices closer together.",
                { tryReverse() })
            client = sock
            radio.stop()
            gattClient?.lowPower()
            val ready = System.currentTimeMillis() - t0
            val afterAccept = if (acceptedAt > 0) System.currentTimeMillis() - acceptedAt else -1L
            cb.status("Sending…")
            val summary = sendStream(ctx, sock, items, cb) { cancelled }
            val band = if (hot.freq >= 5000) " over 5 GHz" else if (hot.freq > 0) " over 2.4 GHz" else ""
            val setup = "  ·  ready in ${"%.1f".format(ready / 1000.0)} s" +
                (if (afterAccept >= 0) " (${"%.1f".format(afterAccept / 1000.0)} s after Accept)" else "")
            cb.done(true, "Done. $summary$band$setup")
        } catch (e: Cancel) {
            cb.done(false, "Cancelled.")
        } catch (e: PeerCancel) {
            cb.done(false, "Cancelled by ${peer.name}.")
        } catch (e: ShareError) {
            if (e.message == DECLINED) cb.done(false, "${peer.name} declined.")
            else if (e.message == PEER_CANCELLED) cb.done(false, "Cancelled by ${peer.name}.")
            else cb.done(false, "Failed: ${e.message}")
        } catch (e: Exception) {
            if (cancelled) cb.done(false, "Cancelled.")
            else cb.done(false, "Failed: ${e.message ?: e.javaClass.simpleName}")
        } finally {
            radio.stop()
            if (!cancelled) { gattClient?.close(); gattServer?.close() }   // cancel() closes them itself
            lingerClose(client)              // let the receiver read the end/cancel before the Wi-Fi network goes away
            if (cancelled && client == null && acceptedAt > 0) farewell(hot.server, 3000)   // it accepted and may be joining now
            hot.cool()
        }
    }
}

// =====================================================================================
// RECEIVER. Offers arrive over Bluetooth (GATT write from a phone sender, or the broadcast), the answer goes
// back the same way. Then:
//   sender is an Android phone -> that phone's group is already up; we join it and connect
//   sender is a computer       -> WE host the group: it is started the instant the offer arrives, while the
//                                  user is still looking at the Accept dialog, and the computer joins it
// =====================================================================================
class Receiver(
    private val ctx: Context,
    private val cb: Callbacks,
    private val prefs: Prefs,
    private val ask: (String, (Boolean) -> Unit) -> Unit,
) {
    private val main = Handler(Looper.getMainLooper())
    private companion object {
        @Volatile var directFailures = 0
    }

    private val rid = prefs.rid          // saved between runs: the sender never sees this phone twice

    /**
     * A join that starts the moment the offer arrives, while the "accept?" question is still on screen. Finding the
     * sender's network, connecting and getting an address take seconds; they now pass while the person reads and
     * taps, instead of after the tap. It is the very same join that used to start after Accept: nothing is sent or
     * saved until the person accepts (the connection still needs the secret token), and it is undone on No.
     */
    private inner class EarlyJoin(val seed: String, link: Link, attempts: Int) {
        val direct = DirectJoin(ctx)
        @Volatile var done = false
        @Volatile var ok = false
        @Volatile var dropped = false
        init {
            Thread {
                ok = try { direct.join(link.ssid, link.psk, attempts) } catch (_: Exception) { false }
                done = true
            }.apply { isDaemon = true }.start()
            // nobody answered for a while: don't keep this phone in somebody else's network for ever
            main.postDelayed({ if (early === this) cancelEarly() }, 40_000)
        }
        fun drop() { dropped = true; direct.leave() }
    }

    @Volatile private var early: EarlyJoin? = null
    private var lastEarlyAt = 0L

    private fun cancelEarly() {
        early?.drop()
        early = null
    }

    private fun maybeStartEarly(o: Offer) {
        if (o.plat != Wire.ANDROID || !prefs.earlyJoin) return
        if (!prefs.directWorked && directFailures >= 2) return      // the quiet join has never worked on this phone
        val now = System.currentTimeMillis()
        if (now - lastEarlyAt < 5_000) return                       // a stream of offers can't keep dragging this phone around
        lastEarlyAt = now
        early = EarlyJoin(o.seed, Crypto.derive(o.seed), if (prefs.directWorked) 3 else 2)
    }
    @Volatile private var activeDirect: DirectJoin? = null
    val isBusy: Boolean get() = busy
    private val radio = BleRadio(ctx)
    private val ignored = HashSet<String>()
    private val wm = ctx.applicationContext.getSystemService(WifiManager::class.java)
    private val perf = PerfLock(ctx)
    private var gatt: GattServer? = null
    @Volatile private var busy = false
    @Volatile private var stopped = false
    @Volatile private var activeJoin: WifiJoin? = null
    @Volatile private var activeSock: Socket? = null
    @Volatile private var spec: Hotspot? = null
    @Volatile private var sessionCancelled = false
    @Volatile private var sessionRunning = false
    /** Set by the activity: closes the Accept dialog if the sender cancels while it is showing. */
    var dismissAsk: () -> Unit = {}

    private fun five() = wm.isWifiEnabled && wm.is5GHzBandSupported

    private fun listen() {
        val fail = { why: String -> cb.status("Failed: $why") }
        if (gatt == null) {
            gatt = GattServer(ctx) { v ->
                if (v.size == 1 && (v[0].toInt() and 0xFF) == GattIds.CANCEL) onSenderCancel()
                else Offer.parse(v)?.let { onOffer(it) }
            }.also { it.open() }
        }
        radio.advertise(Wire.encode(Wire.RECEIVER, rid, null, Wire.ANDROID, five(), prefs.name), true, fail)
        radio.scan(::onMsg, fail)
    }

    private val watchdog = object : Runnable {
        override fun run() {
            if (stopped) return
            if (!busy) listen()                 // keep broadcasting: re-arm the advertisement and the scan
            main.postDelayed(this, 30_000)
        }
    }

    fun start() {
        listen()
        main.postDelayed(watchdog, 30_000)
    }

    fun stop() {
        stopped = true
        main.removeCallbacks(watchdog)
        radio.stop()
        gatt?.close(); gatt = null
        try { activeSock?.close() } catch (_: Exception) {}
        activeJoin?.leave()
        activeDirect?.leave()
        cancelEarly()
        spec?.cool(); spec = null
    }

    private fun onMsg(m: Wire.Msg) {
        if (m.type != Wire.OFFER || m.rid != rid) return
        onOffer(Offer(m.plat, m.five, m.salt, m.name, m.reverse))
    }

    private fun onOffer(o: Offer) {
        if (stopped || busy || o.seed in ignored) return
        busy = true
        sessionCancelled = false
        ignored.add(o.seed)
        gatt?.setValue(byteArrayOf(0))
        maybeStartEarly(o)                  // the join runs while the question is on screen
        if (o.plat != Wire.ANDROID) {
            // get the group going now, in parallel with the question
            spec = try { Hotspot(ctx, if (o.five) prefs.band else 2, o.seed).also { it.warm() } } catch (e: Exception) { null }
        }
        ask(o.name) { yes ->
            if (stopped || sessionCancelled) { cancelEarly(); return@ask }
            if (yes) {
                gatt?.setValue(byteArrayOf(GattIds.ACCEPT.toByte()))
                Thread { session(o) }.start()
            } else {
                gatt?.setValue(byteArrayOf(GattIds.DECLINE.toByte()))
                cancelEarly()                // back out of the network we joined while asking
                spec?.cool(); spec = null
                cb.status("Declined. Waiting for a sender…")
                resume()
            }
        }
    }

    /**
     * The person pressed Cancel on THIS phone while connecting or receiving. The sender is told:
     *   files are moving      -> one byte on the Wi-Fi connection (the session then drains and closes it)
     *   still connecting      -> over Bluetooth (the sender keeps listening until the Wi-Fi connection exists)
     */
    fun cancelSession() {
        if (!busy || sessionCancelled || stopped) return
        sessionCancelled = true
        dismissAsk()
        cancelEarly()
        Thread {
            val s = activeSock
            if (s != null) {
                try { s.getOutputStream().apply { write(TCP_CANCEL); flush() }; s.shutdownOutput() } catch (_: Exception) {}
            } else {
                gatt?.setValue(byteArrayOf(GattIds.CANCEL.toByte()))
                activeJoin?.leave()                  // wake a join that is still waiting
                activeDirect?.leave()
            }
            cb.status("Cancelled. Waiting for a sender…")
            if (!sessionRunning) main.post { resume() }
        }.start()
    }

    /** The sender pressed Cancel: stop this device's part of the transfer at once. */
    private fun onSenderCancel() {
        if (stopped || !busy) return
        sessionCancelled = true
        dismissAsk()
        cancelEarly()
        spec?.cool(); spec = null
        activeJoin?.leave()
        activeDirect?.leave()
        try { activeSock?.close() } catch (_: Exception) {}
        cb.status("The sender cancelled.")
        if (!sessionRunning) resume()     // the session isn't running, so nobody else will re-listen
    }

    private fun resume() {
        cancelEarly()
        busy = false
        if (!stopped) listen()
    }

    private fun session(o: Offer) {
        val join = WifiJoin(ctx)
        activeJoin = join
        sessionRunning = true
        radio.stop()    // silent radio while the files move: Wi-Fi gets all of it
        val t0 = System.currentTimeMillis()
        var readyMs = 0L
        try {
            val link = Crypto.derive(o.seed)
            val port = Crypto.portFor(o.seed)
            val sock: Socket
            if (o.plat != Wire.ANDROID) {
                cb.status("Connecting… getting ready for ${o.name}")
                val h = spec ?: throw ShareError("Couldn't prepare the Wi-Fi network.")
                if (!h.awaitUp(60_000)) throw ShareError(h.error ?: "Wi-Fi Direct didn't start.")
                cb.status("Connecting… waiting for ${o.name} to join")
                sock = acceptClient(h.server, link.token, 120_000, { stopped || sessionCancelled }, { null },
                    "${o.name} didn't connect. Its Wi-Fi may not have been able to join – try again.")
            } else {
                cb.status("Connecting to ${o.name}…")
                // 1. Join the sender's Wi-Fi Direct group without Android's "Connect?" prompt, then open the TCP
                //    connection from whichever side is able to: normally this phone; if the sender is behind a VPN or
                //    firewall it asked to connect to us instead (and we do the same when connecting out fails).
                var s: Socket? = null
                var shaken = false
                val direct = joinDirect(link, o.seed)
                if (direct != null) {
                    val sendersTurn = o.reverse && !Net.vpnActive(ctx)   // our own VPN wins: then we open it
                    s = if (sendersTurn) serve(link, port, 12_000) ?: dial(link, port, 6_000)
                        else dial(link, port, 5_000) ?: serve(link, port, 12_000) ?: dial(link, port, 4_000)
                    if (s != null) { directFailures = 0; prefs.directWorked = true; shaken = true }
                    else { direct.leave(); activeDirect = null; directFailures++; directWhy = "it joined but couldn't connect" }
                }
                if (s == null) cb.status("Connecting… couldn't join directly ($directWhy). If Android asks, tap Connect.")
                // 2. The old way (Android shows a "Connect?" prompt). The network can drop or be replaced right after
                //    Android reports it (that is when binding a socket to it fails with "Operation not permitted").
                //    Re-join up to 3 times before giving up.
                for (attempt in 1..3) {
                    if (s != null) break
                    join.join(link.ssid, link.psk)
                    cb.status("Connected in ${(System.currentTimeMillis() - t0) / 100 / 10.0} s. Contacting ${o.name}…")
                    try { s = connect(join, port, link.hostIps); break }
                    catch (e: NetworkLost) {
                        cb.status("Connecting… the Wi-Fi dropped, trying again")
                        join.leave()
                        Thread.sleep(600)
                    }
                }
                sock = s ?: throw ShareError("The Wi-Fi connection to the sender kept dropping. Try again with the phones closer together.")
                if (!shaken) handshakeClient(sock, link.token)
            }
            activeSock = sock
            readyMs = System.currentTimeMillis() - t0      // Accept -> connected: the automatic part of the wait
            sock.use {
                val (n, summary) = try {
                    recvStream(ctx, prefs, it, cb) { sessionCancelled }
                } finally {
                    if (sessionCancelled) drainQuietly(it)     // we cancelled: let the sender read it before we hang up
                }
                cb.status("Received $n file${if (n != 1) "s" else ""} ($summary) in ${prefs.folderLabel()}" +
                    "  ·  ready ${"%.1f".format(readyMs / 1000.0)} s after Accept.\n" +
                    "Still waiting for more – turn receiving off when you're done.")
            }
        } catch (e: Cancel) {
            // stopped by the user
        } catch (e: SenderCancelled) {
            if (!stopped && !sessionCancelled) cb.status("The sender cancelled.")
        } catch (e: ShareError) {
            failUnlessSenderCancelled(e.message ?: "something went wrong")
        } catch (e: EOFException) {
            // the sender hung up cleanly in the middle of the files: that is how its Cancel arrives over Wi-Fi
            if (!stopped && !sessionCancelled) cb.status("The sender cancelled.")
        } catch (e: IOException) {
            failUnlessSenderCancelled(lostMessage(e))
        } catch (e: Exception) {
            failUnlessSenderCancelled(e.message ?: e.javaClass.simpleName)
        } finally {
            activeSock = null
            sessionRunning = false
            join.leave()
            activeJoin = null
            activeDirect?.leave(); activeDirect = null
            spec?.cool(); spec = null
            // after our own Cancel, give the sender a moment to read it over Bluetooth before listening again
            main.postDelayed({ resume() }, if (sessionCancelled) 1500L else 0L)
        }
    }

    /**
     * A cancelling sender can take its Wi-Fi network down (connection refused, dropped, reset) before its cancel reaches
     * us over Wi-Fi, and the Bluetooth cancel can be a moment behind. So before showing ANY failure, wait a few seconds
     * for the Bluetooth cancel (onSenderCancel sets sessionCancelled and shows "The sender cancelled.").
     */
    private fun failUnlessSenderCancelled(why: String) {
        if (stopped || sessionCancelled) return
        val end = System.currentTimeMillis() + 4000
        while (!stopped && !sessionCancelled && System.currentTimeMillis() < end) Thread.sleep(100)
        if (!stopped && !sessionCancelled) cb.status("Failed: $why")
    }

    @Volatile private var directWhy = ""

    /** The dialog-free way in. null = it didn't work (now, or on these phones); the Wi-Fi join is used instead. */
    private fun joinDirect(link: Link, seed: String): DirectJoin? {
        early?.let { if (it.seed != seed) cancelEarly() }          // left over from another offer: undo it
        // the join that was started when the offer arrived: usually finished by now, so this is instant
        val started = early?.takeIf { it.seed == seed && !it.dropped }
        if (started != null) {
            early = null
            activeDirect = started.direct
            val end = System.currentTimeMillis() + 25_000
            while (!started.done && !stopped && !sessionCancelled && System.currentTimeMillis() < end) Thread.sleep(25)
            if (stopped || sessionCancelled) { started.direct.leave(); activeDirect = null; throw Cancel() }
            if (started.done && started.ok) return started.direct
            started.direct.leave()
            activeDirect = null
            directWhy = started.direct.lastError.ifEmpty { "unknown reason" }
            android.util.Log.w("slopDrop", "early join failed: $directWhy")
            directFailures++
            return null
        }
        val worked = prefs.directWorked
        if (!worked && directFailures >= 2) { directWhy = "it hasn't worked on this phone"; return null }
        val direct = DirectJoin(ctx)
        activeDirect = direct
        // on a phone where it has worked before, a miss is more likely bad luck than "unsupported": try harder
        val ok = try { direct.join(link.ssid, link.psk, if (worked) 3 else 2) } catch (e: Exception) { false }
        if (ok) return direct
        direct.leave()
        activeDirect = null
        if (stopped || sessionCancelled) throw Cancel()
        directWhy = direct.lastError.ifEmpty { "unknown reason" }
        android.util.Log.w("slopDrop", "direct join failed: $directWhy")
        directFailures++
        return null
    }

    /** This phone opens the connection to the sender (and shows the token). Null if it can't within [ms]. */
    private fun dial(link: Link, port: Int, ms: Long): Socket? {
        val end = System.currentTimeMillis() + ms
        while (!stopped && !sessionCancelled && System.currentTimeMillis() < end) {
            val s = Socket()
            try {
                s.connect(InetSocketAddress(link.hostIps[0], port), 800)
                s.tcpNoDelay = true                 // the little handshake messages must not wait to be bundled
                handshakeClient(s, link.token)
                return s
            } catch (_: IOException) {              // not reachable yet (our address arrives a moment after joining)
                try { s.close() } catch (_: Exception) {}
                Thread.sleep(50)
            }
        }
        if (stopped || sessionCancelled) throw Cancel()
        return null
    }

    /** The sender opens the connection: listen, and tell it where over Bluetooth. Null if nobody comes within [ms]. */
    private fun serve(link: Link, port: Int, ms: Long): Socket? {
        // our address on the shared network arrives a moment after joining (DHCP): wait for it
        var ip: ByteArray? = null
        val ipEnd = System.currentTimeMillis() + 6000
        while (ip == null && !stopped && !sessionCancelled && System.currentTimeMillis() < ipEnd) {
            ip = Net.addressNear(link.hostIps[0])
            if (ip == null) Thread.sleep(200)
        }
        if (stopped || sessionCancelled) throw Cancel()
        if (ip == null) return null
        val ss = try { ServerSocket(port) } catch (_: IOException) { return null }
        cb.status("Connecting… waiting for the sender to connect to this phone")
        gatt?.setValue(Net.reverseInfo(ip, port))
        try {
            return acceptClient(ss, link.token, ms, { stopped || sessionCancelled }, { null }, "")
        } catch (e: ShareError) {
            return null                             // nobody came: try the other way round
        } finally {
            try { ss.close() } catch (_: Exception) {}
            if (!stopped && !sessionCancelled) gatt?.setValue(byteArrayOf(GattIds.ACCEPT.toByte()))   // don't hide a Cancel
        }
    }

    private class NetworkLost : Exception()

    private fun connect(join: WifiJoin, port: Int, extra: List<String>): Socket {
        var lostSince = 0L
        for (i in 1..80) {
            if (stopped || sessionCancelled) throw Cancel()
            val net = join.network()                       // always the latest one, never a stale reference
            if (net == null) {
                if (lostSince == 0L) lostSince = System.currentTimeMillis()
                if (System.currentTimeMillis() - lostSince > 4000) throw NetworkLost()
                Thread.sleep(250)
                continue
            }
            lostSince = 0L
            for (h in join.hostCandidates(net, extra)) {
                // creating the socket binds it to the network; that fails (EPERM) if the network just went away
                val s = try { net.socketFactory.createSocket() } catch (_: Exception) { null } ?: continue
                try {
                    s.connect(InetSocketAddress(h, port), 1200)
                    return s
                } catch (_: IOException) {
                    try { s.close() } catch (_: Exception) {}
                }
            }
            Thread.sleep(250)
        }
        throw ShareError("Joined the network but couldn't reach the sender.")
    }
}
