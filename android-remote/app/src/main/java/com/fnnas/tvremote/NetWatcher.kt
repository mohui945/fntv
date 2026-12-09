package com.fnnas.tvremote

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities

/**
 * 网络变化监听。
 *
 * 只认「网络真的换了」这一件事：
 * - 新的 network handle 出现（换 AP、开 Wi-Fi、4G→Wi-Fi）
 * - 原 network 掉线
 * - 同一张网第一次变成 VALIDATED（刚拿到 IP、还没通网时不算变化）
 *
 * 不认 onCapabilitiesChanged 的其余抖动。这个回调在 vivo 上会因为加密方式、频段、
 * 带宽估计之类的原因频繁触发，早先拿它当触发器，表现就是界面反复重扫、反复切回局域网，
 * 看着像在轮询。只做通知，不做决策，切不切局域网由界面层按扫描结果判断。
 */
class NetWatcher(ctx: Context, private val onChanged: () -> Unit) {
    private val cm = ctx.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    private var registered = false
    private var lastNetId: String? = null
    private var validated = false

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            val id = network.toString()
            if (id != lastNetId) {
                lastNetId = id
                validated = false
                onChanged()
            }
        }

        override fun onLost(network: Network) {
            if (network.toString() == lastNetId) {
                lastNetId = null
                validated = false
                onChanged()
            }
        }

        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            val id = network.toString()
            if (id != lastNetId) {
                // 新网络先记下来，等 VALIDATED 再报一次，避免「连上但没通网」就扫。
                lastNetId = id
                validated = false
            }
            val nowValidated = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
            if (nowValidated && !validated) {
                validated = true
                onChanged()
            } else if (!nowValidated) {
                validated = false
            }
        }
    }

    fun start() {
        if (registered) return
        runCatching {
            cm.registerDefaultNetworkCallback(callback)
            registered = true
        }
    }

    fun stop() {
        if (!registered) return
        runCatching { cm.unregisterNetworkCallback(callback) }
        registered = false
    }
}
