package com.fnnas.tvremote

import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.X509Certificate
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLParameters
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

/**
 * fnOS 原生登录：不走 WebView，直接在 App 里说服务端的加密协议。
 *
 * 为什么必须这样：遥控要靠「面板 + FN Connect」，而 FN Connect 只放行带了
 * fnOS 会话的请求。会话就是 user.login 返回的 token，把 token 塞进
 * Cookie: fnos-token 发给 https://<fnid>.fnos.net/app/<appid>/ 即可。
 *
 * 协议（对着官方前端和实测反推，已用 Python 复刻验证）：
 *   wss://<host>/websocket?type=main
 *   → {"reqid":"a1","req":"util.crypto.getRSAPub"}  收 {pub:PEM, si}
 *   → 32 字节 ASCII key + 16 字节 iv
 *     payload = {"reqid":"a3","req":"user.login","user":..,"password":..,"si":si}
 *     aes = AES-256-CBC/PKCS7(payload)   rsa = RSA-PKCS1v15(key)
 *   → {"req":"encrypted","iv":b64,"rsa":b64,"aes":b64}
 *   收 {"result":"succ","token":..,"secret":..}
 *
 * WebSocket 帧自己实现：这个工程刻意不引 okhttp（本地 Gradle 缓存里没有，
 * 拉依赖要走墙），一次握手 + 文本帧就够用。
 */
data class FnSession(val token: String, val secret: String, val userName: String)

object FnAuth {
    private const val TAG = "FNRMOTE"

    /** 连自己家的 NAS，证书是自签也要能登；失败面仅限本 App 的出站连接。 */
    private val trustAll = object : X509TrustManager {
        override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
        override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }

    /**
     * @param host 域名（laomi999.fnos.net）或局域网地址
     * @param port 443（域名）或 5667（局域网直连）
     */
    suspend fun login(host: String, port: Int, user: String, password: String): FnSession =
        withContext(Dispatchers.IO) {
            val ws = Ws.connect(host, port, "/websocket?type=main", 12000)
            try {
                ws.sendText("""{"reqid":"a1","req":"util.crypto.getRSAPub"}""")
                var pub = ""
                var si = ""
                // 首帧可能是 welcome/通知，pub 只出现在带着它的那一帧里
                for (i in 0 until 6) {
                    val m = JSONObject(ws.readTextFor(8000))
                    if (m.optString("pub").isNotEmpty()) {
                        pub = m.optString("pub")
                        si = m.optString("si")
                        break
                    }
                }
                if (pub.isEmpty()) throw IllegalStateException("服务端没给公钥")

                val aesKey = randomAscii(32).toByteArray(Charsets.US_ASCII)
                val iv = ByteArray(16).also { SecureRandom().nextBytes(it) }
                val payload = JSONObject()
                    .put("reqid", "a3")
                    .put("req", "user.login")
                    .put("user", user)
                    .put("password", password)
                    .put("si", si)
                    .toString()

                val aes = Cipher.getInstance("AES/CBC/PKCS5Padding")
                aes.init(
                    Cipher.ENCRYPT_MODE,
                    SecretKeySpec(aesKey, "AES"),
                    IvParameterSpec(iv)
                )
                val encPayload = aes.doFinal(payload.toByteArray(Charsets.UTF_8))

                val rsa = Cipher.getInstance("RSA/ECB/PKCS1Padding")
                rsa.init(Cipher.ENCRYPT_MODE, pemToKey(pub))
                val encKey = rsa.doFinal(aesKey)

                val b64 = Base64.getEncoder()
                ws.sendText(
                    JSONObject()
                        .put("req", "encrypted")
                        .put("iv", b64.encodeToString(iv))
                        .put("rsa", b64.encodeToString(encKey))
                        .put("aes", b64.encodeToString(encPayload))
                        .toString()
                )

                repeat(4) {
                    val m = JSONObject(ws.readTextFor(12000))
                    when {
                        m.optString("result") == "fail" -> {
                            val errmsg = m.optString("errmsg")
                            val errno = m.optInt("errno")
                            throw IllegalStateException(
                                if (errmsg.isNotBlank()) errmsg
                                else "登录失败 errno=$errno"
                            )
                        }
                        m.optString("result") == "succ" && m.optString("token").isNotEmpty() ->
                            return@withContext FnSession(
                                token = m.optString("token"),
                                secret = m.optString("secret"),
                                userName = user
                            )
                    }
                }
                throw IllegalStateException("服务端没回登录结果")
            } finally {
                runCatching { ws.close() }
            }
        }

    private fun randomAscii(n: Int): String {
        val pool = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        val r = SecureRandom()
        return (1..n).map { pool[r.nextInt(pool.length)] }.joinToString("")
    }

    private fun pemToKey(pem: String) = run {
        val body = pem.replace("-----BEGIN PUBLIC KEY-----", "")
            .replace("-----END PUBLIC KEY-----", "")
            .replace("\n", "")
            .replace("\r", "")
            .trim()
        val der = Base64.getDecoder().decode(body)
        java.security.KeyFactory.getInstance("RSA")
            .generatePublic(java.security.spec.X509EncodedKeySpec(der))
    }

