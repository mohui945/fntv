# coding: utf-8
"""面板接口的路径常量、请求头名、错误码。

跨进程调用（启动器、语音、光鸭反代、TV 网页后端、手机遥控）只能引用
这里的名字，不许在各自文件里再拼一遍字符串。
"""

# 本机回环口令头（审计 FNTV-17）：值来自 paths.LOCAL_TOKEN
HEADER_LOCAL = "X-FNTV-Local"

P_STATUS = "/api/status"
P_LOGIN = "/api/login"
P_LOGOUT = "/api/logout"
P_REFRESH_COOKIES = "/api/refresh_cookies"
P_TV_VOICE = "/api/tv-voice"
P_LIVE_SOURCE = "/api/live-source"
P_APP_START = "/api/app-start"
P_AI_CHAT = "/api/ai/chat"
P_AI_CLEAR = "/api/ai/clear"
P_AI_CONFIG = "/api/ai/config"
P_TTS_CONFIG = "/api/tts/config"
P_TTS_TEST = "/api/tts/test"
P_TTS_STATUS = "/api/tts/status"
P_CONFIG = "/api/config"
P_TV_APPS = "/api/tv-apps"
P_TV_LAYOUT = "/api/tv-layout"
P_TV_PLUGINS = "/api/tv-plugins"
P_TV_PLUGINS_UPLOAD = "/api/tv-plugins/upload"
P_INSTALL = "/api/install"
P_VOICE = "/api/voice"
P_PHOTOS = "/api/photos"
P_CREDS = "/api/creds"
P_DISPLAY = "/api/display"
P_HW_DRIVERS = "/api/hw-drivers"
P_PARTITIONS = "/api/partitions"
P_STAT = "/api/stat"
P_PANEL_CHANGE_PASSWORD = "/api/panel/change-password"
P_REMOTE_PAIR = "/api/remote/pair"
P_REMOTE_CMD = "/api/remote/cmd"
P_REMOTE_PING = "/api/remote/ping"
P_REMOTE_VOICE = "/api/remote/voice"
P_REMOTE_DEVICES = "/api/remote/devices"
P_VOICE_MODELS = "/api/voice-models"
# 面板「音频输出」手动切换（POST，空 sink = 恢复自动）
P_AUDIO_SINK = "/api/audio/sink"
# 音乐TV 设置（webconfig 并入面板后的 API；2.7.108 起为面板内原生卡片，无独立 /music 页面）
P_MUSIC_STATE = "/api/music/state"
P_MUSIC_TEST = "/api/music/test"
P_MUSIC_SAVE = "/api/music/save"
P_MUSIC_SETTINGS = "/api/music/settings"
P_MUSIC_CACHE_CLEAR = "/api/music/cache-clear"
P_MUSIC_RESTART = "/api/music/restart"

# 对外含义固定的返回码
RC_OK = 0
RC_REFUSED = 2        # 拒绝（权限/参数），不带细节
RC_FAILED = 3         # 执行失败


