package com.fnnas.tvremote

import android.os.Bundle
import android.view.Gravity
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.math.hypot
import kotlin.math.roundToInt

/**
 * 触控板独立窗口：进入即开启 pad 指针会话（TV 出现自绘箭头），退出即关闭，
 * 不回飞鼠。中部大触控区支持单指移动/轻点左键/双指轻点右键/双指滚动，
 * 底部标准 EditText 借手机输入法直接往 TV 打字。
 */
class TouchpadActivity : ComponentActivity() {
    private lateinit var session: PointerSession
    private val statusState = mutableStateOf("连接中…")
    private val connectedState = mutableStateOf(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        session = PointerSession(applicationContext, "pad") { reason ->
            connectedState.value = false
            statusState.value = when (reason) {
                "stale" -> "会话已失效，点此重连"
                else -> "连接断开，点此重连"
            }
        }
        val prefs = Prefs(applicationContext)
        applyRemoteTheme(prefs.theme)
        setContent {
            ProvideRemoteFontScale(prefs.textSize) {
                TouchpadScreen(
                    session = session,
                    status = statusState,
                    connected = connectedState,
                    onRetry = { retrySession() },
                    onExit = { exitTouchpad() }
                )
            }
        }
    }

    override fun onStart() {
        super.onStart()
        startSession()
    }

    override fun onStop() {
        super.onStop()
        session.stopAsync()
        connectedState.value = false
    }

    override fun onDestroy() {
        session.shutdown()
        super.onDestroy()
    }

    private fun startSession() {
        if (session.isActive) return
        statusState.value = "连接中…"
        lifecycleScope.launch {
            val r = session.start()
            if (!lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) {
                session.stopAsync()
                return@launch
            }
            if (r.ok) {
                connectedState.value = true
                statusState.value = "触控板已开启"
            } else {
                connectedState.value = false
                statusState.value = friendlyError(r.error)
            }
        }
    }

    private fun retrySession() {
        statusState.value = "连接中…"
        lifecycleScope.launch {
            runCatching { session.stop() }
            startSession()
        }
    }

    private fun exitTouchpad() {
        session.stopBlocking()
        connectedState.value = false
        finish()
    }

    private fun friendlyError(err: String): String = when (err) {
        "stale_session" -> "会话已失效，点此重连"
        "pointer_unavailable", "unknown_type", "bad_pointer_mode" -> "电视端需升级"
        "unauthorized" -> "令牌已失效，请回首页重连"
        "no_host" -> "未设置电视地址"
        "no_fnid" -> "未填 FNID"
        "timeout", "unreachable" -> "未连接电视"
        else -> "未连接电视"
    }
}

/** 记录上一次单指轻点，用于判断双击左键。 */
private class SingleTapTracker {
    var lastUpAt = 0L
    var lastDownPos: Offset? = null
}

