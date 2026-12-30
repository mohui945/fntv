package com.fnnas.tvremote

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.draw.scale
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.TextStyle
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import org.json.JSONObject
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val iHost = intent?.getStringExtra("host")
        val iPort = intent?.getStringExtra("port")
        val iToken = intent?.getStringExtra("token")
        val iFnid = intent?.getStringExtra("fnid")
        applyRemoteTheme(Prefs(applicationContext).theme)
        setContent { TvRemoteApp(iHost, iPort, iToken, iFnid) }
    }
}

@Composable
fun TvRemoteApp(
    iHost: String? = null,
    iPort: String? = null,
    iToken: String? = null,
    iFnid: String? = null
) {
    val ctx = LocalContext.current
    val prefs = remember { Prefs(ctx) }
    val scope = rememberCoroutineScope()

    var remote by remember { mutableStateOf(prefs.mode == "remote") }
    var host by remember { mutableStateOf(iHost?.takeIf { it.isNotBlank() } ?: prefs.lanHost) }
    var deviceName by remember { mutableStateOf(prefs.lanName) }
    var port by remember {
        mutableStateOf(iPort?.takeIf { it.isNotBlank() } ?: prefs.lanPort.toString())
    }
    var token by remember { mutableStateOf(iToken?.takeIf { it.isNotBlank() } ?: prefs.token) }
    // 远程用的 fnOS 会话：登录一次管 7 天，存在 Prefs 里，重开 App 直接续上
    var fnToken by remember { mutableStateOf(prefs.fnToken) }
    var fnid by remember { mutableStateOf(iFnid?.takeIf { it.isNotBlank() } ?: prefs.fnid) }
    val appid = "fnos-desktop"
    var autoLan by remember { mutableStateOf(prefs.autoLan) }
    var airSensitivity by remember { mutableStateOf(prefs.airSensitivity) }
    var padSensitivity by remember { mutableStateOf(prefs.padSensitivity) }
    var theme by remember { mutableStateOf(prefs.theme) }
    var textSize by remember { mutableStateOf(prefs.textSize) }

    var status by remember { mutableStateOf("未连接") }
    var detail by remember { mutableStateOf("") }
    // 设置页里的电视状态（纯文字）与当前设备的可用性（只在某些时段可用的遥控器）
    var tvStatus by remember { mutableStateOf("") }
    var tvAvailable by remember { mutableStateOf(true) }
    var found by remember { mutableStateOf(listOf<Found>()) }
    var scanning by remember { mutableStateOf(false) }
    // 局域网配对：扫到未配对设备后弹窗让用户输入面板上的 4 位配对码。
    var pairTarget by remember { mutableStateOf<Found?>(null) }
    var pairCode by remember { mutableStateOf("") }
    var pairError by remember { mutableStateOf("") }
    var pairBusy by remember { mutableStateOf(false) }
    // 未配对设备但 NAS 还没生成配对码：弹窗指路，点击后必须有明确反馈。
    var pairGuide by remember { mutableStateOf<Found?>(null) }
    var pairGuideBusy by remember { mutableStateOf(false) }
    var pairGuideTip by remember { mutableStateOf("") }
    var localIp by remember { mutableStateOf("") }
    var sessionTip by remember { mutableStateOf("未登录") }
    // 每加一次就重新跑一轮会话检测（登录成功 / 手动点检测 / 切到 FN Connect）
    var sessionEpoch by remember { mutableStateOf(0) }
    // 账号密码直接在主界面填，登录由 App 自己跟服务端谈（FnAuth），不跑网页
    var fnUser by remember { mutableStateOf(prefs.fnUser) }
    var fnPass by remember { mutableStateOf("") }
    // 连接参数全塞设置页：填一次的东西不该天天摆在遥控器上面
    var showSettings by remember { mutableStateOf(false) }
    /**
     * 静默续期一次：成功把新 token 写回状态/偏好并返回 true。
     * 由会话检测协程串行调用，自己不触发检测，避免登录成功 + LaunchedEffect
     * 双跑形成续期循环。
     */
    suspend fun renewSession(): Boolean {
        val u = prefs.fnUser
        val p = prefs.fnPass
        val id = fnid.trim()
        if (u.isBlank() || p.isBlank() || id.isBlank()) {
            sessionTip = "需要手动登录"
            return false
        }
        sessionTip = "正在续期…"
        return runCatching { FnAuth.login(id + ".fnos.net", 443, u, p) }
            .fold(
                onSuccess = {
                    fnToken = it.token
                    prefs.fnToken = it.token
                    sessionTip = "已自动续期"
                    true
                },
                onFailure = {
                    sessionTip = "续期失败：${it.message ?: "请重新登录"}"
                    false
                }
            )
    }

    val fnCtl = remember {
        FnLoginController(scope) { s, pass ->
            fnToken = s.token
            prefs.fnToken = s.token
            prefs.fnUser = s.userName
            // 密码加密留存，只有续期时才取出来；界面上登录后立刻清空，
            // 避免停留在明文输入框里被旁人看到（续期只用 prefs 里的密文）。
            prefs.fnPass = pass
            fnPass = ""
            sessionTip = "会话有效"
            remote = true
            status = "FN Connect 已登录"
            sessionEpoch += 1
        }
    }

    val conn = Conn(
        remote = remote,
        host = host.trim(),
        port = port.toIntOrNull() ?: 18690,
        appid = appid.trim(),
        fnid = fnid.trim()
    )

    // ── 飞鼠 / 触控板 ────────────────────────────────────────────────
    // 首页只留一枚飞鼠开关；触控板点开独立窗口。两者由 TV 端状态机互斥，
    // 手机端在任何切换前都主动 stop 旧会话，绝不带着两个 sid 同时发命令。
    val airOnRef = remember { mutableStateOf(false) }
    val airWant = remember { mutableStateOf(false) }
    var airBusy by remember { mutableStateOf(false) }
    var airTip by remember { mutableStateOf("") }
    val airCtl = remember {
        PointerSession(ctx.applicationContext, "air") { reason ->
            airWant.value = false
            airOnRef.value = false
            airBusy = false
            airTip = when (reason) {
                "stale" -> "飞鼠会话已失效，请重新开启"
                else -> "飞鼠连接断开，请重新开启"
            }
        }
    }

    fun syncPointerPrefs() {
        // 启动会话/进触控板前同步落盘，独立 Activity 只认 Prefs 里的同一份连接参数
        prefs.mode = if (remote) "remote" else "lan"
        prefs.lanHost = host.trim()
        prefs.lanPort = port.toIntOrNull() ?: 18690
        prefs.token = token
        prefs.fnid = fnid.trim()
        prefs.appid = appid.trim()
        prefs.fnToken = fnToken
        prefs.airSensitivity = airSensitivity
        prefs.padSensitivity = padSensitivity
    }

    fun airErrorText(err: String): String = when (err) {
        "no_gyro" -> "此手机不支持陀螺仪"
        "pointer_unavailable", "unknown_type", "bad_pointer_mode" -> "电视端需升级"
        "unauthorized" -> "令牌已失效，请重新连接"
        "no_host" -> "未设置电视地址"
        "no_fnid" -> "未填 FNID"
        "timeout", "unreachable" -> "未连接电视"
        "stale_session" -> "会话已失效，请重试"
        else -> "飞鼠开启失败"
    }

    fun turnOnAir() {
        if (airBusy || airOnRef.value) return
        syncPointerPrefs()
        airWant.value = true
        airBusy = true
        airTip = ""
        scope.launch {
            val r = airCtl.start()
            airBusy = false
            if (r.ok && airWant.value) {
                airOnRef.value = true
                airTip = "飞鼠已开启 · 长按归零"
            } else {
                if (r.ok) runCatching { airCtl.stop() }
                airOnRef.value = false
                airWant.value = false
                airTip = if (r.ok) "" else airErrorText(r.error)
            }
        }
    }

    fun turnOffAir() {
        airWant.value = false
        if (airBusy) return
        if (!airOnRef.value && !airCtl.isActive) {
            airTip = ""
            return
        }
        airBusy = true
        syncPointerPrefs()
        scope.launch {
            runCatching { airCtl.stop() }
            airBusy = false
            airOnRef.value = false
            airTip = ""
        }
    }

    fun resetAirZero() {
        if (!airOnRef.value) return
        airCtl.resetZero()
        airTip = "已归零"
        scope.launch {
            delay(1200)
            if (airOnRef.value && airTip == "已归零") airTip = "飞鼠已开启 · 长按归零"
        }
    }

    fun openTouchpad() {
        if (airBusy) return
        syncPointerPrefs()
        scope.launch {
            // 飞鼠开着先停干净再进触控板；触控板退出只回首页，不再把飞鼠拉起来
            if (airOnRef.value || airCtl.isActive) {
                airWant.value = false
                airBusy = true
                runCatching { airCtl.stop() }
                airBusy = false
                airOnRef.value = false
                airTip = ""
            }
            runCatching { ctx.startActivity(Intent(ctx, TouchpadActivity::class.java)) }
        }
    }

    // 设备名只认发现回包里的 name，并记到本地；界面不展示 IP/端口。
    fun rememberDeviceName(name: String) {
        val n = name.trim()
        if (n.isNotEmpty()) {
            deviceName = n
            prefs.lanName = n
        }
    }

    fun asJsonObj(raw: String): JSONObject? {
        val t = raw.trim()
        val i = t.indexOf('{')
        if (i < 0) return null
        return runCatching { JSONObject(t.substring(i)) }.getOrNull()
    }

    fun applyStateReply(raw: String) {
        val jo = asJsonObj(raw) ?: return
        if (!jo.has("show_status") && !jo.has("available") && !jo.has("tv_state") && !jo.has("status")) return
        if (jo.has("available")) tvAvailable = jo.optBoolean("available", true)
        if (!jo.optBoolean("show_status", true)) {
            tvStatus = ""
            return
        }
        val st = jo.optJSONObject("tv_state") ?: jo.optJSONObject("status") ?: return
        tvStatus = if (st.optString("mode") == "home") {
            "当前电视：首页"
        } else {
            val app = st.optString("app").ifBlank { "应用" }
            val content = st.optString("content")
            val playing = st.optBoolean("playing")
            "当前电视：$app" + if (content.isNotBlank()) " · " + (if (playing) "正在播放 " else "") + content else ""
        }
    }

    fun send(json: String) {
        status = if (remote) "远程发送中…" else "发送中…"
        scope.launch {
            // 远程要的是 fnOS 会话 token，局域网要的是 TV 代理 token，两者别串
            var reply = TvApi.send(conn, if (remote) fnToken else token, json, token)
            // 会话过期时静默续一次再重发，用户不该看到「需要先登录」然后就卡在那儿
            if (remote && reply == TvApi.TAG_NO_COOKIE && prefs.hasSavedPass()) {
                val u = prefs.fnUser
                val p = prefs.fnPass
                val id = fnid.trim()
                if (u.isNotBlank() && p.isNotBlank() && id.isNotBlank()) {
                    runCatching { FnAuth.login(id + ".fnos.net", 443, u, p) }
                        .onSuccess {
                            fnToken = it.token
                            prefs.fnToken = it.token
                            sessionTip = "已自动续期"
                            reply = TvApi.send(conn, it.token, json, token)
                        }
                }
            }
            applyStateReply(reply)
            val jo = asJsonObj(reply)
            val err = jo?.optString("error").orEmpty()
            detail = when {
                err == "outside_schedule" -> "这台遥控器只能在面板设置的可用时段内使用"
                err == "app_forbidden" -> "这台遥控器不能打开这个应用"
                jo?.has("show_status") == true || jo?.has("tv_state") == true || jo?.has("status") == true -> ""
                else -> reply
            }
            status = when {
                reply == TvApi.TAG_NO_COOKIE ->
                    if (remote) "需要先登录 FN Connect" else "局域网令牌失效，正在重新配对…"
                err == "outside_schedule" || !tvAvailable -> "当前时段不可用"
                err == "app_forbidden" -> "该应用不可打开"
                reply.startsWith("HTTP 2") -> if (remote) "远程已连接" else "已连接"
                else -> "失败"
            }
        }
    }

    // ── 语音 ──────────────────────────────────────────────────────────
    // 电视上没麦克风（绝大多数机型都没有），语音只能手机录、传上去让电视识别。
    // 按住说话、松手就发，和微信一个手感；不做「点一下开始再点一下停」，那样
    // 手指要离开屏幕，中间那段空白没人知道到底录没录。
    var recording by remember { mutableStateOf(false) }
    var rec by remember { mutableStateOf<VoiceRecorder.Rec?>(null) }
    val micPerm = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        // 授权回调时手指早就松了，这时候自动开录会一直录到底、不知道什么时候停。
        // 所以只提示再按一次，让「按下-松手」始终是完整的一次录音。
        if (!granted) {
            status = "没有麦克风权限"
            detail = "系统设置里给本应用开麦克风"
        } else {
            status = "授权好了，再按一次语音"
        }
    }

    fun ensureMic(c: android.content.Context): Boolean {
        if (ContextCompat.checkSelfPermission(c, Manifest.permission.RECORD_AUDIO)
            == PackageManager.PERMISSION_GRANTED
        ) return true
        micPerm.launch(Manifest.permission.RECORD_AUDIO)
        status = "请允许使用麦克风"
        detail = "授权后再按一次语音"
        return false
    }

    // 通知类消息：不 await、不改状态行。按下就发，让电视那行字先亮起来
    fun notifyVoice(kind: String) {
        scope.launch {
            TvApi.notifyQuiet(conn, if (remote) fnToken else token,
                """{"t":"$kind"}""", token)
        }
    }

    fun cancelVoice() {
        val r = rec ?: return
        rec = null
        recording = false
        runCatching { r.stop() }        // 这段录音直接丢掉
        status = "已取消"
        detail = ""
        notifyVoice("voice_cancel")
    }

    fun startVoice() {
        if (recording) return
        if (!ensureMic(ctx)) return
        val r = VoiceRecorder.Rec()
        if (!r.usable) {
            status = "麦克风不可用"
            detail = "可能被其他应用占用"
            return
        }
        if (!r.start()) {
            status = "录音启动失败"
            return
        }
        rec = r
        recording = true
        status = "录音中，松开发送"
        detail = ""
        notifyVoice("voice_begin")
    }

    fun stopVoice() {
        val r = rec ?: return
        rec = null
        recording = false
        val wav = r.stop()
        if (wav == null) {
            status = "说话时间太短"
            notifyVoice("voice_cancel")
            return
        }
        status = "识别中…"
        notifyVoice("voice_end")
        scope.launch {
            var reply = TvApi.sendVoice(conn, if (remote) fnToken else token, wav, token)
            // 远程会话过期和普通命令一样，静默续一次再发
            if (remote && reply == TvApi.TAG_NO_COOKIE && prefs.hasSavedPass()) {
                val u = prefs.fnUser
                val pw = prefs.fnPass
                val id = fnid.trim()
                if (u.isNotBlank() && pw.isNotBlank() && id.isNotBlank()) {
                    runCatching { FnAuth.login(id + ".fnos.net", 443, u, pw) }
                        .onSuccess {
                            fnToken = it.token
                            prefs.fnToken = it.token
                            reply = TvApi.sendVoice(conn, it.token, wav, token)
                        }
                }
            }
            // 电视回的是 {"ok":bool,"text":"...","executed":bool} 或 {"ok":false,"error":"..."}
            // 按 JSON 取字段，别拿字符串 contains 猜——里面带空格，一猜就错
            val jo = runCatching { JSONObject(reply) }.getOrNull()
            val good = jo?.optBoolean("ok") == true
            val heard = jo?.optString("text").orEmpty()
            val err = jo?.optString("error").orEmpty()
            detail = if (good) "「$heard」" else err
            status = when {
                reply == TvApi.TAG_NO_COOKIE -> "需要先登录 FN Connect"
                good && heard.isNotBlank() -> "已执行：$heard"
                err == "no_speech" -> "没听清，再说一次"
                err == "outside_schedule" -> "当前时段不可用"
                err == "app_forbidden" -> "该应用不可打开"
                err.isNotBlank() -> "失败：$err"
                else -> reply.take(40)
            }
        }
    }

    fun promptPair(d: Found, reason: String = "") {
        host = d.ip
        port = d.port.toString()
        rememberDeviceName(d.name)
        pairCode = ""
        pairError = ""
        pairBusy = false
        if (d.pairOpen) {
            pairGuide = null
            pairTarget = d
            status = "请输入配对码"
            detail = reason.ifBlank { "在电视面板「手机遥控」查看 4 位配对码" }
        } else {
            pairTarget = null
            pairGuide = d
            pairGuideBusy = false
            pairGuideTip = reason
            status = "请先到 NAS 生成配对码"
            detail = "在 NAS 管理面板「手机遥控」点「允许新手机配对（2 分钟）」"
        }
    }

    fun connectFound(d: Found) {
        if (d.token.isBlank()) {
            promptPair(d)
            return
        }
        host = d.ip
        port = d.port.toString()
        token = d.token
        rememberDeviceName(d.name)
        send("""{"t":"state"}""")
    }

    fun recheckPairCode() {
        val target = pairGuide ?: return
        if (pairGuideBusy) return
        pairGuideBusy = true
        pairGuideTip = ""
        status = "重新检测配对码…"
        scope.launch {
            val hits = Discovery.scan()
            found = hits
            pairGuideBusy = false
            val fresh = hits.firstOrNull { it.ip == target.ip && it.port == target.port }
                ?: hits.firstOrNull { it.ip == target.ip }
                ?: hits.singleOrNull()
            if (fresh == null) {
                pairGuideTip = "没扫到这台电视，请确认手机和 NAS 在同一个局域网"
                status = "没扫到设备"
                return@launch
            }
            if (fresh.token.isNotBlank()) {
                pairGuide = null
                connectFound(fresh)
                return@launch
            }
            if (fresh.pairOpen) {
                pairGuide = null
                promptPair(fresh)
                return@launch
            }
            pairGuide = fresh
            host = fresh.ip
            port = fresh.port.toString()
            rememberDeviceName(fresh.name)
            pairGuideTip = "还没检测到配对码，请先在 NAS 管理面板生成后再试"
            status = "等待 NAS 生成配对码"
        }
    }

    fun submitPair() {
        val d = pairTarget ?: return
        val code = pairCode.trim()
        if (code.length != 4 || !code.all { it.isDigit() }) {
            pairError = "请输入 4 位数字配对码"
            return
        }
        pairBusy = true
        pairError = ""
        status = "配对中…"
        scope.launch {
            val r = TvApi.pair(d.ip, d.port, code)
            pairBusy = false
            if (!r.ok) {
                pairError = r.error
                status = "配对失败：${r.error}"
                return@launch
            }
            host = d.ip
            port = r.port.toString()
            token = r.token
            remote = false
            rememberDeviceName(r.name.ifBlank { d.name })
            prefs.lanHost = d.ip
            prefs.lanPort = r.port
            prefs.token = r.token
            // 配对成功后同步刷新设备列表，否则同一行仍显示「输入配对码」直到下次扫描
            found = found.map {
                if (it.ip == d.ip && it.port == d.port) {
                    it.copy(token = r.token, name = r.name.ifBlank { it.name },
                            ver = r.version.ifBlank { it.ver }, pairOpen = false)
                } else it
            }
            pairTarget = null
            pairCode = ""
            pairError = ""
            status = "已连接"
            detail = ""
            send("""{"t":"state"}""")
        }
    }

    fun switchToLan(d: Found, reason: String) {
        if (d.token.isBlank()) {
            if (!remote) promptPair(d, reason)
            return
        }
        remote = false
        host = d.ip
        port = d.port.toString()
        token = d.token
        rememberDeviceName(d.name)
        status = "已连接"
        detail = reason
        send("""{"t":"state"}""")
    }

    var lastSwitchAt = 0L
    fun scan(auto: Boolean = false) {
        if (scanning) return
        scanning = true
        if (!auto) status = "扫描中…"
        scope.launch {
            localIp = Discovery.localIpv4()
            val hits = Discovery.scan()
            found = hits
            scanning = false
            if (hits.isEmpty()) {
                // 自动重扫扫空：不能把上一次的「发现 N 台」留在屏幕上，
                // 那会让人以为手机还在跟 TV 同一个网段。
                status = if (remote) "没扫到 TV，保持 FN" else "没扫到设备"
            } else {
                status = "发现 ${hits.size} 台"
                val d = hits.first()
                hits.firstOrNull { it.ip == host && it.name.isNotBlank() }?.let {
                    rememberDeviceName(it.name)
                }
                // 已配对设备带 token 才能直接切；未配对设备需要先输配对码。
                val now = System.currentTimeMillis()
                if (auto && autoLan && d.token.isNotBlank() &&
                    (remote || host != d.ip) && now - lastSwitchAt > 5000) {
                    lastSwitchAt = now
                    switchToLan(d, "网络变化后自动切回局域网")
                } else if (!remote) {
                    // 已经在局域网上，重扫只是确认链路，别把状态刷成「发现 N 台」，
                    // 那样用户会以为刚才的连接被重置了。
                    status = "已连接"
                }
                if (!remote && (host.isBlank() || (hits.size == 1 && host != d.ip))) {
                    // 扫描结果唯一（或还没选过）：直接选上；已配对直接带 token，
                    // 未配对则弹窗输入面板上的 4 位配对码。
                    if (d.token.isNotBlank()) {
                        connectFound(d)
                    } else {
                        promptPair(d)
                    }
                } else if (!remote && host == d.ip && token.isBlank()) {
                    promptPair(d)
                }
            }
        }
    }

    /**
     * 打开 App 就先连上次那台，不再等用户点扫描。
     *
     * 真机反馈（2026-12-09）：「局域网连过一次，下次还得扫描点一下」。原因有两层：
     * ① 首次扫描是手动扫描（auto=false），扫到也只写「发现 N 台」，不自动选；
     * ② 老代理的 token 只在配对窗口开着时才发，窗口一关，手机上存的 token 就用不了。
     * 现在：有记录就直接连，连不上就后台静默重扫，扫到同一台（或唯一一台）就自动
     * 换上它的 token 继续，全程不需要用户点。
     */
    fun autoConnect() {
        if (remote) return
        val saved = host.trim()
        if (saved.isBlank()) { scan(); return }
        status = "连接中…"
        scope.launch {
            val c = Conn(remote = false, host = saved,
                         port = port.toIntOrNull() ?: 18690,
                         appid = appid.trim(), fnid = fnid.trim())
            val reply = TvApi.send(c, token, """{"t":"state"}""")
            if (reply.startsWith("HTTP 2")) {
                status = "已连接"
                detail = ""
                if (deviceName.isBlank()) {
                    val hits = Discovery.scan()
                    found = hits
                    hits.firstOrNull { it.ip == saved && it.name.isNotBlank() }?.let {
                        rememberDeviceName(it.name)
                    }
                }
                return@launch
            }
            if (reply == TvApi.TAG_NO_COOKIE) {
                status = "正在重新配对…"
                val hits = Discovery.scan()
                found = hits
                val d = hits.firstOrNull { it.ip == saved } ?: hits.singleOrNull()
                if (d != null && d.token.isNotBlank()) {
                    host = d.ip
                    port = d.port.toString()
                    token = d.token
                    rememberDeviceName(d.name)
                    prefs.lanHost = d.ip
                    prefs.lanPort = d.port
                    prefs.token = d.token
                    val c2 = Conn(remote = false, host = d.ip, port = d.port,
                                  appid = appid.trim(), fnid = fnid.trim())
                    val r2 = TvApi.send(c2, d.token, """{"t":"state"}""")
                    status = if (r2.startsWith("HTTP 2")) "已连接"
                             else "已找到设备，但连不上：$r2"
                    detail = if (r2.startsWith("HTTP 2")) "" else r2
                } else if (d != null) {
                    promptPair(d, "连接凭证已失效，请输入配对码重新配对")
                } else {
                    status = "没扫到 TV，请确认手机和电视在同一 Wi-Fi"
                    detail = "也可以在电视上打开「允许新手机配对」"
                }
                return@launch
            }
            // 连接失败（超时/网络不可达）：自动重扫一次，扫到同一台或唯一已配对
            // 设备就换地址重试；仍不行只给简短中文提示，不把原始异常糊到状态行。
            status = "重扫电视…"
            detail = ""
            val hits = runCatching { Discovery.scan() }.getOrDefault(emptyList())
            found = hits
            val d = hits.firstOrNull { it.ip == saved && it.token.isNotBlank() }
                ?: hits.singleOrNull()?.takeIf { it.token.isNotBlank() }
            if (d != null) {
                host = d.ip
                port = d.port.toString()
                token = d.token
                rememberDeviceName(d.name)
                prefs.lanHost = d.ip
                prefs.lanPort = d.port
                prefs.token = d.token
                val c2 = Conn(remote = false, host = d.ip, port = d.port,
                              appid = appid.trim(), fnid = fnid.trim())
                val r2 = TvApi.send(c2, d.token, """{"t":"state"}""")
                if (r2.startsWith("HTTP 2")) {
                    status = "已连接"
                    detail = ""
                } else {
                    status = "未连上电视"
                    detail = "请确认手机与电视在同一 Wi-Fi，或到设置重新扫描"
                }
            } else {
                status = "未连上电视"
                detail = "请确认手机与电视在同一 Wi-Fi，或到设置重新扫描"
            }
        }
    }

    fun checkRemote() {
        if (fnid.isBlank()) {
            sessionTip = "先填 FNID"
            return
        }
        sessionEpoch += 1
    }

    LaunchedEffect(remote, host, port, token, fnid, autoLan, fnToken) {
        prefs.mode = if (remote) "remote" else "lan"
        prefs.lanHost = host
        prefs.lanPort = port.toIntOrNull() ?: 18690
        prefs.token = token
        prefs.fnid = fnid
        prefs.appid = "fnos-desktop"
        prefs.autoLan = autoLan
        prefs.fnToken = fnToken
    }

    // 会话检测只跟 remote + sessionEpoch 走：不把 fnToken 放进 key，避免续期
    // 改 token 时重启协程又探一次；只在编辑 FNID 时也不会每敲一个字发一次请求。
    LaunchedEffect(remote, sessionEpoch) {
        if (!remote || fnid.isBlank()) return@LaunchedEffect
        if (fnToken.isBlank()) {
            if (!prefs.hasSavedPass()) {
                sessionTip = "需要登录"
                return@LaunchedEffect
            }
            if (!renewSession()) return@LaunchedEffect
        }

        sessionTip = "检测中…"
        var r = TvApi.probeRemote(fnid.trim(), appid.trim(), fnToken)
        if (r.tokenInvalid && prefs.hasSavedPass()) {
            // 只有网关明确说 fnos-token 失效才续期；面板自己的 401
            //「需要面板密码」续期解决不了，继续重登只会死循环。
            if (!renewSession()) return@LaunchedEffect
            sessionTip = "检测中…"
            r = TvApi.probeRemote(fnid.trim(), appid.trim(), fnToken)
        }

        sessionTip = when {
            r.gatewaySessionOk -> "会话有效"
            r.tokenInvalid -> "会话无效，请重新登录"
            r.panelLocked -> "面板未授权（需更新服务端）"
            r.code < 0 -> "不可达：${r.body}"
            r.code == 403 -> "FN Connect 无权限"
            else -> "返回 ${r.code}：${r.body.take(80)}"
        }
        if (r.gatewaySessionOk) {
            remote = true
            val pingObj = runCatching { JSONObject(r.body) }.getOrNull()
            val pingOk = pingObj?.optBoolean("ok") ?: false
            val pingName = pingObj?.optString("device_name")?.trim().orEmpty()
            if (pingName.isNotEmpty()) rememberDeviceName(pingName)
            status = if (pingOk) "FN Connect 已连接" else "FN Connect 已登录"
            detail = r.body.take(200)
        }
    }

    // 网络一变（开 Wi-Fi、换 AP、4G 切 Wi-Fi）就重扫一次；扫到了 TV 说明又回到
    // 同一个局域网，切局域网直连。delay 是等系统把网络能力/路由刷新完，否则
    // 立刻扫会拿到空网卡。
    val netTick = remember { MutableSharedFlow<Unit>(extraBufferCapacity = 4) }
    DisposableEffect(Unit) {
        val watcher = NetWatcher(ctx) { netTick.tryEmit(Unit) }
        watcher.start()
        onDispose { watcher.stop() }
    }
    LaunchedEffect(Unit) {
        netTick.collect {
            if (!autoLan) return@collect
            delay(1500)
            scan(auto = true)
        }
    }

    // 首页退后台/锁屏：飞鼠必须立刻停，不能留一个还在飘的光标；
    // 进触控板前飞鼠已经先停掉，所以这里不会误停触控板的 pad 会话。
    DisposableEffect(Unit) {
        val act = ctx as? ComponentActivity
        val obs = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) {
                airWant.value = false
                if (airOnRef.value || airCtl.isActive) {
                    airOnRef.value = false
                    airTip = ""
                    airCtl.stopAsync()
                }
            }
        }
        act?.lifecycle?.addObserver(obs)
        onDispose {
            act?.lifecycle?.removeObserver(obs)
            airWant.value = false
            airCtl.shutdown()
        }
    }

    LaunchedEffect(Unit) {
        // 有上次的地址就直接连；没有才退回到扫描。
        autoConnect()
    }

    ProvideRemoteFontScale(textSize) {
    Box(Modifier.fillMaxSize()) {
        Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Bg)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 20.dp, vertical = 14.dp)
    ) {
        val targetName = if (remote) deviceName.ifBlank { "远端设备" }
                         else deviceName.ifBlank { if (host.isBlank()) "未选择设备" else "未命名设备" }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    if (showSettings) "设置" else "老米TV遥控",
                    color = Ink,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Medium
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    if (showSettings) "网络、灵敏度、主题"
                    else "$status · $targetName",
                    color = InkDim,
                    fontSize = 12.sp,
                    maxLines = 2
                )
            }
            Box(
                Modifier
                    .size(40.dp)
                    .background(if (showSettings) SurfaceActive else Surface, RoundedCornerShape(12.dp))
                    .border(BorderStroke(1.dp, Line), RoundedCornerShape(12.dp))
                    .clickable {
                        if (!showSettings) {
                            // 触控板窗口里可能刚改过灵敏度，打开设置时同步最新值
                            airSensitivity = prefs.airSensitivity
                            padSensitivity = prefs.padSensitivity
                        }
                        showSettings = !showSettings
                    },
                contentAlignment = Alignment.Center
            ) {
                Text(
                    if (showSettings) "✕" else "⚙",
                    color = if (showSettings) Ink else InkDim,
                    fontSize = 17.sp
                )
            }
        }
        val brief = briefReply(detail)
        if (brief.isNotBlank()) {
            Spacer(Modifier.height(3.dp))
            Text(brief, color = InkDim, fontSize = 11.sp, maxLines = 2)
        }
        if (localIp.isNotBlank() && showSettings) {
            Spacer(Modifier.height(3.dp))
            Text("本机 $localIp", color = InkDim, fontSize = 11.sp)
        }
        if (showSettings && tvStatus.isNotBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(tvStatus, color = Ink, fontSize = 12.sp, maxLines = 3)
        }

        LaunchedEffect(showSettings, remote, fnToken, token, host, fnid) {
            if (!showSettings) return@LaunchedEffect
            while (true) {
                val useTok = if (remote) fnToken else token
                if (useTok.isNotBlank() && (remote || host.isNotBlank())) {
                    val r = TvApi.send(conn, useTok, """{"t":"state"}""", token)
                    if (r.startsWith("HTTP 2")) applyStateReply(r)
                }
                delay(3000)
            }
        }

        if (showSettings) {
        Spacer(Modifier.height(14.dp))

        SettingsSection("网络") {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Segment("局域网", !remote, Modifier.weight(1f)) {
                    if (remote) {
                        remote = false
                        status = if (host.isBlank()) "未连接" else "已连接"
                        detail = ""
                    }
                }
                Segment("FN Connect", remote, Modifier.weight(1f)) {
                    if (!remote) {
                        remote = true
                        status = "FN Connect 已选"
                        detail = ""
                        checkRemote()
                    }
                }
            }

            Spacer(Modifier.height(10.dp))
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(Modifier.weight(1f)) {
                    Text("网络变化时自动切局域网", color = Ink, fontSize = 13.sp)
                    Text("扫到 TV 就直连，扫不到保持当前链路", color = InkDim, fontSize = 11.sp)
                }
                Switch(
                    checked = autoLan,
                    onCheckedChange = { autoLan = it },
                    colors = SwitchDefaults.colors(
                        checkedThumbColor = Ink,
                        checkedTrackColor = SurfaceActive,
                        checkedBorderColor = Line,
                        uncheckedThumbColor = InkDim,
                        uncheckedTrackColor = Surface,
                        uncheckedBorderColor = Line
                    )
                )
            }

            if (!remote) {
                Spacer(Modifier.height(10.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Pill(if (scanning) "扫描中…" else "扫描局域网", Modifier.weight(1f)) { scan() }
                    Pill("测试连接", Modifier.weight(1f)) { send("""{"t":"state"}""") }
                }
                if (found.isNotEmpty()) {
                    Spacer(Modifier.height(8.dp))
                    for (d in found) {
                        DeviceRow(d, selected = d.ip == host) {
                            if (d.token.isNotBlank()) connectFound(d) else promptPair(d)
                        }
                        Spacer(Modifier.height(6.dp))
                    }
                }
                Spacer(Modifier.height(10.dp))
                // 端口和 token 都由扫描/配对自动完成，不再展示给用户。
                Field("地址", host, Modifier.fillMaxWidth()) { host = it }
            } else {
                Spacer(Modifier.height(10.dp))
                // 账号、密码、FNID 连在一起填，下面再放登录/检测按钮
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Field("账号", fnUser, Modifier.weight(1f)) { fnUser = it }
                    Field("密码", fnPass, Modifier.weight(1f), password = true) { fnPass = it }
                }
                Spacer(Modifier.height(8.dp))
                Field("FNID（xxx.fnos.net）", fnid, Modifier.fillMaxWidth()) { fnid = it }
                Spacer(Modifier.height(10.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Pill(if (fnCtl.busy) "登录中…" else "登录", Modifier.weight(1f)) {
                        fnCtl.submit(fnUser, fnPass, fnid)
                    }
                    Pill("检测会话", Modifier.weight(1f)) { checkRemote() }
                }
                Spacer(Modifier.height(6.dp))
                Text(fnCtl.tip, color = InkDim, fontSize = 11.sp)
                Text("会话：$sessionTip", color = InkDim, fontSize = 11.sp)
            }
        }

        SettingsSection("灵敏度") {
            SensitivityRow("飞鼠", airSensitivity) {
                airSensitivity = it
                prefs.airSensitivity = it
            }
            Spacer(Modifier.height(6.dp))
            SensitivityRow("触控板", padSensitivity) {
                padSensitivity = it
                prefs.padSensitivity = it
            }
        }

        SettingsSection("主题") {
            OptionRow(
                "配色",
                listOf(THEME_BLUE to "深蓝", THEME_LIGHT to "浅色"),
                theme
            ) { v ->
                theme = v
                prefs.theme = v
                applyRemoteTheme(v)
            }
            Spacer(Modifier.height(6.dp))
            OptionRow(
                "字号",
                listOf(TEXT_SMALL to "小", TEXT_MEDIUM to "中", TEXT_LARGE to "大"),
                textSize
            ) { v ->
                textSize = v
                prefs.textSize = v
            }
        }
        } else {

        Spacer(Modifier.height(16.dp))

        DPad(
            modifier = Modifier.align(Alignment.CenterHorizontally),
            onUp = { send("""{"t":"key","k":"up"}""") },
            onDown = { send("""{"t":"key","k":"down"}""") },
            onLeft = { send("""{"t":"key","k":"left"}""") },
            onRight = { send("""{"t":"key","k":"right"}""") },
            onOk = {
                if (airOnRef.value) {
                    // 飞鼠开启时方向键仍走原遥控键；OK 变成鼠标左键点击
                    scope.launch { airCtl.click(1, 1) }
                } else {
                    send("""{"t":"key","k":"ok"}""")
                }
            }
        )

        Spacer(Modifier.height(18.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Pill("返回", Modifier.weight(1f)) { send("""{"t":"key","k":"back"}""") }
            Pill("首页", Modifier.weight(1f)) { send("""{"t":"home"}""") }
            Pill("菜单", Modifier.weight(1f)) { send("""{"t":"key","k":"menu"}""") }
        }
        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Pill("音量+", Modifier.weight(1f)) { send("""{"t":"volume","v":"up"}""") }
            Pill("音量−", Modifier.weight(1f)) { send("""{"t":"volume","v":"down"}""") }
            Pill("静音", Modifier.weight(1f)) { send("""{"t":"volume","v":"mute"}""") }
        }
        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            ModeButton(
                label = "触控板",
                active = false,
                enabled = !airBusy,
                modifier = Modifier.weight(1f),
                onClick = { openTouchpad() }
            )
            ModeButton(
                label = if (airBusy) "飞鼠…" else "飞鼠",
                active = airOnRef.value,
                enabled = !airBusy,
                modifier = Modifier.weight(1f),
                onClick = { if (airOnRef.value) turnOffAir() else turnOnAir() },
                onLongClick = { resetAirZero() }
            )
        }
        if (airTip.isNotBlank()) {
            Spacer(Modifier.height(5.dp))
            Text(airTip, color = if (airOnRef.value) Ink else InkDim, fontSize = 11.sp)
        }
        // 底下那个语音圆钮是浮起来的，固定压在右下角，这里给它让出空间，
        // 不然滚动到底时音量那排会被压住一半
        Spacer(Modifier.height(118.dp))
        }
        }

        // 语音键单独拎出来做成一枚大圆钮压在右下角：它是最常用的键，塞进
        // 三列一排的按钮里只有指头尖那么大，按住说话时手一抖就滑出去了。
        if (!showSettings) {
            // Box 自己铺满但不吃触摸（没背景、没 clickable），只把子元素顶到右下
            Box(
                Modifier
                    .fillMaxSize()
                    .padding(bottom = 30.dp),
                contentAlignment = Alignment.BottomCenter
            ) {
                VoiceButton(
                    recording = recording,
                    modifier = Modifier,
                    onPress = { startVoice() },
                    onRelease = { stopVoice() },
                    onCancel = { cancelVoice() }
                )
            }
        }

        pairGuide?.let { d ->
            AlertDialog(
                onDismissRequest = { if (!pairGuideBusy) pairGuide = null },
                containerColor = Surface,
                title = { Text("请先在 NAS 生成配对码", color = Ink, fontSize = 17.sp) },
                text = {
                    Column {
                        Text("在 NAS 上打开老米TV桌面管理面板 →「手机遥控」→ 点「允许新手机配对（2 分钟）」，页面会显示 4 位配对码。", color = InkDim, fontSize = 12.sp)
                        Spacer(Modifier.height(8.dp))
                        Text("生成后再点「重新检测」，然后输入配对码。", color = InkDim, fontSize = 12.sp)
                        if (pairGuideTip.isNotBlank()) {
                            Spacer(Modifier.height(8.dp))
                            Text(pairGuideTip, color = Rec, fontSize = 12.sp)
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { recheckPairCode() }, enabled = !pairGuideBusy) {
                        Text(if (pairGuideBusy) "检测中…" else "重新检测", color = if (pairGuideBusy) InkDim else Ink)
                    }
                },
                dismissButton = {
                    TextButton(onClick = { pairGuide = null }, enabled = !pairGuideBusy) {
                        Text("知道了", color = InkDim)
                    }
                }
            )
        }

        pairTarget?.let { d ->
            AlertDialog(
                onDismissRequest = { if (!pairBusy) pairTarget = null },
                containerColor = Surface,
                title = { Text("输入配对码", color = Ink, fontSize = 17.sp) },
                text = {
                    Column {
                        Text("在电视面板「手机遥控」查看 4 位配对码：", color = InkDim, fontSize = 12.sp)
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(
                            value = pairCode,
                            onValueChange = {
                                pairCode = it.filter { ch -> ch.isDigit() }.take(4)
                                pairError = ""
                            },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                            textStyle = TextStyle(color = Ink, fontSize = 20.sp),
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            shape = RoundedCornerShape(10.dp),
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedTextColor = Ink,
                                unfocusedTextColor = Ink,
                                focusedBorderColor = Line,
                                unfocusedBorderColor = Line,
                                focusedContainerColor = Surface,
                                unfocusedContainerColor = Surface,
                                cursorColor = Ink
                            )
                        )
                        if (pairError.isNotBlank()) {
                            Spacer(Modifier.height(6.dp))
                            Text(pairError, color = Rec, fontSize = 12.sp)
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { submitPair() }, enabled = !pairBusy) {
                        Text(if (pairBusy) "配对中…" else "配对", color = if (pairBusy) InkDim else Ink)
                    }
                },
                dismissButton = {
                    TextButton(onClick = { pairTarget = null }, enabled = !pairBusy) {
                        Text("取消", color = InkDim)
                    }
                }
            )
        }
    }
    }
}