# ---------------------------------------------------------------- 接口权限表
# 架构第 6 项：每个接口的权限声明在一张表里，判定只走一个入口
# （panel.Handler._route_gate）。新增接口不登记就是 404，不会「默认放行」。
#
# 权限类：
#   public        无需登录（登录页 / 登录 / 首次改密页）
#   session       必须是已登录的浏览器会话
#   session_or_local  已登录，或者「可信本机调用」（回环 + 口令，见 local_auth）
#   admin         已登录，且来源不是转发进来的（改密钥/改口令这类）
#   local         只接受可信本机调用（桌面进程/启动器用）
#
# body: "json" 表示必须是 JSON（拦跨站表单），"raw" 表示允许二进制上传。
ROUTES = (
    ("GET", "/", "public"),
    ("GET", "/login", "public"),
    ("GET", "/set-password", "public"),
    ("POST", "/login", "public"),
    ("GET", P_STATUS, "session"),
    ("GET", P_CONFIG, "session"),
    ("POST", P_CONFIG, "admin"),
    ("GET", P_DISPLAY, "session"),
    ("POST", P_DISPLAY, "session"),
    ("GET", "/api/entry-diag", "session"),
    ("GET", "/api/diag-log", "session"),
    ("GET", P_HW_DRIVERS, "session"),
    # 2.7.128：驱动卡的「检测并安装 / 回滚」走 POST，此前只登记了 GET，
    # 导致按钮被权限闸拦成 404「接口不存在」。
    ("POST", P_HW_DRIVERS, "session"),
    ("GET", "/api/installed-apps", "session"),
    ("GET", P_LIVE_SOURCE, "session"),
    ("POST", P_LIVE_SOURCE, "session"),
    ("GET", "/api/login-diag", "session"),
    ("GET", "/api/mediatv", "session"),
    ("POST", "/api/mediatv/login", "session"),
    ("POST", "/api/mediatv/logout", "session"),
    ("POST", "/api/mediatv/save", "admin"),
    # 文件管理器连接（NAS 文件服务登录，写凭据）
    ("GET", "/api/files", "session"),
    ("POST", "/api/files/login", "admin"),
    ("POST", "/api/files/logout", "session"),
    # 音乐TV 设置（原 webconfig :18631 并入面板，2.7.107）
    ("GET", P_MUSIC_STATE, "session"),
    ("POST", P_MUSIC_TEST, "session"),
    ("POST", P_MUSIC_SAVE, "session"),
    ("POST", P_MUSIC_SETTINGS, "session"),
    ("POST", P_MUSIC_CACHE_CLEAR, "session"),
    ("POST", P_MUSIC_RESTART, "session"),
    ("GET", "/api/remote/ping", "local"),
    ("GET", P_REMOTE_DEVICES, "session"),
    ("POST", P_REMOTE_DEVICES, "session"),
    ("POST", P_REMOTE_PAIR, "session"),
    ("POST", P_REMOTE_CMD, "session_or_local"),
    ("POST", P_REMOTE_VOICE, "session_or_local"),
    ("GET", P_TV_APPS, "session"),
    ("POST", P_TV_APPS, "session"),
    ("GET", P_TV_LAYOUT, "session"),
    ("POST", P_TV_LAYOUT, "session"),
    ("GET", P_TV_PLUGINS, "session"),
    ("POST", P_TV_PLUGINS, "session"),
    ("POST", P_TV_PLUGINS_UPLOAD, "session"),
    ("GET", P_VOICE, "session"),
    ("POST", P_VOICE, "session"),
    ("GET", P_VOICE_MODELS, "session"),
    ("POST", "/api/voice-models/cancel", "session"),
    ("POST", "/api/voice-models/delete", "session"),
    ("POST", "/api/voice-models/download", "session"),
    ("POST", "/api/voice-models/use", "session"),
    ("POST", "/api/voice-models/keep-warm", "session"),
    ("POST", "/api/voice-models/verify", "session"),
    ("GET", "/api/voice-models/progress", "session"),
    ("GET", P_TTS_STATUS, "session"),
    ("POST", P_TTS_CONFIG, "admin"),
    ("POST", P_TTS_TEST, "session"),
    ("GET", P_AI_CONFIG.replace("/config", "/status"), "session_or_local"),
    ("POST", P_AI_CHAT, "session_or_local"),
    ("POST", P_AI_CLEAR, "session"),
    ("POST", P_AI_CONFIG, "admin"),
    ("POST", "/api/ai/probe", "admin"),
    ("POST", P_APP_START, "session_or_local"),
    # 2.7.90：2.7.83 加这张表时漏掉了安装入口。首装点「开始安装」
    # 会直接吃 404「接口不存在」，安装线程根本没启动，进度停在 0%。
    ("POST", P_INSTALL, "session"),
    ("POST", P_TV_VOICE, "session_or_local"),
    ("POST", "/api/autostart", "session"),
    ("POST", "/api/desktop", "session"),
    # 手动切音频输出会改整台机器的出声位置，必须登录后才能做
    ("POST", P_AUDIO_SINK, "session"),
    ("POST", "/api/logout", "session"),
    ("POST", P_PANEL_CHANGE_PASSWORD, "session"),
)


def route_class(method, path):
    """查表；没登记返回 None（调用方必须按 404 处理，不许放行）。"""
    path = str(path or "").split("?", 1)[0]
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    for m, p, cls in ROUTES:
        if m == str(method).upper() and p == path:
            return cls
    return None


def local_allowed(method, path):
    return route_class(method, path) in ("local", "session_or_local")
