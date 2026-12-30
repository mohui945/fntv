package com.fnnas.tvremote

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * FN Connect 登录。表单在 App 里，登录也由 App 直接说服务端的加密协议
 * （见 FnAuth），不经过网页。
 */
class FnLoginController(
    private val scope: CoroutineScope,
    /** 第二个参数是这次登录用的密码，用来加密存下来做后续静默续期。 */
    private val onLoggedIn: (FnSession, String) -> Unit
) {
    var tip by mutableStateOf("填账号密码，直接登录")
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
}