    /** 极简 WebSocket 客户端：握手 + 文本帧 + ping/pong，够一次登录用。 */
    private class Ws(
        private val sock: Socket,
        private val input: InputStream,
        private val output: OutputStream
    ) {
        private val rnd = SecureRandom()
        private val buf = ByteArray(65536)

        fun sendText(text: String) {
            val data = text.toByteArray(Charsets.UTF_8)
            val head = ArrayList<Byte>()
            head.add(0x81.toByte())               // FIN + text
            when {
                data.size < 126 -> head.add((0x80 or data.size).toByte())
                data.size < 65536 -> {
                    head.add((0x80 or 126).toByte())
                    head.add((data.size shr 8 and 0xff).toByte())
                    head.add((data.size and 0xff).toByte())
                }
                else -> {
                    head.add((0x80 or 127).toByte())
                    for (i in 7 downTo 0) head.add((data.size.toLong() shr (i * 8) and 0xff).toByte())
                }
            }
            val mask = ByteArray(4).also { rnd.nextBytes(it) }
            head.addAll(mask.toList())
            val masked = ByteArray(data.size) { i -> (data[i].toInt() xor mask[i % 4].toInt()).toByte() }
            output.write(head.toByteArray())
            output.write(masked)
            output.flush()
        }

        /**
         * 读到一条完整文本消息为止。服务端会在中间插 ping，必须回 pong，
         * 否则连接会被对端认为已死。
         */
        fun readTextFor(timeoutMs: Int): String {
            sock.soTimeout = timeoutMs
            val payload = java.io.ByteArrayOutputStream()
            var started = false
            while (true) {
                val b0 = input.read()
                if (b0 < 0) throw IllegalStateException("连接已断开")
                val b1 = input.read()
                if (b1 < 0) throw IllegalStateException("连接已断开")
                val fin = b0 and 0x80 != 0
                val opcode = b0 and 0x0f
                val masked = b1 and 0x80 != 0
                var len = (b1 and 0x7f).toLong()
                if (len == 126L) {
                    len = ((input.read() shl 8) or input.read()).toLong()
                } else if (len == 127L) {
                    len = 0
                    repeat(8) { len = (len shl 8) or input.read().toLong() }
                }
                val maskKey = if (masked) ByteArray(4).also { readFully(it) } else null
                val data = ByteArray(len.toInt())
                readFully(data)
                if (maskKey != null) {
                    for (i in data.indices) data[i] = (data[i].toInt() xor maskKey[i % 4].toInt()).toByte()
                }
                when (opcode) {
                    0x9 -> sendCtl(0xA, data)          // ping → pong
                    0xA -> Unit                        // pong，忽略
                    0x8 -> throw IllegalStateException("服务端关闭了连接")
                    0x1, 0x0 -> {
                        started = true
                        payload.write(data)
                        if (fin) return payload.toString("UTF-8")
                    }
                }
                if (!started && payload.size() > 4 * 1024 * 1024) throw IllegalStateException("响应过大")
            }
        }

        private fun sendCtl(opcode: Int, data: ByteArray) {
            val head = ArrayList<Byte>()
            head.add((0x80 or opcode).toByte())
            head.add((0x80 or data.size).toByte())
            val mask = ByteArray(4).also { rnd.nextBytes(it) }
            head.addAll(mask.toList())
            val masked = ByteArray(data.size) { i -> (data[i].toInt() xor mask[i % 4].toInt()).toByte() }
            output.write(head.toByteArray())
            output.write(masked)
            output.flush()
        }

        private fun readFully(dst: ByteArray) {
            var off = 0
            while (off < dst.size) {
                val n = input.read(dst, off, dst.size - off)
                if (n < 0) throw IllegalStateException("连接已断开")
                off += n
            }
        }

        fun close() {
            runCatching { sock.close() }
        }

        companion object {
            fun connect(host: String, port: Int, path: String, timeoutMs: Int): Ws {
                val ssl = SSLContext.getInstance("TLS").apply {
                    init(null, arrayOf<TrustManager>(trustAll), SecureRandom())
                }
                val raw = Socket()
                raw.connect(InetSocketAddress(host, port), timeoutMs)
                raw.soTimeout = timeoutMs
                val tls = ssl.socketFactory.createSocket(raw, host, port, true) as SSLSocket
                // 域名走 SNI；裸 IP 不设，否则握手直接失败
                if (!host.matches(Regex("^[0-9.]+$"))) {
                    tls.sslParameters = SSLParameters().apply { serverNames = listOf(javax.net.ssl.SNIHostName(host)) }
                }
                tls.startHandshake()
                val out = tls.outputStream
                val ins = tls.inputStream
                val key = ByteArray(16).also { SecureRandom().nextBytes(it) }
                val b64 = Base64.getEncoder()
                val req = buildString {
                    append("GET $path HTTP/1.1\r\n")
                    append("Host: $host\r\n")
                    append("Upgrade: websocket\r\n")
                    append("Connection: Upgrade\r\n")
                    append("Sec-WebSocket-Key: ${b64.encodeToString(key)}\r\n")
                    append("Sec-WebSocket-Version: 13\r\n")
                    append("User-Agent: fnTVRemote/1.0\r\n")
                    append("\r\n")
                }
                out.write(req.toByteArray(Charsets.US_ASCII))
                out.flush()

                // 读到空行结束的就是握手响应头，后面才是帧
                val sb = StringBuilder()
                while (true) {
                    val c = ins.read()
                    if (c < 0) throw IllegalStateException("握手被断开")
                    sb.append(c.toChar())
                    if (sb.endsWith("\r\n\r\n")) break
                    if (sb.length > 8192) throw IllegalStateException("握手响应过长")
                }
                val head = sb.toString()
                if (!head.startsWith("HTTP/1.1 101")) {
                    val first = head.lineSequence().firstOrNull().orEmpty()
                    throw IllegalStateException("握手失败：$first")
                }
                Log.d(TAG, "ws 握手完成 $host:$port")
                return Ws(tls, ins, out)
            }
        }
    }
}
