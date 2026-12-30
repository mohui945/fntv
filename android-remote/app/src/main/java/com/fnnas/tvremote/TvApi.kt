package com.fnnas.tvremote

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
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

    /** FN Connect 网关对失效的 fnos-token 会回 HTTP 200 + 纯文本 invalid token。 */
    val tokenInvalid: Boolean get() = body.contains("invalid token")

    /** 面板自己的 401：需要面板密码，不是 fnOS 会话过期（别反复静默重登）。 */
    val panelLocked: Boolean
        get() = body.contains("\"auth_required\"") || body.contains("需要面板密码")

    /** 远程遥控会话是否可用：通过 fnOS 网关且面板没要求额外密码。 */
    val gatewaySessionOk: Boolean
        get() = code == 200 && !tokenInvalid && !panelLocked
}

data class PairResult(
    val ok: Boolean,
    val token: String = "",
    val name: String = "",
    val port: Int = 18690,
    val version: String = "",
    val error: String = ""
)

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

    /**
     * 低频/高頻指针命令共用的原始请求入口：保留 HTTP 状态码与原文，
     * 让 PointerTransport 能区分超时、令牌过期、stale_session 并自行续期重试。
     */
    suspend fun postCmd(
        conn: Conn,
        token: String,
        json: String,
        deviceToken: String = "",
        timeoutMs: Int = 1800
    ): Reply = withContext(Dispatchers.IO) {
        if (!conn.remote && conn.host.isBlank()) return@withContext Reply(-1, "no_host")
        if (conn.remote && conn.fnid.isBlank()) return@withContext Reply(-1, "no_fnid")
        val url = if (conn.remote) conn.base + "/api/remote/cmd" else conn.base + "/cmd"
        val headers = mutableMapOf<String, String>()
        if (conn.remote) {
            if (token.isBlank()) return@withContext Reply(401, "FN_NO_COOKIE")
            headers["Cookie"] = "fnos-token=" + token.trim()
            val dt = deviceToken.trim().ifBlank { token.trim() }
            if (dt.isNotBlank()) headers["X-Tv-Token"] = dt
        } else if (token.isNotBlank()) {
            headers["X-Tv-Token"] = token.trim()
        }
        request(url, "POST", json, headers, timeoutMs, timeoutMs)
    }

    /** 发一条遥控命令，返回可直接显示给用户的结果串。 */
    suspend fun send(conn: Conn, token: String, json: String, deviceToken: String = ""): String = withContext(Dispatchers.IO) {
        if (!conn.remote && conn.host.isBlank()) return@withContext "先扫描或填地址"
        if (conn.remote && conn.fnid.isBlank()) return@withContext "先填 FNID"
        val url = if (conn.remote) conn.base + "/api/remote/cmd" else conn.base + "/cmd"
        val headers = mutableMapOf<String, String>()
        if (conn.remote) {
            if (token.isBlank()) return@withContext TAG_NO_COOKIE
            headers["Cookie"] = "fnos-token=" + token.trim()
            // 面板据此识别是哪台遥控器（显示开关/应用权限/可用时段都按设备生效）
            val dt = deviceToken.trim().ifBlank { token.trim() }
            if (dt.isNotBlank()) headers["X-Tv-Token"] = dt
        } else if (token.isNotBlank()) {
            headers["X-Tv-Token"] = token.trim()
        }
        val timeout = if (conn.remote) 8000 else 2500
        val reply = request(url, "POST", json, headers, timeout, timeout)
        when {
            reply.tokenInvalid -> TAG_NO_COOKIE
            reply.code == 401 && !reply.panelLocked -> TAG_NO_COOKIE
            reply.code == 403 && reply.body.contains("暂无权限") -> TAG_NO_COOKIE
            else -> reply.text
        }
    }

    /**
     * 局域网配对：把面板显示的 4 位配对码交给电视代理 POST /pair，
     * 校验通过才换回长期 token。发现回包不再携带未配对设备的 token。
     */
    suspend fun pair(host: String, port: Int, code: String): PairResult =
        withContext(Dispatchers.IO) {
            if (host.isBlank()) return@withContext PairResult(false, error = "先扫描设备")
            val payload = JSONObject().put("code", code.trim()).toString()
            val r = request("http://$host:$port/pair", "POST", payload,
                emptyMap(), 4000, 4000)
            val jo = runCatching { JSONObject(r.body) }.getOrNull()
            if (!r.ok || jo?.optBoolean("ok") != true) {
                val err = jo?.optString("error").orEmpty()
                val msg = when (err) {
                    "bad_code" -> "配对码不对"
                    "pair_closed" -> "配对窗口已关闭，请在电视面板重新打开"
                    "too_many_attempts" -> "尝试次数太多，请稍后再试"
                    "pair_rate_limited" -> "尝试次数太多，请稍后再试"
                    "not_found" -> "电视版本较旧，请先升级面板"
                    else -> if (err.isNotBlank()) err else r.text
                }
                return@withContext PairResult(false, error = msg)
            }
            val token = jo.optString("token")
            if (token.isBlank()) return@withContext PairResult(false, error = "设备没有返回令牌")
            PairResult(
                ok = true,
                token = token,
                name = jo.optString("name"),
                port = jo.optInt("port", port),
                version = jo.optString("version")
            )
        }

    /**
     * 语音：手机录的 WAV 直接 POST 给 TV 代理。
     *
     * 识别和执行都在电视那边（voice_input.py + launcher），手机只负责录音和
     * 上传，不装识别模型——那样包体要涨几十兆，而且手机算力也没电视稳。
     */
    suspend fun sendVoice(conn: Conn, token: String, wav: ByteArray, deviceToken: String = ""): String =
        withContext(Dispatchers.IO) {
            if (!conn.remote && conn.host.isBlank()) return@withContext "先扫描或填地址"
            if (conn.remote && conn.fnid.isBlank()) return@withContext "先填 FNID"
            val url = if (conn.remote) conn.base + "/api/remote/voice" else conn.base + "/voice"
            val headers = mutableMapOf("Content-Type" to "audio/wav")
            if (conn.remote) {
                if (token.isBlank()) return@withContext TAG_NO_COOKIE
                headers["Cookie"] = "fnos-token=" + token.trim()
                val dt = deviceToken.trim().ifBlank { token.trim() }
                if (dt.isNotBlank()) headers["X-Tv-Token"] = dt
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
                reply.tokenInvalid -> TAG_NO_COOKIE
                reply.code == 401 && !reply.panelLocked -> TAG_NO_COOKIE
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
    suspend fun notifyQuiet(conn: Conn, token: String, json: String, deviceToken: String = "") {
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
                    val dt = deviceToken.trim().ifBlank { token.trim() }
                    if (dt.isNotBlank()) c.setRequestProperty("X-Tv-Token", dt)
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
     * 远程可达性检测：GET /api/remote/ping。
     *
     * 不能拿 /api/status 当探测口：2026-12-11 起面板恒有密码，
     * 网关层的 fnos-token 只能证明 FN Connect 会话有效，/api/status 仍然
     * 401「需要面板密码」，手机端之前会把这条 401 当成 token 过期，静默重登
     * 后再探、再 401，界面就一直停在「检测中…」。
     * /api/remote/ping 是给手机遥控准备的转发口，服务端只对网关会话
     * 放行这三条 remote 接口；返回 200 就说明整条会话链路可用。
     */
    suspend fun probeRemote(fnid: String, appid: String, token: String): Reply =
        withContext(Dispatchers.IO) {
            if (fnid.isBlank()) return@withContext Reply(-1, "先填 FNID")
            val base = "https://$fnid.fnos.net/app/$appid"
            val headers = if (token.isNotBlank()) mapOf("Cookie" to "fnos-token=" + token.trim())
            else emptyMap()
            request(base + "/api/remote/ping", "GET", null, headers, 8000, 8000)
        }
}
