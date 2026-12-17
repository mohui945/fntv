# coding: utf-8
"""全项目唯一的固定路径表（配置、状态、口令、共享目录）。"""

# 应用自身安装位置（飞牛应用中心）
APP_DIR = "/usr/local/apps/@appcenter/fnos-desktop"
CONF_DIR = "/usr/local/apps/@appconf/fnos-desktop"       # 面板配置（root 0600）
VAR_DIR = "/usr/local/apps/@appdata/fnos-desktop"        # 日志、安装状态
SHARE_DIR = "/usr/local/share/fnos-tv"                   # 随包资源/旧镜像位置
VOICE_DIR = "/usr/local/share/fnos-tv-voice"             # 语音模型（升级不清）
BIN_DIR = "/usr/local/bin"

# 单一事实来源目录（2.7.83）：桌面用户能读的配置与口令都在这里，属组 0640
SHARED_DIR = "/var/lib/fnos-tv/shared"
SHARED_TV_APPS = SHARED_DIR + "/tv_apps.json"
SHARED_LIVE_SOURCE = SHARED_DIR + "/live_source.json"
SHARED_VOICE = SHARED_DIR + "/voice.json"
SHARED_SCREEN = SHARED_DIR + "/screen.json"
SHARED_DISPLAY = SHARED_DIR + "/display.json"
SHARED_TV_CONF = SHARED_DIR + "/tv_conf.json"
SHARED_PLUGINS = SHARED_DIR + "/plugins.json"

# 口令只留一份（0640，属组为桌面用户组）；桌面用户读同一份，不再往家目录抄
LOCAL_TOKEN = SHARED_DIR + "/local.token"
REMOTE_TOKEN = SHARED_DIR + "/remote_token"

# 只有面板能读的密钥（0700）
SECRETS_DIR = "/var/lib/fnos-tv/secrets"
PANEL_CONF = CONF_DIR + "/desktop.conf"

# 运行期：systemd RuntimeDirectory 建，root:root 0755
RUN_DIR = "/run/fntv"
EVENTS_SOCK = RUN_DIR + "/events.sock"
PRIVD_DIR = "/run/fntv-privd"
PRIVD_SOCK = PRIVD_DIR + "/privd.sock"

# 日志
LOG_DIR = "/var/lib/fnos-tv"
# 特权日志单独占一个 root 独占的子目录（2026-12-14 审计）：root 的写入路径
# 不能落在面板用户能替换目录项的目录里。
PRIV_LOG = LOG_DIR + "/logs/privileged.log"
PANEL_LOG = VAR_DIR + "/panel.log"
TOKEN_LOG = LOG_DIR + "/local-token.log"

# 桌面用户家目录内的会话配置（只有桌面自己用，不镜像别的）
USER_CONF_DIR = "%s/.config/fnos-tv"        # % home

# 旧的镜像路径（2.7.83 起不再写入；保留常量仅为了让清理逻辑认得它们）
LEGACY_MIRRORS = (
    SHARE_DIR + "/tv_apps.json",
    SHARE_DIR + "/live_source.json",
    SHARE_DIR + "/voice.json",
    SHARE_DIR + "/screen.json",
    SHARE_DIR + "/display.json",
    SHARE_DIR + "/plugins.json",
    SHARE_DIR + "/remote_token",
    LOG_DIR + "/local.token",
)