@Composable
private fun SettingsSection(title: String, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(bottom = 14.dp)) {
        Text(
            title,
            color = InkDim,
            fontSize = 11.sp,
            modifier = Modifier.padding(start = 2.dp, bottom = 6.dp)
        )
        Column(
            Modifier
                .fillMaxWidth()
                .background(Surface.copy(alpha = 0.45f), RoundedCornerShape(16.dp))
                .border(1.dp, Line, RoundedCornerShape(16.dp))
                .padding(12.dp)
        ) {
            content()
        }
    }
}

@Composable
private fun ChoiceChip(label: String, selected: Boolean, onClick: () -> Unit) {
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
            .clickable { onClick() }
            .padding(horizontal = 12.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = if (selected) Ink else InkDim, fontSize = 11.sp)
    }
}

@Composable
private fun OptionRow(
    label: String,
    options: List<Pair<String, String>>,
    selected: String,
    onSelect: (String) -> Unit
) {
    Row(
        Modifier.fillMaxWidth().height(34.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(label, color = Ink, fontSize = 13.sp, modifier = Modifier.width(52.dp))
        options.forEach { (v, text) ->
            ChoiceChip(text, selected == v) { onSelect(v) }
        }
    }
}

@Composable
private fun SensitivityRow(label: String, value: Float, onChange: (Float) -> Unit) {
    Row(
        Modifier.fillMaxWidth().height(34.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(label, color = Ink, fontSize = 13.sp, modifier = Modifier.width(52.dp))
        listOf(0.6f to "慢", 1.0f to "标准", 1.6f to "快").forEach { (v, text) ->
            ChoiceChip(text, kotlin.math.abs(value - v) < 0.01f) { onChange(v) }
        }
    }
}

@Composable
private fun Segment(label: String, active: Boolean, modifier: Modifier, onClick: () -> Unit) {
    Box(
        modifier
            .height(40.dp)
            .background(if (active) SurfaceActive else Surface, RoundedCornerShape(12.dp))
            .border(BorderStroke(1.dp, Line), RoundedCornerShape(12.dp))
            .clickable { onClick() },
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = if (active) Ink else InkDim, fontSize = 13.sp)
    }
}

@Composable
private fun DeviceRow(d: Found, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .height(52.dp)
            .background(if (selected) SurfaceActive else Surface, RoundedCornerShape(14.dp))
            .border(BorderStroke(1.dp, Line), RoundedCornerShape(14.dp))
            .clickable { onClick() }
            .padding(horizontal = 14.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(d.name.ifBlank { "未命名设备" }, color = Ink, fontSize = 14.sp)
        if (d.ver.isNotBlank()) {
            Spacer(Modifier.width(8.dp))
            Text("v${d.ver}", color = InkDim, fontSize = 11.sp)
        }
        Spacer(Modifier.weight(1f))
        val badge = when {
            d.token.isNotBlank() -> "已配对"
            d.pairOpen -> "输入配对码"
            else -> "需配对"
        }
        Text(badge, color = InkDim, fontSize = 12.sp)
    }
}

@Composable
private fun Field(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    password: Boolean = false,
    onChange: (String) -> Unit
) {
    var plain by remember { mutableStateOf(false) }
    // 登录成功会把密码框清空；清空时同时恢复掩码，避免下次输入直接明文。
    LaunchedEffect(value.isEmpty()) { if (value.isEmpty()) plain = false }
    Column(modifier) {
        Text(label, color = InkDim, fontSize = 11.sp)
        Spacer(Modifier.height(4.dp))
        // 自绘 BasicTextField 在这台 vivo 上会吞字（输入 <REDACTED> 进框变 m0125228，
        // 连删都删不掉），换成 material3 的输入组件，输入法走标准 InputConnection。
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
            textStyle = TextStyle(color = Ink, fontSize = 13.sp),
            visualTransformation = if (password && !plain) PasswordVisualTransformation()
            else VisualTransformation.None,
            trailingIcon = if (password && value.isNotEmpty()) {
                {
                    Box(
                        Modifier
                            .size(width = 44.dp, height = 36.dp)
                            .clickable { plain = !plain },
                        contentAlignment = Alignment.Center
                    ) {
                        Text(if (plain) "隐藏" else "显示", color = InkDim, fontSize = 11.sp)
                    }
                }
            } else null,
            shape = RoundedCornerShape(10.dp),
            colors = OutlinedTextFieldDefaults.colors(
                focusedTextColor = Ink,
                unfocusedTextColor = Ink,
                focusedBorderColor = Line,
                unfocusedBorderColor = Line,
                focusedContainerColor = Surface,
                unfocusedContainerColor = Surface,
                cursorColor = Ink
            )
        )
    }
}

