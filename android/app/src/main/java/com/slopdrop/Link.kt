package com.slopdrop

import android.annotation.SuppressLint
import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.net.wifi.WifiNetworkSpecifier
import android.net.wifi.p2p.WifiP2pConfig
import android.net.wifi.p2p.WifiP2pManager
import android.os.Build
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Inet4Address
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

class ShareError(msg: String) : Exception(msg)
class Cancel : Exception()

class Link(val ssid: String, val psk: String, val token: String, val hostIps: List<String>)

internal fun randomHex(n: Int): String = Wire.hex(ByteArray(n).also { java.security.SecureRandom().nextBytes(it) })

/** Network name, password and token are worked out from the 6-byte seed the SENDER picked. */
object Crypto {
    private fun h(msg: String): String {
        val m = Mac.getInstance("HmacSHA256")
        m.init(SecretKeySpec("wifishare-v4".toByteArray(), "HmacSHA256"))
        return m.doFinal(msg.toByteArray()).joinToString("") { "%02x".format(it) }
    }

    /** Must match derive_x() in the Linux app (android.py) exactly. An Android phone always hosts the Wi-Fi Direct group. */
    fun derive(seed: String): Link = Link(
        "DIRECT-ws-" + h("ssid:$seed").take(8),
        h("psk:$seed").take(20),
        h("token:$seed").take(20),
        listOf("192.168.49.1"),
    )

    fun portFor(seed: String) = 47000 + (seed.take(4).toInt(16) % 1000)
}

/** SENDER side: creates a temporary Wi-Fi Direct group with a known name and password. */
@SuppressLint("MissingPermission")
class P2pHost(private val ctx: Context) {
    private val mgr: WifiP2pManager? = ctx.getSystemService(WifiP2pManager::class.java)
    private var channel: WifiP2pManager.Channel? = null
    private val OK = -1

    private fun act(block: (WifiP2pManager.ActionListener) -> Unit): Int {
        val latch = CountDownLatch(1)
        val res = AtomicInteger(-2)
        block(object : WifiP2pManager.ActionListener {
            override fun onSuccess() { res.set(OK); latch.countDown() }
            override fun onFailure(reason: Int) { res.set(reason); latch.countDown() }
        })
        latch.await(10, TimeUnit.SECONDS)
        return res.get()
    }

    private fun reason(r: Int) = when (r) {
        0 -> "internal error"; 1 -> "Wi-Fi Direct not supported"; 2 -> "busy"; -2 -> "timed out"; else -> "code $r"
    }

    private fun groupName(m: WifiP2pManager, ch: WifiP2pManager.Channel): String? {
        val latch = CountDownLatch(1)
        val ref = AtomicReference<String?>(null)
        m.requestGroupInfo(ch) { g -> ref.set(g?.networkName); latch.countDown() }
        latch.await(3, TimeUnit.SECONDS)
        return ref.get()
    }

    private companion object { @Volatile var fiveFailedAt = 0L }

    private fun has5GHz(): Boolean = try {
        ctx.applicationContext.getSystemService(WifiManager::class.java).is5GHzBandSupported
    } catch (_: Exception) { false }

    /**
     * band: 0 = Auto, 2 = 2.4 GHz, 5 = 5 GHz.
     * Auto used to hand the choice to Android (GROUP_OWNER_BAND_AUTO), which often picks 2.4 GHz (for example when
     * this phone's own Wi-Fi is on 2.4 GHz) and caps the transfer around 9 MB/s. Auto now ASKS FOR 5 GHz first
     * whenever the phone has it, and only falls back to Android's own choice if a 5 GHz group can't be created.
     * (The Sender still drops to 2.4 GHz when the other device says it can't see 5 GHz.)
     */
    fun start(ssid: String, psk: String, band: Int = 0) {
        val recentlyFailed = System.currentTimeMillis() - fiveFailedAt < 10 * 60_000L
        if (band != 2 && has5GHz() && !(band == 0 && recentlyFailed)) {
            try { startOn(ssid, psk, 5, quick = true); return }
            catch (_: ShareError) { if (band == 0) fiveFailedAt = System.currentTimeMillis() }   // don't retry it for a while
        }
        startOn(ssid, psk, if (band == 2) 2 else 0, quick = false)
    }

