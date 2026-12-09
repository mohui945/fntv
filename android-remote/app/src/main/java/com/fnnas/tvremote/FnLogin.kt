package com.fnnas.tvremote

import android.annotation.SuppressLint
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * FN Connect 登录。表单在 App 里，登录也由 App 直接说服务端的加密协议
 * （见 FnAuth），不再靠往官方页里塞字——那套在这台 vivo 上要么 WebView 画不出，
 * 要么被框架的受控状态清空，用户点了十几次都对不上。
 *
 * 网页模式保留：真遇到协议变动，还能让用户自己登一次，页面在那儿。
 */
class FnLoginController(
    private val scope: CoroutineScope,
    /** 第二个参数是这次登录用的密码，用来加密存下来做后续静默续期。 */
    private val onLoggedIn: (FnSession, String) -> Unit
) {
    var web by mutableStateOf<WebView?>(null)
    var tip by mutableStateOf("填账号密码，直接登录，不经过网页")
    var busy by mutableStateOf(false)

    fun submit(user: String, pass: String, fnid: String) {
        if (user.trim().isBlank() || pass.isBlank()) {
            tip = "账号和密码要一起填上"
            return
        }
        if (fnid.trim().isBlank()) {
            tip = "先填 FNID（xxx.fnos.net）"
            return
        }
        if (busy) return
        busy = true
        tip = "正在登录 ${fnid.trim()}.fnos.net…"
        scope.launch {
            val r = runCatching {
                FnAuth.login(fnid.trim() + ".fnos.net", 443, user.trim(), pass)
            }
            busy = false
            r.onSuccess {
                tip = "登录成功，7 天后自动续期"
                onLoggedIn(it, pass)
            }.onFailure {
                // 官方回的是「用户名或密码错误」这种中文 errmsg，直接给用户看
                tip = "登录失败：${it.message ?: it.javaClass.simpleName}"
            }
        }
    }

    fun reload() {
        web?.reload()
    }
}

/**
 * 网页模式：官方登录页，给协议变动或特殊账号留的退路。
 * 不可见时仍然满尺寸留在组合里（缩成 1dp 的 WebView 根本不加载），
 * 但要设成 disabled/unfocusable，否则它作为真实子 View 会盖住 Compose 抢点击。
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun FnWebPane(
    fnid: String,
    visible: Boolean,
    ctl: FnLoginController,
    onBackToForm: () -> Unit
) {
    val url = if (fnid.isBlank()) null else "https://$fnid.fnos.net/login"
    Box(Modifier.fillMaxSize()) {
        AndroidView(
            modifier = Modifier
                .fillMaxSize()
                .alpha(if (visible) 1f else 0f),
            factory = { ctx ->
                WebView(ctx).apply {
                    settings.javaScriptEnabled = true
                    settings.domStorageEnabled = true
                    settings.databaseEnabled = true
                    webViewClient = object : WebViewClient() {}
                    ctl.web = this
                }
            },
            update = { wv ->
                wv.isEnabled = visible
                wv.isFocusable = visible
                wv.isFocusableInTouchMode = visible
                if (!visible) wv.clearFocus()
                ctl.web = wv
                if (url != null && wv.tag != url) {
                    wv.tag = url
                    wv.loadUrl(url)
                }
            }
        )

        if (visible) {
            Row(
                Modifier
                    .fillMaxWidth()
                    .statusBarsPadding()
                    .background(Surface)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                SmallButton("回表单") { onBackToForm() }
                SmallButton("刷新") { ctl.reload() }
                Spacer(Modifier.weight(1f))
                Text("官方登录页", color = InkDim, fontSize = 11.sp)
            }
        }
    }
}

@Composable
private fun SmallButton(label: String, onClick: () -> Unit) {
    Box(
        Modifier
            .height(34.dp)
            .background(SurfaceActive, RoundedCornerShape(10.dp))
            .border(BorderStroke(1.dp, Line), RoundedCornerShape(10.dp))
            .clickable { onClick() }
            .padding(horizontal = 14.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(label, color = Ink, fontSize = 12.sp)
    }
}
