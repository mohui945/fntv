package com.fnnas.tvremote

import android.content.Context

/**
 * 连接参数持久化。
 *
 * 以前这些值只靠 intent extras 注入，重装一次就全丢，用户体验上是「每次都要重新
 * 填地址」。放 SharedPreferences 里，开机打开直接连上次那台。
 *
 * token 只存在本机私有目录，不进日志、不回显完整值。
 */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("tvremote", Context.MODE_PRIVATE)

    var lanHost: String
        get() = sp.getString("lan_host", "") ?: ""
        set(v) = sp.edit().putString("lan_host", v).apply()

    var lanPort: Int
        get() = sp.getInt("lan_port", 18690)
        set(v) = sp.edit().putInt("lan_port", v).apply()

    /** 上次发现的设备名（局域网发现回包里的 name），界面只显示名字不显示 IP。 */
    var lanName: String
        get() = sp.getString("lan_name", "") ?: ""
        set(v) = sp.edit().putString("lan_name", v).apply()

    var token: String
        get() = sp.getString("token", "") ?: ""
        set(v) = sp.edit().putString("token", v).apply()

    /** FN Connect 的 FNID（例如 <fnid>，对应 <fnid>.fnos.net）。 */
    var fnid: String
        get() = sp.getString("fnid", "") ?: ""
        set(v) = sp.edit().putString("fnid", v).apply()

    /** FN Connect 上的应用前缀（飞牛 TV 桌面的应用 id 是 fnos-desktop）。 */
    var appid: String
        get() = sp.getString("appid", "fnos-desktop")?.ifBlank { "fnos-desktop" } ?: "fnos-desktop"
        set(v) = sp.edit().putString("appid", v).apply()

    /**
     * fnOS 登录拿到的会话 token，远程请求就是 Cookie: fnos-token=<这个>。
     * 每次重新登录都会变，所以只存最近一次的。
     */
    var fnToken: String
        get() = sp.getString("fn_token", "") ?: ""
        set(v) = sp.edit().putString("fn_token", v).apply()

    /** 上次登录用的账号，回填输入框用。 */
    var fnUser: String
        get() = sp.getString("fn_user", "") ?: ""
        set(v) = sp.edit().putString("fn_user", v).apply()

    /**
     * fnOS 密码，Keystore 加密后存（见 SecretStore）。
     *
     * 明文不落盘。会话 7 天过期后要靠它静默重登，否则遥控一周断一次，
     * 用户还得自己记得哪天该重新输密码。读不出来（换机、卸载重装、
     * Keystore 被清）就当没存过，退回手动登录。
     */
    var fnPass: String
        get() = SecretStore.decrypt(sp.getString("fn_pass_enc", "") ?: "")
        set(v) = sp.edit().putString("fn_pass_enc", SecretStore.encrypt(v)).apply()

    /** 有没有存过可用的密码，决定启动时要不要试静默登录。 */
    fun hasSavedPass(): Boolean = (sp.getString("fn_pass_enc", "") ?: "").isNotEmpty()

    /** "remote" 用 FN Connect 子域，"lan" 用局域网直连。 */
    var mode: String
        get() = sp.getString("mode", "lan") ?: "lan"
        set(v) = sp.edit().putString("mode", v).apply()

    /** 网络一变就自动探测局域网，发现 TV 就切回去。 */
    var autoLan: Boolean
        get() = sp.getBoolean("auto_lan", true)
        set(v) = sp.edit().putBoolean("auto_lan", v).apply()

    /** 界面主题：blue（默认深蓝）/ light（浅色）。 */
    var theme: String
        get() = sp.getString("theme", THEME_BLUE) ?: THEME_BLUE
        set(v) = sp.edit().putString("theme", v).apply()

    /** 应用内文字大小档位：small / standard / large。 */
    var textSize: String
        get() = when (val v = sp.getString("text_size", TEXT_SMALL)) {
            TEXT_MEDIUM, TEXT_LARGE -> v
            else -> TEXT_SMALL // 旧版「标准」/「小」统一落到现在的最小号
        }
        set(v) = sp.edit().putString("text_size", v).apply()

    /** 飞鼠灵敏度倍率（0.6 / 1.0 / 1.6）。 */
    var airSensitivity: Float
        get() = sp.getFloat("air_sensitivity", 1.0f)
        set(v) = sp.edit().putFloat("air_sensitivity", v).apply()

    /** 触控板灵敏度倍率（0.6 / 1.0 / 1.6）。 */
    var padSensitivity: Float
        get() = sp.getFloat("pad_sensitivity", 1.0f)
        set(v) = sp.edit().putFloat("pad_sensitivity", v).apply()
}
