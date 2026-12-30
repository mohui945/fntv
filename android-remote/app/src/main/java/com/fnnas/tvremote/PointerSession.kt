package com.fnnas.tvremote

import android.content.Context
import android.os.Handler
import android.os.Looper
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.UUID

/**
 * 一次指针会话（air 或 pad）的生命周期控制器。
 *
 * 职责：开启/心跳/关闭会话、24ms 合并发送移动、点击/文本等串行命令、
 * 传感器归零、sid 失效时通知界面收起。TV 端租约 8 秒，心跳 2 秒；
 * 手机退后台/被杀后最多 8 秒 TV 自动收箭头，不会留一个僵死光标。
 */
class PointerSession(
    ctx: Context,
    val mode: String,
    private val onLost: (String) -> Unit = {}
) {
    private val appCtx = ctx.applicationContext
    private val prefs = Prefs(appCtx)
    private val transport = PointerTransport(appCtx)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val lifecycleMutex = Mutex()

    private val sensor: AirMouseSensor? = if (mode == "air") {
        AirMouseSensor(
            appCtx,
            { dx, dy -> enqueueMove(dx, dy) },
            sensitivity = { prefs.airSensitivity }
        )
    } else null

    @Volatile private var active = false
    @Volatile var sid: String = ""
        private set
    private var sessionJob: Job? = null
    private var heartbeatFails = 0

    val isActive: Boolean get() = active
    val sensorAvailable: Boolean get() = mode != "air" || (sensor?.available ?: false)

    private fun enqueueMove(dx: Int, dy: Int) {
        if (!active) return
        // 触控板灵敏度由界面乘好再传进来；飞鼠传感器内部已是像素
        transport.enqueueMove(dx, dy)
    }

    /** 飞鼠传感器像素直接入队（不改灵敏度）；触控板移动入口见 [padMove]。 */
    fun airMove(dx: Int, dy: Int) {
        if (active) transport.enqueueMove(dx, dy)
    }

    fun padMove(dxPx: Int, dyPx: Int) {
        if (active) transport.enqueueMove(dxPx, dyPx)
    }

    suspend fun start(): PointerReply = lifecycleMutex.withLock {
        if (active) return@withLock PointerReply.ok()
        transport.refresh()
        val fresh = UUID.randomUUID().toString().replace("-", "").take(16)
        sid = fresh
        val r = transport.pointerMode(mode, "start", fresh)
        if (!r.ok) {
            sid = ""
            return@withLock r
        }
        val assigned = r.jo?.optString("sid").orEmpty()
        if (assigned.isNotBlank()) sid = assigned
        if (mode == "air") {
            val s = sensor
            if (s == null || !s.start()) {
                // 没有陀螺仪：立刻关掉服务端会话，别让 TV 留一个不能动的箭头
                transport.pointerMode("off", "stop", sid)
                sid = ""
                return@withLock PointerReply.fail("no_gyro")
            }
        }
        active = true
        heartbeatFails = 0
        startJobs()
        PointerReply.ok(r.jo)
    }

    private fun startJobs() {
        sessionJob?.cancel()
        sessionJob = scope.launch {
            launch {
                while (isActive && active) {
                    delay(24)
                    if (!active) break
                    val cur = sid
                    if (cur.isBlank()) continue
                    val r = transport.flushMoves(cur)
                    if (!r.ok && r.stale) {
                        handleLost("stale")
                        break
                    }
                }
            }
            launch {
                while (isActive && active) {
                    delay(2000)
                    if (!active) break
                    val r = transport.pointerMode(mode, "heartbeat", sid)
                    if (r.ok) {
                        heartbeatFails = 0
                        val assigned = r.jo?.optString("sid").orEmpty()
                        if (assigned.isNotBlank()) sid = assigned
                    } else if (r.stale) {
                        handleLost("stale")
                        break
                    } else {
                        heartbeatFails++
                        // 偶发丢包给两次机会；连续 3 次（约 6 秒）仍失败则收会话
                        if (heartbeatFails >= 3) {
                            handleLost("timeout")
                            break
                        }
                    }
                }
            }
        }
    }

    private fun handleLost(reason: String) {
        if (!active) return
        active = false
        sensor?.stop()
        transport.clearPending()
        sessionJob?.cancel()
        heartbeatFails = 0
        mainHandler.post { onLost(reason) }
    }

    suspend fun stop(): PointerReply {
        var wasActive = false
        var curSid = ""
        lifecycleMutex.withLock {
            wasActive = active
            curSid = sid
            active = false
            sensor?.stop()
            sessionJob?.cancel()
            sessionJob = null
            transport.clearPending()
            heartbeatFails = 0
            sid = ""
        }
        if (!wasActive && curSid.isBlank()) return PointerReply.ok()
        return transport.pointerMode("off", "stop", curSid)
    }

    fun stopAsync() {
        scope.launch {
            runCatching { stop() }
        }
    }

    /** 界面销毁/退后台关键路径：最多等 900ms 把 stop 发出去，超时交给租约兜底。 */
    fun stopBlocking() {
        val done = java.util.concurrent.CountDownLatch(1)
        scope.launch {
            runCatching { stop() }
            done.countDown()
        }
        runCatching { done.await(900, java.util.concurrent.TimeUnit.MILLISECONDS) }
    }

    fun shutdown() {
        // 给 stop 留出发送窗口再取消 scope；进程被直接杀掉时由 8 秒租约兜底
        scope.launch {
            runCatching { stop() }
            scope.cancel()
        }
    }

    private fun checkLost(r: PointerReply): PointerReply {
        if (r.stale) handleLost("stale")
        return r
    }

    suspend fun click(b: Int = 1, n: Int = 1): PointerReply {
        if (!active) return PointerReply.fail("inactive")
        val r = transport.click(sid, b, n)
        if (r.ok) scope.launch { runCatching { transport.pointerFeedback(b) } }
        return checkLost(r)
    }

    suspend fun scroll(dy: Int): PointerReply {
        if (!active) return PointerReply.fail("inactive")
        return checkLost(transport.scroll(sid, dy))
    }

    suspend fun button(b: Int, down: Boolean): PointerReply {
        if (!active) return PointerReply.fail("inactive")
        return checkLost(transport.button(sid, b, down))
    }

    suspend fun key(k: String): PointerReply {
        if (!active) return PointerReply.fail("inactive")
        return checkLost(transport.key(sid, k))
    }

    /**
     * 文本按 48 字分片：服务端单条上限 512，但中文靠临时 keymap 逐字注入，
     * 真机 30ms 会丢字/错字，服务端按 90ms/字预留延迟（实测约 50ms/字），
     * 分片保证每条在 9s 超时内完成且不乱序。
     */
    suspend fun text(s: String): PointerReply {
        if (!active) return PointerReply.fail("inactive")
        if (s.isEmpty()) return PointerReply.ok()
        var last = PointerReply.ok()
        for (chunk in s.chunked(48)) {
            val r = transport.text(sid, chunk)
            if (!r.ok) return checkLost(r)
            last = r
        }
        return last
    }

    /** 长按飞鼠键：传感器零点重置 + TV 箭头点一下反馈。 */
    fun resetZero() {
        if (!active) return
        sensor?.resetZero()
        scope.launch { runCatching { transport.pointerFeedback(1) } }
    }
}