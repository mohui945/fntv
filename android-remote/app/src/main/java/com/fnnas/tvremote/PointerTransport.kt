package com.fnnas.tvremote

import android.content.Context
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject

/** 指针命令的统一结果。error 为空表示成功。 */
data class PointerReply(
    val ok: Boolean,
    val code: Int = 0,
    val error: String = "",
    val jo: JSONObject? = null
) {
    val stale: Boolean get() = error == "stale_session"
    val unauthorized: Boolean get() = error == "unauthorized"

    companion object {
        fun ok(jo: JSONObject? = null) = PointerReply(true, 200, "", jo)
        fun fail(error: String, code: Int = 0, jo: JSONObject? = null) =
            PointerReply(false, code, error, jo)
    }
}

/**
 * 指针会话的传输层：所有指针/文本命令共用一条串行通道。
 *
 * 高频移动先合并进待发缓冲（enqueueMove），由控制器 24ms 定时 flush；
 * 点击/文本等命令进来时先在同一把锁里 flush 待发移动，保证“先移到位再点”
 * 不会乱序。sid 由控制器生成，服务端以启动器为唯一权威，sid 失效时回
 * stale_session，控制器据此收起会话让用户重开。
 */
class PointerTransport(ctx: Context) {
    private val prefs = Prefs(ctx.applicationContext)
    private val netMutex = Mutex()
    private val bufLock = Any()
    private var pendingDx = 0
    private var pendingDy = 0
    private var seq = 0

    @Volatile private var conn: Conn? = null
    @Volatile private var token: String = ""
    @Volatile private var deviceToken: String = ""

    /** 从 Prefs 读当前连接参数（主界面在切换/启动前会先同步写入）。 */
    fun refresh() {
        val remote = prefs.mode == "remote"
        conn = Conn(
            remote = remote,
            host = prefs.lanHost.trim(),
            port = prefs.lanPort,
            appid = prefs.appid.trim(),
            fnid = prefs.fnid.trim()
        )
        token = if (remote) prefs.fnToken else prefs.token
        deviceToken = prefs.token
    }

    fun enqueueMove(dx: Int, dy: Int) {
        if (dx == 0 && dy == 0) return
        synchronized(bufLock) {
            pendingDx = (pendingDx + dx).coerceIn(-4000, 4000)
            pendingDy = (pendingDy + dy).coerceIn(-4000, 4000)
        }
    }

    fun clearPending() {
        synchronized(bufLock) {
            pendingDx = 0
            pendingDy = 0
        }
    }

    private fun takePending(): Pair<Int, Int> = synchronized(bufLock) {
        val out = Pair(pendingDx, pendingDy)
        pendingDx = 0
        pendingDy = 0
        out
    }

    /** 发送一批待发移动（没有待发移动时不发网络请求）。 */
    suspend fun flushMoves(sid: String): PointerReply = netMutex.withLock {
        flushPendingLocked(sid)
    }

    private suspend fun flushPendingLocked(sid: String): PointerReply {
        val (dx, dy) = takePending()
        if (dx == 0 && dy == 0) return PointerReply.ok()
        if (sid.isBlank()) return PointerReply.fail("no_session")
        val cx = dx.coerceIn(-1200, 1200)
        val cy = dy.coerceIn(-1200, 1200)
        val pts = JSONArray().put(JSONArray().put(cx).put(cy))
        seq++
        val jo = JSONObject()
            .put("t", "pointer_batch")
            .put("sid", sid)
            .put("seq", seq)
            .put("pts", pts)
        return sendJsonLocked(jo, 1500)
    }

    /** 点击/滚动/文本/按键：先冲掉积压移动，再按顺序发这一条。 */
    suspend fun command(sid: String, timeoutMs: Int = 2000, build: (JSONObject) -> Unit): PointerReply =
        netMutex.withLock {
            val flushed = flushPendingLocked(sid)
            if (!flushed.ok) return@withLock flushed
            val jo = JSONObject().put("sid", sid)
            build(jo)
            sendJsonLocked(jo, timeoutMs)
        }