/**
 * 方向盘：一个大圆里放四个方向键，中间嵌一个 OK 小圆。
 *
 * 不再拆成四颗独立圆键；点击区域铺在大圆的上下左右四块，中间小圆盖在上层
 * 接 OK，视觉上就是一个整体圆盘。
 */
@Composable
private fun DPad(
    modifier: Modifier = Modifier,
    onUp: () -> Unit,
    onDown: () -> Unit,
    onLeft: () -> Unit,
    onRight: () -> Unit,
    onOk: () -> Unit
) {
    Box(
        modifier
            .size(300.dp)
            .background(Surface, CircleShape)
            .border(BorderStroke(1.dp, Line), CircleShape),
        contentAlignment = Alignment.Center
    ) {
        Box(
            Modifier
                .align(Alignment.TopCenter)
                .size(width = 150.dp, height = 100.dp)
                .clickable { onUp() },
            contentAlignment = Alignment.Center
        ) { Text("▲", color = Ink, fontSize = 26.sp) }
        Box(
            Modifier
                .align(Alignment.BottomCenter)
                .size(width = 150.dp, height = 100.dp)
                .clickable { onDown() },
            contentAlignment = Alignment.Center
        ) { Text("▼", color = Ink, fontSize = 26.sp) }
        Box(
            Modifier
                .align(Alignment.CenterStart)
                .size(width = 98.dp, height = 150.dp)
                .clickable { onLeft() },
            contentAlignment = Alignment.Center
        ) { Text("◀", color = Ink, fontSize = 26.sp) }
        Box(
            Modifier
                .align(Alignment.CenterEnd)
                .size(width = 98.dp, height = 150.dp)
                .clickable { onRight() },
            contentAlignment = Alignment.Center
        ) { Text("▶", color = Ink, fontSize = 26.sp) }
        Box(
            Modifier
                .size(100.dp)
                .background(SurfaceActive, CircleShape)
                .border(BorderStroke(1.dp, Line), CircleShape)
                .clickable { onOk() },
            contentAlignment = Alignment.Center
        ) {
            Text("OK", color = Ink, fontSize = 22.sp)
        }
    }
}