@Composable
private fun TouchpadScreen(
    session: PointerSession,
    status: androidx.compose.runtime.MutableState<String>,
    connected: androidx.compose.runtime.MutableState<Boolean>,
    onRetry: () -> Unit,
    onExit: () -> Unit
) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val prefs = remember { Prefs(ctx) }
    val scope = rememberCoroutineScope()
    val scrollStep = with(LocalDensity.current) { 30.dp.toPx() }
    var sensitivity by remember { mutableStateOf(prefs.padSensitivity) }
    var dragging by remember { mutableStateOf(false) }
    val tapTracker = remember { SingleTapTracker() }
    val doubleTapSlop = with(LocalDensity.current) { 48.dp.toPx() }

    BackHandler { onExit() }

    Column(
        Modifier
            .fillMaxSize()
            .background(Bg)
            .systemBarsPadding()
            .padding(horizontal = 14.dp, vertical = 10.dp)
    ) {
        // 顶栏
        Row(
            Modifier.fillMaxWidth().height(44.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(
                Modifier
                    .height(40.dp)
                    .clickable { exitTouchpadFromComposable(session, onExit) }
                    .padding(horizontal = 4.dp),
                contentAlignment = Alignment.CenterStart
            ) {
                Text("‹ 返回", color = InkDim, fontSize = 14.sp)
            }
            Spacer(Modifier.width(8.dp))
            Text("触控板", color = Ink, fontSize = 19.sp, fontWeight = FontWeight.Medium)
            Spacer(Modifier.weight(1f))
            Row(
                Modifier
                    .clickable(enabled = !connected.value) { onRetry() }
                    .padding(horizontal = 4.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Box(
                    Modifier
                        .width(8.dp)
                        .height(8.dp)
                        .background(if (connected.value) Rec else InkDim, CircleShape)
                )
                Spacer(Modifier.width(6.dp))
                Text(status.value, color = if (connected.value) Ink else InkDim, fontSize = 12.sp)
            }
        }

        Spacer(Modifier.height(8.dp))

        // 大触控区：单指移动/双击左键/长按右键、双指滚动/轻点
        Box(
            Modifier
                .weight(1f)
                .fillMaxWidth()
                .background(Surface, RoundedCornerShape(20.dp))
                .border(1.dp, Line, RoundedCornerShape(20.dp))
                .pointerInput(sensitivity) {
                    val tapSlop = 26f
                    val longPressMs = 450L
                    val doubleTapMs = 380L
                    awaitEachGesture {
                        var downAt = 0L
                        var downTime = 0L
                        var totalMove = 0f
                        var maxPointers = 0
                        var lastSingle: Offset? = null
                        var lastTwoCenter: Offset? = null
                        var scrollAcc = 0f
                        var downPos: Offset? = null
                        var longPressFired = false
                        while (true) {
                            val now = android.os.SystemClock.uptimeMillis()
                            val elapsed = if (downTime != 0L) now - downTime else 0L
                            val waitingLong = downTime != 0L && !longPressFired &&
                                maxPointers == 1 && totalMove < tapSlop && elapsed < longPressMs
                            val ev = if (waitingLong) {
                                withTimeoutOrNull(longPressMs - elapsed) { awaitPointerEvent() }
                            } else {
                                awaitPointerEvent()
                            }
                            if (ev == null) {
                                // 单指长按到阈值且没怎么移动：触发右键一次
                                if (downTime != 0L && !longPressFired &&
                                    maxPointers == 1 && totalMove < tapSlop) {
                                    longPressFired = true
                                    scope.launch { session.click(3, 1) }
                                }
                                continue
                            }
                            val pressed = ev.changes.filter { it.pressed }
                            if (downTime == 0L && ev.type == PointerEventType.Press && pressed.isNotEmpty()) {
                                downAt = now
                                downTime = now
                                downPos = pressed.first().position
                                totalMove = 0f
                                maxPointers = 1
                                lastSingle = null
                                lastTwoCenter = null
                                scrollAcc = 0f
                                longPressFired = false
                            }
                            if (pressed.isEmpty()) {
                                val dur = now - downAt
                                if (downTime != 0L && !longPressFired && totalMove < tapSlop && dur < longPressMs) {
                                    if (maxPointers >= 2) {
                                        if (dur < 340) scope.launch { session.click(3, 1) }
                                    } else {
                                        // 单指双击 = 左键；单击不触发，等第二下
                                        val prevPos = tapTracker.lastDownPos
                                        val p = downPos
                                        val near = p != null && prevPos != null &&
                                            hypot((p.x - prevPos.x).toDouble(), (p.y - prevPos.y).toDouble()) <= doubleTapSlop
                                        if (now - tapTracker.lastUpAt in 1..doubleTapMs && near) {
                                            tapTracker.lastUpAt = 0L
                                            tapTracker.lastDownPos = null
                                            scope.launch { session.click(1, 1) }
                                        } else {
                                            tapTracker.lastUpAt = now
                                            tapTracker.lastDownPos = p
                                        }
                                    }
                                }
                                downTime = 0L
                                downPos = null
                                lastSingle = null
                                lastTwoCenter = null
                                maxPointers = 0
                                longPressFired = false
                                break
                            }
                            if (pressed.size > maxPointers) maxPointers = pressed.size
                            if (pressed.size == 1) {
                                val ch = pressed[0]
                                if (longPressFired) {
                                    ch.consume()
                                    continue
                                }
                                val pos = ch.position
                                val prev = lastSingle
                                if (prev != null) {
                                    val d = pos - prev
                                    val dist = hypot(d.x.toDouble(), d.y.toDouble()).toFloat()
                                    if (dist > 0f) {
                                        totalMove += dist
                                        val sx = (d.x * sensitivity).roundToInt()
                                        val sy = (d.y * sensitivity).roundToInt()
                                        if (sx != 0 || sy != 0) session.padMove(sx, sy)
                                    }
                                }
                                lastSingle = pos
                                lastTwoCenter = null
                                ch.consume()
                            } else if (pressed.size >= 2) {
                                val c1 = pressed[0].position
                                val c2 = pressed[1].position
                                val center = Offset((c1.x + c2.x) / 2f, (c1.y + c2.y) / 2f)
                                val prev = lastTwoCenter
                                if (prev != null) {
                                    val d = center - prev
                                    val dist = hypot(d.x.toDouble(), d.y.toDouble()).toFloat()
                                    totalMove += dist
                                    scrollAcc += d.y
                                    val notches = (scrollAcc / scrollStep).toInt()
                                    if (notches != 0) {
                                        scrollAcc -= notches * scrollStep
                                        // 手指下滑 = 内容上滚 = 滚轮向上（TV dy 为负）
                                        val tvDy = (-notches).coerceIn(-5, 5)
                                        if (tvDy != 0) {
                                            scope.launch { session.scroll(tvDy) }
                                        }
                                    }
                                    pressed.forEach { it.consume() }
                                }
                                lastTwoCenter = center
                                lastSingle = null
                            }
                        }
                    }
                },
            contentAlignment = Alignment.Center
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text("滑动移动光标", color = InkDim, fontSize = 14.sp)
                Spacer(Modifier.height(6.dp))
                Text(
                    "单指双击 = 左键　单指长按 = 右键\n双指轻点 = 右键　双指上下滑动 = 滚轮",
                    color = InkDim.copy(alpha = 0.75f),
                    fontSize = 11.sp,
                    lineHeight = 17.sp,
                    textAlign = androidx.compose.ui.text.style.TextAlign.Center
                )
            }
        }

        Spacer(Modifier.height(10.dp))

        // 三个按键：左键 / 右键 / 按住拖拽
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            ModePill("左键", Modifier.weight(1f)) {
                val wasDragging = dragging
                dragging = false
                scope.launch {
                    if (wasDragging) session.button(1, false)
                    session.click(1, 1)
                }
            }
            ModePill("右键", Modifier.weight(1f)) {
                val wasDragging = dragging
                dragging = false
                scope.launch {
                    if (wasDragging) session.button(1, false)
                    session.click(3, 1)
                }
            }
            ModePill(
                if (dragging) "松开" else "按住",
                Modifier.weight(1f),
                active = dragging,
                activeColor = Rec
            ) {
                if (dragging) {
                    dragging = false
                    scope.launch { session.button(1, false) }
                } else {
                    dragging = true
                    scope.launch { session.button(1, true) }
                }
            }
        }

        Spacer(Modifier.height(8.dp))

        // 灵敏度三档（只影响触控板移动）
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text("灵敏度", color = InkDim, fontSize = 11.sp)
            Spacer(Modifier.width(8.dp))
            listOf(0.6f to "慢", 1.0f to "标准", 1.6f to "快").forEach { (v, label) ->
                val selected = kotlin.math.abs(sensitivity - v) < 0.01f
                Box(
                    Modifier
                        .padding(end = 8.dp)
                        .height(30.dp)
                        .background(
                            if (selected) SurfaceActive else Surface,
                            RoundedCornerShape(9.dp)
                        )
                        .border(
                            1.dp,
                            if (selected) Rec else Line,
                            RoundedCornerShape(9.dp)
                        )
                        .clickable {
                            sensitivity = v
                            prefs.padSensitivity = v
                        }
                        .padding(horizontal = 12.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(label, color = if (selected) Ink else InkDim, fontSize = 11.sp)
                }
            }
        }

        Spacer(Modifier.height(8.dp))

        // 手机输入法 → TV 文本；退格/回车跟随同一串行通道
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(
                Modifier
                    .weight(1f)
                    .height(48.dp)
                    .background(Surface, RoundedCornerShape(12.dp))
                    .border(1.dp, Line, RoundedCornerShape(12.dp))
                    .padding(horizontal = 12.dp),
                contentAlignment = Alignment.CenterStart
            ) {
                AndroidView(
                    modifier = Modifier.fillMaxWidth(),
                    factory = { c ->
                        RemoteInputEditText(c).apply {
                            gravity = Gravity.CENTER_VERTICAL
                            hint = "点这里用手机打字到电视…"
                            onText = { s -> scope.launch { session.text(s) } }
                            onBackspace = { scope.launch { session.key("backspace") } }
                            onEnter = { scope.launch { session.key("enter") } }
                        }
                    }
                )
            }
            SmallKey("退格") { scope.launch { session.key("backspace") } }
            SmallKey("回车") { scope.launch { session.key("enter") } }
        }
        Spacer(Modifier.height(4.dp))
    }
}

private fun exitTouchpadFromComposable(session: PointerSession, onExit: () -> Unit) {
    // 退出动作由 Activity 负责（停会话再 finish）；这里直接调用传入的 onExit
    onExit()
}

@Composable
private fun ModePill(
    label: String,
    modifier: Modifier = Modifier,
    active: Boolean = false,
    activeColor: Color = Rec,
    onClick: () -> Unit
) {
    Box(
        modifier
            .height(44.dp)
            .background(if (active) SurfaceActive else Surface, RoundedCornerShape(12.dp))
            .border(1.dp, if (active) activeColor else Line, RoundedCornerShape(12.dp))
            .clickable { onClick() },
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = if (active) Ink else InkDim, fontSize = 13.sp)
    }
}

@Composable
private fun SmallKey(label: String, onClick: () -> Unit) {
    Box(
        Modifier
            .width(58.dp)
            .height(48.dp)
            .background(Surface, RoundedCornerShape(12.dp))
            .border(1.dp, Line, RoundedCornerShape(12.dp))
            .clickable { onClick() },
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = InkDim, fontSize = 12.sp)
    }
}