    suspend fun click(sid: String, b: Int = 1, n: Int = 1): PointerReply =
        command(sid) { it.put("t", "click").put("b", b).put("n", n) }

    suspend fun scroll(sid: String, dy: Int): PointerReply =
        command(sid) { it.put("t", "scroll").put("dy", dy) }

    suspend fun button(sid: String, b: Int, down: Boolean): PointerReply =
        command(sid) { it.put("t", "button").put("b", b).put("action", if (down) "down" else "up") }

    suspend fun text(sid: String, s: String): PointerReply =
        command(sid, 9000) { it.put("t", "text").put("s", s) }

    suspend fun key(sid: String, k: String): PointerReply =
        command(sid) { it.put("t", "key").put("k", k) }

    suspend fun pointerFeedback(b: Int = 1): PointerReply = netMutex.withLock {
        sendJsonLocked(JSONObject().put("t", "pointer_feedback").put("b", b), 1200)
    }

    /**
     * 开启/心跳/关闭指针会话。
     * stop 时先丢弃待发移动，避免「已关闭后光标还飘一下」。
     */
    suspend fun pointerMode(v: String, op: String = "", sid: String = ""): PointerReply =
        netMutex.withLock {
            if (v == "off") clearPending()
            val jo = JSONObject().put("t", "pointer_mode").put("v", v)
            if (op.isNotBlank()) jo.put("op", op)
            if (sid.isNotBlank()) jo.put("sid", sid)
            sendJsonLocked(jo, 2500)
        }

    private suspend fun sendJsonLocked(jo: JSONObject, timeoutMs: Int): PointerReply {
        var c = conn
        if (c == null) {
            refresh()
            c = conn
        }
        c ?: return PointerReply.fail("no_target")
        if (!c.remote && c.host.isBlank()) return PointerReply.fail("no_host")
        if (c.remote && c.fnid.isBlank()) return PointerReply.fail("no_fnid")

        var reply = TvApi.postCmd(c, token, jo.toString(), deviceToken, timeoutMs)
        // 远程会话过期：静默续期一次再重发；局域网 401 交回界面提示重新配对
        if (c.remote && (reply.tokenInvalid || reply.code == 401 ||
                (reply.code == 403 && reply.body.contains("暂无权限")))) {
            val u = prefs.fnUser
            val p = prefs.fnPass
            val id = prefs.fnid.trim()
            if (u.isNotBlank() && p.isNotBlank() && id.isNotBlank()) {
                val fresh = runCatching { FnAuth.login("$id.fnos.net", 443, u, p) }.getOrNull()
                if (fresh != null) {
                    token = fresh.token
                    prefs.fnToken = fresh.token
                    reply = TvApi.postCmd(c, token, jo.toString(), deviceToken, timeoutMs)
                }
            }
        }
        if (reply.code == -1) {
            val timeout = reply.body.contains("SocketTimeout", ignoreCase = true) ||
                reply.body.contains("timeout", ignoreCase = true)
            return PointerReply.fail(
                if (timeout) "timeout" else "unreachable",
                code = -1
            )
        }
        if (reply.code in 401..403) {
            return PointerReply.fail("unauthorized", reply.code)
        }
        val obj = runCatching { JSONObject(reply.body) }.getOrNull()
        if (!reply.ok) {
            return PointerReply.fail(
                obj?.optString("error").orEmpty().ifBlank { "http_${reply.code}" },
                reply.code, obj
            )
        }
        if (obj == null) {
            return PointerReply.fail("bad_reply", reply.code)
        }
        val bodyOk = obj.optBoolean("ok", true)
        if (!bodyOk) {
            val err = obj.optString("error").orEmpty().ifBlank { "rejected" }
            return PointerReply.fail(err, reply.code, obj)
        }
        return PointerReply.ok(obj)
    }
}