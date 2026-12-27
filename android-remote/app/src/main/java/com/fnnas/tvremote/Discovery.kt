package com.fnnas.tvremote

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.SocketTimeoutException

/**
 * token/ver/name 由代理的发现回包带回来：已配对的设备直接带 token；
 * 未配对设备不再带 token，只给 pairOpen=true，由用户输入 4 位配对码换 token。
 */
data class Found(
    val name: String,
    val ip: String,
    val port: Int,
    val token: String = "",
    val ver: String = "",
    val pairOpen: Boolean = false
)

/**
 * UDP 发现。
 *
 * 只用 255.255.255.255 广播不行：安卓 Wi-Fi 上这类广播经常被 AP/省电策略丢掉，
 * 网卡的 broadcast 字段也可能是空的。所以同时把本机每个 /24 段逐个地址点一遍
 * （最多 256 个包，代价很低），实测才稳定扫得到。
 */
object Discovery {
    const val PORT = 18691
    const val MAGIC = "fnos-tv-discover"
    private const val REPLY = "fnos-tv-here"

    suspend fun scan(timeoutMs: Long = 2500): List<Found> = withContext(Dispatchers.IO) {
        val hits = mutableListOf<Found>()
        runCatching {
            DatagramSocket().use { sock ->
                sock.broadcast = true
                sock.soTimeout = 600
                val payload = MAGIC.toByteArray()
                for (t in targets()) {
                    runCatching {
                        sock.send(DatagramPacket(payload, payload.size, t, PORT))
                    }
                }
                val deadline = System.currentTimeMillis() + timeoutMs
                while (System.currentTimeMillis() < deadline) {
                    try {
                        val buf = ByteArray(2048)
                        val pkt = DatagramPacket(buf, buf.size)
                        sock.receive(pkt)
                        val obj = runCatching {
                            org.json.JSONObject(String(pkt.data, 0, pkt.length))
                        }.getOrNull() ?: continue
                        if (obj.optString("magic") != REPLY) continue
                        val ip = obj.optString("ip").ifBlank { pkt.address.hostAddress }
                        val name = obj.optString("name")
                        val port = obj.optInt("port", 18690)
                        val token = obj.optString("token")
                        val ver = obj.optString("ver")
                        val pairOpen = obj.optBoolean("pair_open", false)
                        if (hits.none { it.ip == ip && it.port == port }) {
                            hits += Found(name, ip, port, token, ver, pairOpen)
                        }
                    } catch (_: SocketTimeoutException) {
                    }
                }
            }
        }
        hits.sortedBy { it.name }
    }

    /** 本机当前的局域网 IPv4，用来告诉用户「我现在在哪个网段」。 */
    fun localIpv4(): String {
        runCatching {
            for (nif in NetworkInterface.getNetworkInterfaces()) {
                if (!nif.isUp || nif.isLoopback || !lanInterface(nif)) continue
                for (ia in nif.interfaceAddresses) {
                    val a = ia.address
                    if (a is Inet4Address && !a.isLoopbackAddress && !a.isLinkLocalAddress) {
                        return a.hostAddress ?: ""
                    }
                }
            }
        }
        return ""
    }

    /** 只扫真正挂着局域网的网卡：蜂窝（rmnet/ccmni）、虚拟隧道一堆，扫了也是乱扫。 */
    private fun lanInterface(nif: NetworkInterface): Boolean {
        val n = nif.name.lowercase()
        return n.startsWith("wlan") || n.startsWith("eth") || n.startsWith("ap")
    }

    private fun targets(): List<InetAddress> {
        val out = mutableListOf<InetAddress>()
        runCatching { out += InetAddress.getByName("255.255.255.255") }
        runCatching {
            for (nif in NetworkInterface.getNetworkInterfaces()) {
                if (!nif.isUp || nif.isLoopback) continue
                for (ia in nif.interfaceAddresses) {
                    val a = ia.address
                    if (a !is Inet4Address || a.isLoopbackAddress) continue
                    ia.broadcast?.takeIf { it is Inet4Address }?.let {
                        if (out.none { o -> o.hostAddress == it.hostAddress }) out += it
                    }
                    val prefix = ia.networkPrefixLength.toInt()
                    if (prefix !in 8..30) continue
                    val ip = ((a.address[0].toLong() and 0xff) shl 24) or
                        ((a.address[1].toLong() and 0xff) shl 16) or
                        ((a.address[2].toLong() and 0xff) shl 8) or
                        (a.address[3].toLong() and 0xff)
                    val mask = (0xFFFFFFFFL shl (32 - prefix)) and 0xFFFFFFFFL
                    val net = ip and mask
                    val hostCount = minOf(1L shl (32 - prefix), 256L)
                    for (h in 1 until hostCount) {
                        val v = net + h
                        runCatching {
                            val addr = InetAddress.getByAddress(
                                byteArrayOf(
                                    ((v shr 24) and 0xff).toByte(),
                                    ((v shr 16) and 0xff).toByte(),
                                    ((v shr 8) and 0xff).toByte(),
                                    (v and 0xff).toByte()
                                )
                            )
                            if (out.none { o -> o.hostAddress == addr.hostAddress }) out += addr
                        }
                    }
                }
            }
        }
        return out
    }
}