@Composable
private fun Pill(label: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Box(
        modifier
            .height(44.dp)
            .background(Surface, RoundedCornerShape(12.dp))
            .border(BorderStroke(1.dp, Line), RoundedCornerShape(12.dp))
            .clickable { onClick() },
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = InkDim, fontSize = 13.sp)
    }
}

/**
 * 首页模式键：飞鼠是开关（开启橙色描边+圆点），长按归零；
 * 触控板只负责跳到独立窗口。两键都只有一个点击目标，不堆说明。
 */
@Composable
private fun ModeButton(
    label: String,
    active: Boolean,
    enabled: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)? = null
) {
    val interaction = Modifier.pointerInput(label, active, enabled) {
        if (!enabled) return@pointerInput
        detectTapGestures(
            onTap = { onClick() },
            onLongPress = { onLongClick?.invoke() }
        )
    }
    Box(
        modifier
            .height(48.dp)
            .background(if (active) SurfaceActive else Surface, RoundedCornerShape(12.dp))
            .border(
                BorderStroke(if (active) 1.5.dp else 1.dp, if (active) Rec else Line),
                RoundedCornerShape(12.dp)
            )
            .then(interaction),
        contentAlignment = Alignment.Center
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (active) {
                Box(
                    Modifier
                        .size(7.dp)
                        .background(Rec, CircleShape)
                )
                Spacer(Modifier.width(7.dp))
            }
            Text(label, color = if (active) Ink else InkDim, fontSize = 13.sp)
        }
    }
}

