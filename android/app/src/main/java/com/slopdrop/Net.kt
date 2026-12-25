package com.slopdrop

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import java.net.Inet4Address
import java.net.NetworkInterface

/** Network facts used to decide which phone should open the connection. */
object Net {
    /** A VPN (including "always-on" / "block connections without VPN" and firewall apps that work as a VPN) is active. */
    fun vpnActive(ctx: Context): Boolean = try {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val active = cm.activeNetwork?.let { cm.getNetworkCapabilities(it) }
        active?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
    } catch (_: Exception) { false }

    /** This phone's own IPv4 address in the same /24 as [peer] (the sender's address on the shared network), or null. */
    fun addressNear(peer: String): ByteArray? {
        val want = peer.split('.').take(3)
        if (want.size < 3) return null
        return try {
            NetworkInterface.getNetworkInterfaces().toList().flatMap { it.inetAddresses.toList() }
                .filterIsInstance<Inet4Address>()
                .firstOrNull { it.hostAddress != peer && it.hostAddress?.split('.')?.take(3) == want }
                ?.address
        } catch (_: Exception) { null }
    }

    /** The answer value that means "accepted, and please connect to me at ip:port" (the first byte stays ACCEPT, so
     *  versions that don't know about this still read it as a plain accept). */
    fun reverseInfo(ip: ByteArray, port: Int): ByteArray =
        byteArrayOf(GattIds.ACCEPT.toByte(), 1) + ip + byteArrayOf((port shr 8).toByte(), port.toByte())

    fun parseReverse(v: ByteArray): Pair<String, Int>? {
        if (v.size < 8 || (v[0].toInt() and 0xFF) != GattIds.ACCEPT || v[1].toInt() != 1) return null
        val host = (2..5).joinToString(".") { (v[it].toInt() and 0xFF).toString() }
        val port = ((v[6].toInt() and 0xFF) shl 8) or (v[7].toInt() and 0xFF)
        return if (port in 1..65535) host to port else null
    }
}