    /** quick: a try that must not stall - one attempt (plus one if the system says it is busy) and a short wait. */
    private fun startOn(ssid: String, psk: String, band: Int, quick: Boolean) {
        val m = mgr ?: throw ShareError("This phone doesn't support Wi-Fi Direct.")
        channel?.let { try { it.close() } catch (_: Exception) {} }
        val ch = m.initialize(ctx, ctx.mainLooper, null) ?: throw ShareError("Wi-Fi Direct couldn't be initialised.")
        channel = ch
        val cfg = WifiP2pConfig.Builder()
            .setNetworkName(ssid)
            .setPassphrase(psk)
            .enablePersistentMode(false)
            .setGroupOperatingBand(when (band) {
                2 -> WifiP2pConfig.GROUP_OWNER_BAND_2GHZ
                5 -> WifiP2pConfig.GROUP_OWNER_BAND_5GHZ
                else -> WifiP2pConfig.GROUP_OWNER_BAND_AUTO
            })
            .build()
        var r = act { m.createGroup(ch, cfg, it) }
        if (r != OK && (!quick || r == WifiP2pManager.BUSY)) { // maybe a leftover group: clear it and try once more
            act { m.removeGroup(ch, it) }
            Thread.sleep(300)
            r = act { m.createGroup(ch, cfg, it) }
        }
        if (r != OK) throw ShareError("Wi-Fi Direct couldn't start (${reason(r)}). Make sure Wi-Fi is on.")
        for (i in 1..(if (quick) 60 else 120)) {          // 6 s for the quick 5 GHz try, 12 s otherwise
            if (groupName(m, ch) == ssid) return
            Thread.sleep(100)
        }
        try { act { m.removeGroup(ch, it) } } catch (_: Exception) {}
        throw ShareError("The temporary Wi-Fi network didn't come up.")
    }

    /** Channel frequency in MHz of the running group (0 if unknown). */
    fun frequency(): Int {
        val m = mgr ?: return 0
        val ch = channel ?: return 0
        if (Build.VERSION.SDK_INT < 30) return 0
        val latch = CountDownLatch(1)
        val ref = AtomicInteger(0)
        m.requestGroupInfo(ch) { g -> ref.set(g?.frequency ?: 0); latch.countDown() }
        latch.await(3, TimeUnit.SECONDS)
        return ref.get()
    }

    fun stop() {
        val m = mgr
        val ch = channel
        channel = null
        if (m != null && ch != null) {
            try { act { m.removeGroup(ch, it) } } catch (_: Exception) {}
            try { ch.close() } catch (_: Exception) {}
        }
    }
}

/**
 * RECEIVER side, fast path: become a client of the sender's Wi-Fi Direct group using its name and password.
 * Android shows no "Connect?" dialog for this, and the phone keeps its normal Wi-Fi.
 * Call join() from a background thread; if it returns false, fall back to WifiJoin.
 */
@SuppressLint("MissingPermission")
class DirectJoin(private val ctx: Context) {
    private val mgr: WifiP2pManager? = ctx.getSystemService(WifiP2pManager::class.java)
    @Volatile private var channel: WifiP2pManager.Channel? = null
    @Volatile private var cancelled = false
    @Volatile private var requested = false     // only then is there anything of ours to take down
    /** Why the last join() failed, in a few words (shown to the person, and useful in a bug report). */
    @Volatile var lastError = ""

    private fun act(block: (WifiP2pManager.ActionListener) -> Unit): Int {
        val latch = CountDownLatch(1)
        val res = AtomicInteger(-2)
        block(object : WifiP2pManager.ActionListener {
            override fun onSuccess() { res.set(-1); latch.countDown() }
            override fun onFailure(reason: Int) { res.set(reason); latch.countDown() }
        })
        latch.await(5, TimeUnit.SECONDS)
        return res.get()
    }

    private fun isClientOf(m: WifiP2pManager, ch: WifiP2pManager.Channel, ssid: String): Boolean {
        val latch = CountDownLatch(1)
        val yes = AtomicBoolean(false)
        m.requestGroupInfo(ch) { g -> yes.set(g != null && !g.isGroupOwner && g.networkName == ssid); latch.countDown() }
        latch.await(2, TimeUnit.SECONDS)
        return yes.get()
    }

    private fun why(code: Int) = when (code) {
        WifiP2pManager.P2P_UNSUPPORTED -> "Wi-Fi Direct isn't supported here"
        WifiP2pManager.BUSY -> "Wi-Fi Direct was busy"
        WifiP2pManager.ERROR -> "Wi-Fi Direct reported an error"
        -2 -> "no answer from Wi-Fi Direct"
        else -> "Wi-Fi Direct refused (code $code)"
    }

    /** [attempts] tries: the sender's group can still be coming up when the person accepts very quickly, and the
     *  first scan for it sometimes misses. */
    fun join(ssid: String, psk: String, attempts: Int = 2): Boolean {
        val m = mgr ?: run { lastError = "no Wi-Fi Direct"; return false }
        val ch = m.initialize(ctx, ctx.mainLooper, null) ?: run { lastError = "no Wi-Fi Direct channel"; return false }
        channel = ch
        val cfg = WifiP2pConfig.Builder().setNetworkName(ssid).setPassphrase(psk).enablePersistentMode(false).build()
        for (attempt in 1..attempts) {
            synchronized(Hotspot.LOCK) {        // not while a group of our own is still being removed
                if (cancelled) return false
                var r = act { m.connect(ch, cfg, it) }
                if (r == WifiP2pManager.BUSY) {
                    act { m.removeGroup(ch, it) }
                    Thread.sleep(300)
                    r = act { m.connect(ch, cfg, it) }
                }
                if (r != -1) { lastError = why(r); return false }
                requested = true
            }
            val end = System.currentTimeMillis() + 4500
            while (!cancelled && System.currentTimeMillis() < end) {
                if (isClientOf(m, ch, ssid)) return true
                Thread.sleep(100)
            }
            if (cancelled) return false
            lastError = "the sender's network wasn't found"
            act { m.cancelConnect(ch, it) }
            act { m.removeGroup(ch, it) }
            if (attempt < attempts) Thread.sleep(400)
        }
        return false
    }