/**
 * 语音键：右下角一枚 88dp 的大圆钮，按住说话。
 *
 * 单拎出来是因为它用得最多。原来塞在三列按钮里，只有指头尖那么大，按住
 * 说话时手指稍微一动就滑出按钮，录音直接结束——这个手感没法用。做成圆钮
 * 之后整个拇指落在里面；按住时外圈一圈圈往外扩，不用看文字也知道在录。
 */
@Composable
private fun VoiceButton(
    recording: Boolean,
    modifier: Modifier,
    onPress: () -> Unit,
    onRelease: () -> Unit,
    onCancel: () -> Unit
) {
    val sc by animateFloatAsState(if (recording) 1.06f else 1f, label = "vb-scale")
    val pulse = rememberInfiniteTransition(label = "vb")
    val ring by pulse.animateFloat(
        0f, 1f,
        infiniteRepeatable(tween(1500, easing = LinearEasing), RepeatMode.Restart),
        label = "vb-ring"
    )
    Box(modifier.size(96.dp), contentAlignment = Alignment.Center) {
        if (recording) {
            Canvas(Modifier.fillMaxSize()) {
                val r = size.minDimension / 2f
                drawCircle(
                    color = Rec.copy(alpha = 0.34f * (1f - ring)),
                    radius = r * (0.72f + 0.28f * ring),
                    style = Stroke(width = 2.dp.toPx())
                )
            }
        }
        Box(
            Modifier
                .size(88.dp)
                .scale(sc)
                .background(if (recording) Rec else SurfaceActive, CircleShape)
                .border(BorderStroke(1.dp, if (recording) Rec else Line), CircleShape)
                .pointerInput(Unit) {
                    detectTapGestures(onPress = {
                        onPress()
                        // 手指滑出按钮再松 = 取消，别把半句话发出去
                        if (tryAwaitRelease()) onRelease() else onCancel()
                    })
                },
            contentAlignment = Alignment.Center
        ) {
            val col = if (recording) Color.White else Ink
            Canvas(Modifier.size(34.dp)) {
                val cx = size.width / 2f
                val sw = 2.2.dp.toPx()
                val bw = 12.dp.toPx()
                val bh = 18.dp.toPx()
                val top = 3.dp.toPx()
                drawRoundRect(
                    color = col,
                    topLeft = Offset(cx - bw / 2f, top),
                    size = Size(bw, bh),
                    cornerRadius = CornerRadius(bw / 2f, bw / 2f)
                )
                val r = 8.5.dp.toPx()
                val arcCy = top + bh + 1.dp.toPx()
                drawArc(
                    color = col,
                    startAngle = 0f,
                    sweepAngle = 180f,
                    useCenter = false,
                    topLeft = Offset(cx - r, arcCy - r),
                    size = Size(r * 2f, r * 2f),
                    style = Stroke(width = sw)
                )
                drawLine(
                    color = col,
                    start = Offset(cx, arcCy + r),
                    end = Offset(cx, arcCy + r + 3.5.dp.toPx()),
                    strokeWidth = sw,
                    cap = StrokeCap.Round
                )
            }
        }
    }
}

