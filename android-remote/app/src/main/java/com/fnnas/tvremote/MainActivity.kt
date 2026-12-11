package com.fnnas.tvremote

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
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
import androidx.compose.foundation.gestures.detectDragGestures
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
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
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
        val iAppid = intent?.getStringExtra("appid")
        setContent { TvRemoteApp(iHost, iPort, iToken, iFnid, iAppid) }
    }
}

@Composable
fun TvRemoteApp(
    iHost: String? = null,
    iPort: String? = null,
    iToken: String? = null,
    iFnid: String? = null,
    iAppid: String? = null
) {
    val ctx = LocalContext.current
    val prefs = remember { Prefs(ctx) }
    val scope = rememberCoroutineScope()

    var remote by remember { mutableStateOf(prefs.mode == "remote") }
    var host by remember { mutableStateOf(iHost?.takeIf { it.isNotBlank() } ?: prefs.lanHost) }
    var port by remember {
        mutableStateOf(iPort?.takeIf { it.isNotBlank() } ?: prefs.lanPort.toString())
    }
    var token by remember { mutableStateOf(iToken?.takeIf { it.isNotBlank() } ?: prefs.token) }
    // 远程用的 fnOS 会话：登录一次管 7 天，存在 Prefs 里，重开 App 直接续上
    var fnToken by remember { mutableStateOf(prefs.fnToken) }
    var fnid by remember { mutableStateOf(iFnid?.takeIf { it.isNotBlank() } ?: prefs.fnid) }
    var appid by remember { mutableStateOf(iAppid?.takeIf { it.isNotBlank() } ?: prefs.appid) }
    var autoLan by remember { mutableStateOf(prefs.autoLan) }

    var status by remember { mutableStateOf("未连接") }
    var detail by remember { mutableStateOf("") }
    var found by remember { mutableStateOf(listOf<Found>()) }
    var scanning by remember { mutableStateOf(false) }
    var localIp by remember { mutableStateOf("") }
    var sessionTip by remember { mutableStateOf("未登录") }
    // 账号密码直接在主界面填，登录由 App 自己跟服务端谈（FnAuth），不跑网页
    var fnUser by remember { mutableStateOf(prefs.fnUser) }
    var fnPass by remember { mutableStateOf("") }
    var showWeb by remember { mutableStateOf(false) }
    // 触控板模式：手指拖 = 移鼠标，单击 = 左键，双击 = OK
    var padMode by remember { mutableStateOf(false) }
    // 连接参数全塞设置页：填一次的东西不该天天摆在遥控器上面
    var showSettings by remember { mutableStateOf(false) }
    /**
     * 会话 7 天到期后拿存好的账密静默重登。
     *
     * 不做这件事的后果：用户第 8 天打开 App，遥控是死的，只能自己去设置里重新输密码。
     * 密码是 Keystore 加密存的（SecretStore），读不出来就当没存过，退回手动登录。
     */
    fun silentLogin(then: (() -> Unit)? = null) {
        val u = prefs.fnUser
        val p = prefs.fnPass
        val id = fnid.trim()
        if (u.isBlank() || p.isBlank() || id.isBlank()) {
            sessionTip = "需要手动登录"
            return
        }
        sessionTip = "正在续期…"
        scope.launch {
            runCatching { FnAuth.login(id + ".fnos.net", 443, u, p) }
                .onSuccess {
                    fnToken = it.token
                    prefs.fnToken = it.token
                    sessionTip = "已自动续期"
                    then?.invoke()
                }
                .onFailure {
                    sessionTip = "续期失败：${it.message ?: "请重新登录"}"
                }
        }
    }

    val fnCtl = remember {
        FnLoginController(scope) { s, pass ->
            fnToken = s.token
            prefs.fnToken = s.token
            prefs.fnUser = s.userName
            // 密码加密留存，只有续期时才取出来
            prefs.fnPass = pass
            sessionTip = "会话有效"
            remote = true
            status = "FN Connect 已登录"
        }
    }

    val conn = Conn(
        remote = remote,
        host = host.trim(),
        port = port.toIntOrNull() ?: 18690,
        appid = appid.trim(),
        fnid = fnid.trim()
    )

    // 进/出触控板要告诉电视：那边有 unclutter 会在 2 秒不动后藏光标，触控板
    // 模式下用户停一下看屏幕箭头就没了，看着像「划了没反应」。
    LaunchedEffect(padMode) {
        TvApi.notifyQuiet(conn, if (remote) fnToken else token,
            """{"t":"pointer_mode","v":"${if (padMode) "on" else "off"}"}""")
    }

    fun send(json: String) {
        status = if (remote) "远程发送中…" else "发送中…"
        scope.launch {
            // 远程要的是 fnOS 会话 token，局域网要的是 TV 代理 token，两者别串
            var reply = TvApi.send(conn, if (remote) fnToken else token, json)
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
                            reply = TvApi.send(conn, it.token, json)
                        }
                }
            }
            detail = reply
            status = when {
                reply == TvApi.TAG_NO_COOKIE ->
                    if (remote) "需要先登录 FN Connect" else "局域网令牌失效，正在重新配对…"
                reply.startsWith("HTTP 2") -> if (remote) "远程已连接" else "已连接"
                else -> "失败"
            }
        }
    }

    // 触控板拖动是连续手势，一次拖动能产生几十个事件。这里按 55ms 节流，
    // 但**被节流掉的位移必须攒着**：以前是直接 return，快速划一下几十个
    // 事件里只有一两个活下来，鼠标自然「划半天不动」。现在 pending 累积，
    // 到点一次性发总量，手指停下时 onEnd 再补发一次余量。
    //
    // 增益 3 倍：手机宽 720、电视 1920，1:1 传递时手指划满整块板都走不过
    // 半个屏幕。3 倍后划满板宽 ≈ 光标横穿电视。
    val pointerGain = 3.0f
    var lastPointerAt = 0L
    var pendDx = 0f
    var pendDy = 0f

    fun flushPointer() {
        val dx = pendDx.toInt()
        val dy = pendDy.toInt()
        if (dx == 0 && dy == 0) return
        pendDx -= dx
        pendDy -= dy
        lastPointerAt = System.currentTimeMillis()
        scope.launch {
            // 拖动过程不刷状态行，否则整屏文字跟着手指数狂跳
            TvApi.send(conn, if (remote) fnToken else token,
                """{"t":"pointer","dx":$dx,"dy":$dy}""")
        }
    }

    fun sendPointer(dx: Int, dy: Int) {
        pendDx += dx * pointerGain
        pendDy += dy * pointerGain
        if (System.currentTimeMillis() - lastPointerAt < 55) return
        flushPointer()
    }

    fun sendClick(n: Int) {
        scope.launch {
            val reply = TvApi.send(conn, if (remote) fnToken else token,
                """{"t":"click","n":$n}""")
            if (!reply.startsWith("HTTP 2")) detail = reply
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
                """{"t":"$kind"}""")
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
            var reply = TvApi.sendVoice(conn, if (remote) fnToken else token, wav)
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
                            reply = TvApi.sendVoice(conn, it.token, wav)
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
                err.isNotBlank() -> "失败：$err"
                else -> reply.take(40)
            }
        }
    }

    fun switchToLan(d: Found, reason: String) {
        remote = false
        host = d.ip
        port = d.port.toString()
        status = "已切到局域网 ${d.ip}"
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
                // 网络变化后的重扫：扫到了就说明又和 TV 在同一局域网，直接切回来，
                // 不必让用户手动点设备。手动扫描时保持原有手动选择。
                // 同一个网络往往连着给好几个事件（onAvailable + VALIDATED），
                // 冷却一下，别把同一件事切两遍。
                val now = System.currentTimeMillis()
                if (auto && autoLan && (remote || host != d.ip) && now - lastSwitchAt > 5000) {
                    lastSwitchAt = now
                    switchToLan(d, "网络变化后自动切回局域网")
                } else if (!remote) {
                    // 已经在局域网上，重扫只是确认链路，别把状态刷成「发现 N 台」，
                    // 那样用户会以为刚才的连接被重置了。
                    status = "局域网 ${d.ip} 可用"
                }
                if (!remote && (host.isBlank() || (hits.size == 1 && host != d.ip))) {
                    // 扫描结果唯一（或还没选过）：直接选上，不用用户再点一下。
                    host = d.ip
                    port = d.port.toString()
                    if (d.token.isNotBlank()) token = d.token
                    status = "局域网 ${d.ip} 已连接"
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
        status = "连接 $saved …"
        scope.launch {
            val c = Conn(remote = false, host = saved,
                         port = port.toIntOrNull() ?: 18690,
                         appid = appid.trim(), fnid = fnid.trim())
            val reply = TvApi.send(c, token, """{"t":"state"}""")
            if (reply.startsWith("HTTP 2")) {
                status = "已连接 $saved"
                detail = ""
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
                    prefs.lanHost = d.ip
                    prefs.lanPort = d.port
                    prefs.token = d.token
                    val c2 = Conn(remote = false, host = d.ip, port = d.port,
                                  appid = appid.trim(), fnid = fnid.trim())
                    val r2 = TvApi.send(c2, d.token, """{"t":"state"}""")
                    status = if (r2.startsWith("HTTP 2")) "已连接 ${d.ip}"
                             else "已找到 ${d.ip}，但连不上：$r2"
                    detail = if (r2.startsWith("HTTP 2")) "" else r2
                } else {
                    status = "没扫到 TV，请确认手机和电视在同一 Wi-Fi"
                    detail = "也可以在电视上打开「允许新手机配对」"
                }
                return@launch
            }
            status = "连不上：$reply"
            detail = reply
        }
    }

    fun checkRemote() {
        if (fnid.isBlank()) {
            sessionTip = "先填 FNID"
            return
        }
        sessionTip = "检测中…"
        scope.launch {
            val r = TvApi.probeRemote(fnid.trim(), appid.trim(), fnToken)
            if (r.code != 200 &&
                (r.code == 401 || r.body.contains("invalid token")) &&
                prefs.hasSavedPass()
            ) {
                silentLogin { checkRemote() }
                return@launch
            }
            sessionTip = when {
                r.code == 200 -> "会话有效"
                r.body.contains("invalid token") -> "需要登录"
                r.code < 0 -> "不可达：${r.body}"
                r.code == 403 -> "应用网关未开放"
                else -> "返回 ${r.code}"
            }
            if (r.code == 200) {
                remote = true
                status = "FN Connect 已连接"
                detail = r.body.take(200)
            }
        }
    }

    LaunchedEffect(remote, host, port, token, fnid, appid, autoLan, fnToken) {
        prefs.mode = if (remote) "remote" else "lan"
        prefs.lanHost = host
        prefs.lanPort = port.toIntOrNull() ?: 18690
        prefs.token = token
        prefs.fnid = fnid
        prefs.appid = appid
        prefs.autoLan = autoLan
        prefs.fnToken = fnToken
    }

    // 登录成功或上次登录还有效：静默验一次会话，别让用户再点一次
    LaunchedEffect(fnToken, fnid) {
        if (!remote || fnid.isBlank()) return@LaunchedEffect
        if (fnToken.isBlank()) {
            if (prefs.hasSavedPass()) silentLogin()
        } else {
            checkRemote()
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

    LaunchedEffect(Unit) {
        // 有上次的地址就直接连；没有才退回到扫描。
        autoConnect()
    }

    Box(Modifier.fillMaxSize()) {
        // 后台官方登录页垫在最底下（不可见时 alpha=0 且 disabled），
        // 用户眼里只有上面这层表单，不用跳页面。
        FnWebPane(fnid = fnid.trim(), visible = showWeb, ctl = fnCtl) { showWeb = false }

        if (!showWeb) Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Bg)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 20.dp, vertical = 14.dp)
    ) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    if (showSettings) "设置" else "飞牛TV遥控 · ${BuildConfig.VERSION_NAME}",
                    color = Ink,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Medium
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    if (showSettings) "填一次就够，平时不用管"
                    else "$status · ${conn.label}",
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
                    .clickable { showSettings = !showSettings },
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

        if (showSettings) {
        Spacer(Modifier.height(14.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Segment("局域网", !remote, Modifier.weight(1f)) {
                if (remote) {
                    remote = false
                    status = if (host.isBlank()) "未连接" else "局域网 ${host} 已选"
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
                        host = d.ip
                        port = d.port.toString()
                        // 发现回包自带 token，扫到就能连；老代理不回就保留手填的
                        if (d.token.isNotBlank()) token = d.token
                        send("""{"t":"state"}""")
                    }
                    Spacer(Modifier.height(6.dp))
                }
            }
            Spacer(Modifier.height(10.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Field("地址", host, Modifier.weight(2f)) { host = it }
                Field("端口", port, Modifier.weight(1f)) { port = it }
            }
            Spacer(Modifier.height(8.dp))
            Field("Token", token, Modifier.fillMaxWidth()) { token = it }
        } else {
            Spacer(Modifier.height(10.dp))
            // 账号密码就在这儿填，一起提交，不跳页面
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Field("账号", fnUser, Modifier.weight(1f)) { fnUser = it }
                Field("密码", fnPass, Modifier.weight(1f), password = true) { fnPass = it }
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Pill(if (fnCtl.busy) "登录中…" else "登录", Modifier.weight(1f)) {
                    fnCtl.submit(fnUser, fnPass, fnid)
                }
                Pill("检测会话", Modifier.weight(1f)) { checkRemote() }
            }
            Spacer(Modifier.height(6.dp))
            Text(fnCtl.tip, color = InkDim, fontSize = 11.sp)
            Text("会话：$sessionTip", color = InkDim, fontSize = 11.sp)

            Spacer(Modifier.height(10.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Field("FNID（xxx.fnos.net）", fnid, Modifier.weight(1f)) { fnid = it }
                Field("应用 ID", appid, Modifier.weight(1f)) { appid = it }
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Pill("网页模式", Modifier.weight(1f)) {
                    if (fnid.isBlank()) sessionTip = "先填 FNID" else showWeb = true
                }
            }
        }
        } else {

        Spacer(Modifier.height(16.dp))

        // 两种操作方式：遥控器按键 / 触控板。触控板给需要移动鼠标的场景
        // （网页、播放器进度条），方向键给纯看剧的场合。
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Segment("按键", !padMode, Modifier.weight(1f)) { padMode = false }
            Segment("触控板", padMode, Modifier.weight(1f)) { padMode = true }
        }
        Spacer(Modifier.height(12.dp))

        if (padMode) {
            Touchpad(
                onMove = { dx, dy -> sendPointer(dx, dy) },
                onEnd = { flushPointer() },
                onTap = { sendClick(1) },
                onDoubleTap = { send("""{"t":"key","k":"ok"}""") }
            )
            Spacer(Modifier.height(10.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Pill("上滚", Modifier.weight(1f)) { send("""{"t":"scroll","dy":-3}""") }
                Pill("单击", Modifier.weight(1f)) { sendClick(1) }
                Pill("下滚", Modifier.weight(1f)) { send("""{"t":"scroll","dy":3}""") }
            }
        } else {
            Column(
                modifier = Modifier.fillMaxWidth(),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Key("▲") { send("""{"t":"key","k":"up"}""") }
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(46.dp)) {
                    Key("◀") { send("""{"t":"key","k":"left"}""") }
                    Key("OK", big = true) { send("""{"t":"key","k":"ok"}""") }
                    Key("▶") { send("""{"t":"key","k":"right"}""") }
                }
                Spacer(Modifier.height(10.dp))
                Key("▼") { send("""{"t":"key","k":"down"}""") }
            }
        }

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
        // 底下那个语音圆钮是浮起来的，固定压在右下角，这里给它让出空间，
        // 不然滚动到底时音量那排会被压住一半
        Spacer(Modifier.height(118.dp))
        }
        }

        // 语音键单独拎出来做成一枚大圆钮压在右下角：它是最常用的键，塞进
        // 三列一排的按钮里只有指头尖那么大，按住说话时手一抖就滑出去了。
        if (!showWeb && !showSettings) {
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
        Text("${d.ip}:${d.port}", color = InkDim, fontSize = 12.sp)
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
            trailingIcon = if (password) {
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

@Composable
private fun Key(label: String, big: Boolean = false, onClick: () -> Unit) {
    Box(
        Modifier
            .size(if (big) 86.dp else 70.dp)
            .background(if (big) SurfaceActive else Surface, CircleShape)
            .border(BorderStroke(1.dp, Line), CircleShape)
            .clickable { onClick() },
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = Ink, fontSize = if (big) 20.sp else 18.sp)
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
 * 触控板：手指拖 = 在电视上移鼠标箭头，单击 = 左键，双击 = OK。
 *
 * 为什么按 12px 攒一次而不是每个事件都发：Android 一次拖动能报上百个
 * MotionEvent，每个都发一条 HTTP 的话队列会排到几秒后，手指停下来鼠标还在
 * 飘。攒够一档发一次，既跟手又不会淹掉通道。
 *
 * 不做双指滚动：detectDragGestures 拿不到手指数，硬猜会把「两指滑」当成
 * 「鼠标飞走」。滚动交给下面那排按钮，行为可预测。
 */
@Composable
private fun Touchpad(
    onMove: (Int, Int) -> Unit,
    onEnd: () -> Unit,
    onTap: () -> Unit,
    onDoubleTap: () -> Unit
) {
    val step = 8f
    Box(
        Modifier
            .fillMaxWidth()
            .height(240.dp)
            .background(Surface, RoundedCornerShape(18.dp))
            .border(BorderStroke(1.dp, Line), RoundedCornerShape(18.dp))
            .pointerInput(Unit) {
                detectTapGestures(
                    onTap = { onTap() },
                    onDoubleTap = { onDoubleTap() }
                )
            }
            .pointerInput(Unit) {
                var acc = Offset.Zero
                detectDragGestures(
                    onDragStart = { acc = Offset.Zero },
                    onDragEnd = {
                        // 手势结束时把不足一档的余量补发，否则每次拖一点点
                        // 永远攒不够，表现为「小范围拖动完全没反应」
                        if (acc.x != 0f || acc.y != 0f) {
                            onMove(acc.x.toInt(), acc.y.toInt())
                            acc = Offset.Zero
                        }
                        // 再让上层把被节流攒下的位移一口气冲出去，手指停了
                        // 鼠标不能还差一截没走
                        onEnd()
                    },
                    onDrag = { change, drag ->
                        change.consume()
                        acc += drag
                        if (acc.x >= step || acc.x <= -step ||
                            acc.y >= step || acc.y <= -step
                        ) {
                            onMove(acc.x.toInt(), acc.y.toInt())
                            acc = Offset.Zero
                        }
                    }
                )
            },
        contentAlignment = Alignment.Center
    ) {
        Text("拖动移动鼠标 · 单击左键 · 双击 OK", color = InkDim, fontSize = 12.sp)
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