    /** Safe to call from any thread, more than once. */
    fun leave() {
        cancelled = true
        val m = mgr ?: return
        val ch = channel ?: return
        channel = null
        Thread {
            synchronized(Hotspot.LOCK) {
                if (requested) {
                    try { act { m.cancelConnect(ch, it) } } catch (_: Exception) {}
                    try { act { m.removeGroup(ch, it) } } catch (_: Exception) {}
                }
                try { ch.close() } catch (_: Exception) {}
            }
        }.start()
    }
}

/** RECEIVER side, fallback: joins the sender's network. Android shows one system "Connect?" prompt. */
class WifiJoin(ctx: Context) {
    private val cm = ctx.getSystemService(ConnectivityManager::class.java)
    private var callback: ConnectivityManager.NetworkCallback? = null
    private var waiter: CountDownLatch? = null
    /** The network as Android reports it right now. It can be replaced or lost after the first onAvailable. */
    @Volatile private var current: Network? = null

    fun network(): Network? = current

    fun join(ssid: String, psk: String, timeoutMs: Int = 90000): Network {
        val spec = WifiNetworkSpecifier.Builder().setSsid(ssid).setWpa2Passphrase(psk).build()
        val req = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .setNetworkSpecifier(spec)
            .build()
        val latch = CountDownLatch(1)
        val net = AtomicReference<Network?>(null)
        waiter = latch
        current = null
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { current = network; net.set(network); latch.countDown() }
            override fun onLost(network: Network) { if (current == network) current = null }
            override fun onUnavailable() { latch.countDown() }
        }
        callback = cb
        cm.requestNetwork(req, cb, timeoutMs)
        latch.await(timeoutMs + 3000L, TimeUnit.MILLISECONDS)
        return net.get() ?: throw ShareError(
            "Couldn't join the sender's network. If Android asked you to connect, please tap Connect."
        )
    }

    fun hostCandidates(net: Network, extra: List<String>): List<String> {
        val l = mutableListOf<String>()
        cm.getLinkProperties(net)?.routes?.forEach { r ->
            val g = r.gateway
            if (g is Inet4Address && !g.isAnyLocalAddress) g.hostAddress?.let { l.add(it) }
        }
        l.addAll(extra)
        return l.distinct()
    }

    fun leave() {
        waiter?.countDown()          // wake a join that is still waiting
        callback?.let { try { cm.unregisterNetworkCallback(it) } catch (_: Exception) {} }
        callback = null
        current = null
    }
}

/**
 * A Wi-Fi Direct group that is already running (created in the background the moment the Send tab opens),
 * plus the TCP server that waits for the receiver. When the user taps a device only Bluetooth talk is left.
 * Use it for ONE transfer: the seed (and so the password) is never reused.
 */
class Hotspot(private val ctx: Context, val band: Int = 0, fixedSeed: String? = null) {
    val seed: String
    val server: ServerSocket
    val link: Link
    private val host = P2pHost(ctx)
    @Volatile var state = 0            // 0 new, 1 starting, 2 up, 3 failed
    @Volatile var error: String? = null
    @Volatile var freq = 0

    init {
        var s = fixedSeed ?: ""
        var ss: ServerSocket? = null
        for (i in 1..50) {
            if (fixedSeed == null) s = randomHex(6)
            val candidate = ServerSocket()
            try {
                candidate.reuseAddress = true
                candidate.bind(InetSocketAddress(Crypto.portFor(s)))
                ss = candidate
                break
            } catch (_: java.io.IOException) {
                try { candidate.close() } catch (_: Exception) {}
                if (fixedSeed != null) break
            }
        }
        seed = s
        server = ss ?: throw ShareError("Couldn't find a free network port.")
        link = Crypto.derive(s)
    }

    fun warm() {
        if (state != 0) return
        state = 1
        Thread {
            synchronized(LOCK) {
                try {
                    host.start(link.ssid, link.psk, band)
                    freq = host.frequency()
                    state = 2
                } catch (e: Exception) {
                    error = e.message
                    state = 3
                }
            }
        }.start()
    }

    fun awaitUp(ms: Long): Boolean {
        val end = System.currentTimeMillis() + ms
        while (state == 1 && System.currentTimeMillis() < end) Thread.sleep(40)
        return state == 2
    }

    fun cool() {
        try { server.close() } catch (_: Exception) {}
        Thread { synchronized(LOCK) { host.stop() } }.start()
    }

    companion object { val LOCK = Any() }
}