/**
 * 原始回包压成一行。以前直接把 detail 甩在界面上，状态行会变成
 * `HTTP 200 {"k": "down", "sym": "Down", ...}` 或者一整段 status JSON，
 * 手机上根本看不清连没连上。
 */
private var lastPanelVer: String = ""

private fun briefReply(raw: String): String {
    val t = raw.trim()
    if (t.isEmpty()) return ""
    // 网络异常只显示人话，不把 SocketTimeoutException/HTTP -1 甩给用户
    if (t.startsWith("HTTP -1") || t.contains("SocketTimeoutException") ||
        t.contains("ConnectException") || t.contains("UnknownHostException") ||
        t.contains("failed to connect", ignoreCase = true)
    ) return "连接超时"
    // version 优先：面板自己回的 body 没有 HTTP 前缀，也要认
    Regex("\"version\"\\s*:\\s*\"([^\"]+)\"").find(t)?.let {
        lastPanelVer = it.groupValues[1]
        return "面板 ${it.groupValues[1]} · 已响应"
    }
    if (t.contains("\"ok\":false") || t.contains("\"ok\": false")) {
        val err = Regex("\"error\"\\s*:\\s*\"([^\"]+)\"").find(t)?.groupValues?.get(1)
        return if (err != null) "失败：$err" else "已拒绝"
    }
    // 成功回包：不带 version 的（老面板）就沿用上次读到的版本，别让状态行
    // 在「面板 1.11.x · 已响应」和「已响应」之间来回跳。
    if (t.contains("\"ok\":true") || t.contains("\"ok\": true")) return withVer()
    if (!t.startsWith("HTTP ")) return t.take(120)
    val code = t.removePrefix("HTTP ").takeWhile { it.isDigit() }
    return if (code.startsWith("2")) withVer() else "HTTP $code"
}

private fun withVer(): String =
    if (lastPanelVer.isNotBlank()) "面板 $lastPanelVer · 已响应" else "已响应"
