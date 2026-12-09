package com.fnnas.tvremote

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL

/**
 * 一个连接目标：要么局域网直连代理 18690，要么走 FN Connect。
 *
 * 远程不是应用子域，而是根域 + 路径：
 *   https://<fnid>.fnos.net/app/<appid>/...
 *
 * 踩过的坑：应用子域 <appid>.<fnid>.fnos.net 是端口式注册，trim-connect 一律
 * 403；把应用在 SAC 里改成 socket 网关（/app/<appid> + unix socket）后，
 * 根域路径式立刻通，且只需要一个 Cookie: fnos-token=<登录 token>。
 */
data class Conn(
    val remote: Boolean,
    val host: String,
    val port: Int,
    val appid: String,
    val fnid: String
) {
    val base: String
        get() = if (remote) "https://$fnid.fnos.net/app/$appid" else "http://$host:$port"

    val label: String
        get() = if (remote) "FN Connect $fnid" else "$host:$port"
}

data class Reply(val code: Int, val body: String) {
    val text: String get() = "HTTP $code $body"
    val ok: Boolean get() = code in 200..299
}

object TvApi {
    const val TAG_NO_COOKIE = "FN_NO_COOKIE"

    private fun request(
        url: String,
        method: String,
        body: String?,
        headers: Map<String, String>,
        connectTimeout: Int,
        readTimeout: Int
    ): Reply = runCatching {
        val conn = URL(url).openConnection() as HttpURLConnection
        conn.requestMethod = method
        conn.connectTimeout = connectTimeout
        conn.readTimeout = readTimeout
        headers.forEach { (k, v) -> conn.setRequestProperty(k, v) }
        if (body != null) {
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.outputStream.use { it.write(body.toByteArray()) }
        }
        val code = conn.responseCode
        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
        val text = stream?.bufferedReader()?.use { it.readText() } ?: ""
        Reply(code, text.take(600))
    }.getOrElse { Reply(-1, it.javaClass.simpleName + ": " + (it.message ?: "")) }

    /** 发一条遥控命令，返回可直接显示给用户的结果串。 */
    suspend fun send(conn: Conn, token: String, json: String): String = withContext(Dispatchers.IO) {
        if (!conn.remote && conn.host.isBlank()) return@withContext "先扫描或填地址"
        if (conn.remote && conn.fnid.isBlank()) return@withContext "先填 FNID"
        val url = if (conn.remote) conn.base + "/api/remote/cmd" else conn.base + "/cmd"
        val headers = mutableMapOf<String, String>()
        if (conn.remote) {
            if (token.isBlank()) return@withContext TAG_NO_COOKIE
            headers["Cookie"] = "fnos-token=" + token.trim()
        } else if (token.isNotBlank()) {
            headers["X-Tv-Token"] = token.trim()
        }
        val timeout = if (conn.remote) 8000 else 2500
        val reply = request(url, "POST", json, headers, timeout, timeout)
        when {
            reply.code == 401 || reply.body.contains("invalid token") -> TAG_NO_COOKIE
            reply.code == 403 && reply.body.contains("暂无权限") -> TAG_NO_COOKIE
            else -> reply.text
        }
    }

    /**
     * 语音：手机录的 WAV 直接 POST 给 TV 代理。
     *
     * 识别和执行都在电视那边（voice_input.py + launcher），手机只负责录音和
     * 上传，不装识别模型——那样包体要涨几十兆，而且手机算力也没电视稳。
     */
    suspend fun sendVoice(conn: Conn, token: String, wav: ByteArray): String =
        withContext(Dispatchers.IO) {
            if (!conn.remote && conn.host.isBlank()) return@withContext "先扫描或填地址"
            if (conn.remote && conn.fnid.isBlank()) return@withContext "先填 FNID"
            val url = if (conn.remote) conn.base + "/api/remote/voice" else conn.base + "/voice"
            val headers = mutableMapOf("Content-Type" to "audio/wav")
            if (conn.remote) {
                if (token.isBlank()) return@withContext TAG_NO_COOKIE
                headers["Cookie"] = "fnos-token=" + token.trim()
            } else if (token.isNotBlank()) {
                headers["X-Tv-Token"] = token.trim()
            }
            val reply = runCatching {
                val c = URL(url).openConnection() as HttpURLConnection
                c.requestMethod = "POST"
                c.connectTimeout = 6000
                // 电视侧要跑 VAD + vosk，中文短句实测 1~3 秒，给足 30 秒
                c.readTimeout = 30000
                headers.forEach { (k, v) -> c.setRequestProperty(k, v) }
                c.doOutput = true
                c.setFixedLengthStreamingMode(wav.size)
                c.outputStream.use { it.write(wav) }
                val code = c.responseCode
                val stream = if (code in 200..299) c.inputStream else c.errorStream
                Reply(code, stream?.bufferedReader()?.use { it.readText() } ?: "")
            }.getOrElse { Reply(-1, it.javaClass.simpleName + ": " + (it.message ?: "")) }

            when {
                reply.code == 401 || reply.body.contains("invalid token") -> TAG_NO_COOKIE
                !reply.ok -> reply.text
                else -> reply.body
            }
        }

    /**
     * 悄悄发一条通知类命令（语音开始 / 录完 / 取消）。
     *
     * 这类消息的意义只是让电视早点有反应——手指一按，屏幕上立刻出现
     * 「聆听中」。它失败了也不影响后面真正上传音频，所以超时给得很短、
     * 所有异常都吞掉，绝不把状态行刷成错误。
     */
    suspend fun notifyQuiet(conn: Conn, token: String, json: String) {
        withContext(Dispatchers.IO) {
            runCatching {
                if (!conn.remote && conn.host.isBlank()) return@runCatching
                if (conn.remote && (conn.fnid.isBlank() || token.isBlank())) return@runCatching
                val url = if (conn.remote) conn.base + "/api/remote/cmd" else conn.base + "/cmd"
                val c = URL(url).openConnection() as HttpURLConnection
                c.requestMethod = "POST"
                // 远程要过公网，1.5 秒经常不够；本地 1 秒都嫌多
                c.connectTimeout = if (conn.remote) 4000 else 1200
                c.readTimeout = if (conn.remote) 4000 else 1200
                c.setRequestProperty("Content-Type", "application/json")
                if (conn.remote) {
                    c.setRequestProperty("Cookie", "fnos-token=" + token.trim())
                } else if (token.isNotBlank()) {
                    c.setRequestProperty("X-Tv-Token", token.trim())
                }
                c.doOutput = true
                c.outputStream.use { it.write(json.toByteArray()) }
                c.responseCode
                c.disconnect()
            }
        }
    }

    /**
     * 远程可达性检测：GET 面板 /api/status。
     * 200 → 会话有效；401/invalid token → 需要登录；403 → 应用没走网关。
     */
    suspend fun probeRemote(fnid: String, appid: String, token: String): Reply =
        withContext(Dispatchers.IO) {
            if (fnid.isBlank()) return@withContext Reply(-1, "先填 FNID")
            val base = "https://$fnid.fnos.net/app/$appid"
            val headers = if (token.isNotBlank()) mapOf("Cookie" to "fnos-token=" + token.trim())
            else emptyMap()
            request(base + "/api/status", "GET", null, headers, 8000, 8000)
        }
}
