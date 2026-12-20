# coding: utf-8
"""依赖台账（机器可读版）。只放数据，不写检查逻辑。

检查实现在 app/server/panel_deps.py（命令行 `panel.py deps`、/api/status 的
deps 摘要）。人读版在 docs/dependencies.md，两处必须同步改。

字段说明：
  id        短标识（唯一）
  name      给人看的名字
  hard      True = 缺了整个功能不可用 / 拒绝运行；False = 有降级路径
  kind      "python" 解释器版本 / "bin" 外部命令 / "py" Python 模块 /
            "bundle" 随包目录里的文件 / "system" 系统自带（只记录不修复）
  what      用途
  pkg       apt 包名（真机 fresh install 由它提供时写；随包/系统自带留空）
  bins      可执行文件候选（绝对路径或命令名，任一存在即可）
  module    要 import 的模块名（find_spec）
  path      相对 APPDEST 的文件路径（kind=bundle）
  deploy    装机后部署到 /usr/local/share/fnos-tv 下的副本（kind=bundle，任一存在即可）
  baseline  真机 laomi 验证过的版本（2.7.110，2026-12-17）
  missing   缺失时的可见后果
  note      补充说明
"""

VERIFIED_AT = "2.7.113"
VERIFIED_ON = "laomi / kankan (fnOS / Debian 12, x86_64, Python 3.11)"
VERIFIED_DATE = "2026-12-17"

DEPS = (
    # ---------------------------------------------------------- 硬依赖
    {
        "id": "python3",
        "name": "Python 3.11",
        "hard": True,
        "kind": "python",
        "what": "桌面包全部 Python 进程；随包 voice-py 的扩展模块为 cp311/amd64 ABI",
        "min": (3, 11),
        "baseline": "3.11（Debian 12）",
        "missing": "所有 Python 进程无法启动；大版本升级需重编随包 cffi/_cffi 扩展",
    },
    {
        "id": "bwrap",
        "name": "bubblewrap 插件沙箱",
        "hard": True,
        "kind": "bin",
        "what": "插件子进程隔离（2.7.35 起启用；2.7.83 起 fail-closed）",
        "pkg": "bubblewrap",
        "bins": ["/usr/bin/bwrap", "bwrap"],
        "baseline": "0.8.0-2+deb12u1",
        "missing": "所有插件（天气/仪表盘/桌宠）拒绝运行，面板拒绝启用，上传返回 409",
        "note": "真机上曾被 libwebkit2gtk 等包顺带装上，不是本应用显式安装的",
    },
    {
        "id": "mpv",
        "name": "mpv 播放器",
        "hard": True,
        "kind": "bin",
        "what": "影视TV / 直播 / 音乐TV / 文件管理的视频播放（--wid 内嵌，VA-API 硬解）",
        "pkg": "mpv",
        "bins": ["/usr/bin/mpv", "mpv"],
        "baseline": "0.35.1-4",
        "missing": "原生播放器起不来，视频/直播/音乐无法播放",
    },
    {
        "id": "pyqt6",
        "name": "PyQt6",
        "hard": True,
        "kind": "py",
        "module": "PyQt6",
        "what": "桌面启动器、影视TV、音乐TV 的界面框架",
        "pkg": "python3-pyqt6",
        "baseline": "6.4.2-1",
        "missing": "启动器与原生应用无法启动（面板 HTTP 本身不依赖 Qt）",
    },
    {
        "id": "qtwebengine",
        "name": "QtWebEngine（PyQt6）",
        "hard": True,
        "kind": "py",
        "module": "PyQt6.QtWebEngineWidgets",
        "what": "启动器内嵌网页应用（相册、光鸭云盘、网页登录页、扫码助手）",
        "pkg": "python3-pyqt6.qtwebengine",
        "baseline": "6.4.0-1",
        "missing": "内嵌网页应用不可用；Chromium 行为随该包版本走，升级需回归",
    },
    {
        "id": "openbox",
        "name": "Openbox 窗口管理器",
        "hard": True,
        "kind": "bin",
        "what": "TV 会话的窗口管理（kiosk 去边框、原生应用叠放）",
        "pkg": "openbox",
        "bins": ["openbox"],
        "baseline": "3.6.1-10",
        "missing": "会话入口起不来，电视停在登录/黑屏",
    },
    {
        "id": "xdotool",
        "name": "xdotool",
        "hard": True,
        "kind": "bin",
        "what": "遥控按键注入、窗口查找与激活",
        "pkg": "xdotool",
        "bins": ["xdotool"],
        "baseline": "1:3.20160805.1-5",
        "missing": "遥控器按键/窗口焦点链路失效",
    },
    {
        "id": "xorg",
        "name": "Xorg 显示服务",
        "hard": True,
        "kind": "bin",
        "what": "图形显示底座",
        "pkg": "xorg",
        "bins": ["/usr/lib/xorg/Xorg", "Xorg"],
        "baseline": "1:7.7+23",
        "missing": "图形界面起不来",
    },
    {
        "id": "x11-xserver-utils",
        "name": "xrandr / xset",
        "hard": True,
        "kind": "bin",
        "what": "分辨率切换、亮屏息屏（DPMS）、X 可用性探测",
        "pkg": "x11-xserver-utils",
        "bins": ["xrandr", "xset"],
        "baseline": "7.7+9+b1",
        "missing": "分辨率切换与息屏/亮屏控制失效",
    },
    {
        "id": "lightdm",
        "name": "LightDM",
        "hard": True,
        "kind": "bin",
        "what": "自动登录并拉起 TV 会话（fnos-tv.desktop）",
        "pkg": "lightdm",
        "bins": ["/usr/sbin/lightdm", "lightdm"],
        "baseline": "1.26.0-8+deb12u1",
        "missing": "电视不会自动进入桌面",
        "note": "配套 lightdm-gtk-greeter 2.0.8-2+b1",
    },
    {
        "id": "unclutter",
        "name": "unclutter",
        "hard": True,
        "kind": "bin",
        "what": "隐藏鼠标指针（TV 遥控器场景）",
        "pkg": "unclutter",
        "bins": ["unclutter"],
        "baseline": "8-25",
        "missing": "画面残留鼠标指针；安装器 TV_DE_PKGS 会判未装齐",
    },
    {
        "id": "pulseaudio",
        "name": "PulseAudio（pactl）",
        "hard": True,
        "kind": "bin",
        "what": "音频输出设备切换、音量、静音、录音与回声消除",
        "pkg": "pulseaudio",
        "bins": ["pactl"],
        "baseline": "16.1+dfsg1-2+b1",
        "missing": "没有声音输出、音量键与语音录音失效",
        "note": "安装时需 hold ffmpeg，避免撞 fnOS trim 自带的 /usr/bin/ffmpeg",
    },
    {
        "id": "alsa-utils",
        "name": "ALSA 工具（amixer）",
        "hard": True,
        "kind": "bin",
        "what": "3.5mm 插孔检测、麦克风采集增益设置",
        "pkg": "alsa-utils",
        "bins": ["amixer"],
        "baseline": "1.2.8-1",
        "missing": "插孔判断失效，声音可能不出；麦克风增益压得很低",
    },

    # ---------------------------------------------------------- 软依赖（有降级）
    {
        "id": "pypinyin",
        "name": "pypinyin（随包）",
        "hard": False,
        "kind": "bundle",
        "path": "server/voice-assets/pinyin/pypinyin/__init__.py",
        "deploy": "/usr/local/share/fnos-tv/pinyin/pypinyin/__init__.py",
        "what": "把汉字转带声调拼音，喂给 espeak-ng 念地道中文回应语",
        "baseline": "0.55.0（随包，纯 Python）",
        "missing": "回应语退回直接让 espeak-ng 读汉字（按英文字母拼读，听感差）",
        "note": "仓库 app/server/voice-assets/pinyin/，装机时拷到 /usr/local/share/fnos-tv/pinyin",
    },
    {
        "id": "espeak-ng",
        "name": "espeak-ng（随包副本优先）",
        "hard": False,
        "kind": "bin",
        "what": "离线机械音：唤醒回应语、AI 回答朗读（克隆声线不可用时的兜底）",
        "bins": ["/usr/local/share/fnos-tv/tts/espeak-ng",
                 "/usr/local/bin/voice-assets/tts/espeak-ng",
                 "espeak-ng", "espeak"],
        "baseline": "随包副本 + 系统 1.51+dfsg-10+deb12u2",
        "missing": "回应语/机械音朗读跳过，不影响语音识别与指令执行",
    },
    {
        "id": "voice-py",
        "name": "voice-py（随包 cffi/srt/tqdm 等）",
        "hard": False,
        "kind": "bundle",
        "path": "server/voice-assets/voice-py/cffi/__init__.py",
        "deploy": "/usr/local/share/fnos-tv/voice-py/cffi/__init__.py",
        "what": "vosk 运行时（面板下载）依赖的 cffi/srt/tqdm；vosk 本体与模型不随包",
        "baseline": "cffi 2.1.1 / pycparser 3.12 / srt 3.5.3 / tqdm 4.70.1（vosk 0.3.45 由面板下载）",
        "missing": "本地语音识别/唤醒词不可用（可改用 HTTP 识别接口）",
        "note": "含 _cffi_backend.cpython-311-x86_64-linux-gnu.so，绑定 CPython 3.11 + amd64；源码 voice-py 目录另有 vosk-0.3.45.dist-info 元数据，但 vosk 包代码由面板下载",
    },
    {
        "id": "picom",
        "name": "picom 合成器",
        "hard": False,
        "kind": "bin",
        "what": "语音/音量浮层的真透明（ARGB + 高斯模糊）",
        "pkg": "picom",
        "bins": ["picom"],
        "baseline": "9.1-1",
        "missing": "退 xcompmgr；两者都没有时浮层改用抓屏磨砂（慢半拍、边缘差）",
    },
    {
        "id": "xcompmgr",
        "name": "xcompmgr（合成器备胎）",
        "hard": False,
        "kind": "bin",
        "what": "picom 起不来时的透明合成兜底",
        "pkg": "xcompmgr",
        "bins": ["xcompmgr"],
        "baseline": "真机未装（2.7.110）",
        "missing": "无合成器，浮层退回抓屏磨砂模式",
    },
    {
        "id": "python3-xlib",
        "name": "python3-xlib",
        "hard": False,
        "kind": "py",
        "module": "Xlib",
        "what": "查找 mpv/原生窗口位置（遥控器覆盖层定位）",
        "pkg": "python3-xlib",
        "baseline": "0.33-2",
        "missing": "窗口定位退化为 xdotool 路径，个别覆盖层位置可能不准",
    },
    {
        "id": "python3-websockets",
        "name": "python3-websockets",
        "hard": False,
        "kind": "py",
        "module": "websockets",
        "what": "从 Chromium CDP 取会话 cookie（fnos_login / cdp_cookies）",
        "pkg": "python3-websockets",
        "baseline": "10.4-1",
        "missing": "CDP 自动取 cookie 不可用，影响相册/网页登录态注入",
    },
    {
        "id": "python3-cryptography",
        "name": "python3-cryptography",
        "hard": False,
        "kind": "py",
        "module": "cryptography",
        "what": "fnOS 登录的 RSA/AES 加解密",
        "pkg": "python3-cryptography",
        "baseline": "38.0.4-3+deb12u1",
        "missing": "fnOS 账号自动登录链路不可用",
    },
    {
        "id": "python3-numpy",
        "name": "python3-numpy",
        "hard": False,
        "kind": "py",
        "module": "numpy",
        "what": "语音识别 VAD/推理加速",
        "pkg": "python3-numpy",
        "baseline": "1:1.24.2-1+deb12u1",
        "missing": "语音后端退回纯 Python 路径，速度变慢",
    },

    # ---------------------------------------------------------- 系统占用（只记录，不修复不改版本）
    {
        "id": "ffmpeg-trim",
        "name": "ffmpeg（fnOS trim 自带）",
        "hard": False,
        "kind": "system",
        "path": "/usr/bin/ffmpeg",
        "what": "fnOS mediasrv 自带 /usr/bin/ffmpeg -> /usr/trim/lib/mediasrv/ffmpeg",
        "baseline": "fnOS trim 自带 8.1.1-mediasrv（非 Debian ffmpeg 包）",
        "missing": "不存在不影响桌面包本体",
        "note": "绝不能让 apt 升级/覆盖它：安装脚本会 apt-mark hold，否则整条事务回滚、pulseaudio 停在 iU",
    },
)

BY_ID = {d["id"]: d for d in DEPS}
HARD = tuple(d for d in DEPS if d.get("hard"))
SOFT = tuple(d for d in DEPS if not d.get("hard"))


# ======================================================================
# P1：系统包名单（安装 / 卸载 / 文档的唯一来源）
# 以前这些名单分散在 panel.py、panel_install.py、cmd/uninstall_init；
# 现在 panel.py 直接引用这里，build_fpk.sh 从 PURGE_FALLBACK_PKGS 生成
# cmd/fntv-purge-pkgs.txt 给 uninstall_init 兜底使用。
# ======================================================================
TV_DE_PKGS = (
    "openbox", "python3-pyqt6", "python3-pyqt6.qtwebengine",
    "unclutter", "x11-xserver-utils", "xdotool", "mpv",
)

# X 服务与登录管理器的底座（dbus-x11 提供 dbus-launch；bwrap 是插件沙箱硬依赖）
BASE_PKGS = (
    "xorg", "lightdm", "lightdm-gtk-greeter", "accountsservice",
    "dbus-x11", "dbus-user-session", "bubblewrap",
)

# 彻底卸载时要显式清掉的包（含 Qt 补包、LightDM 与 bwrap）
DE_EXTRA_PKGS = (
    "openbox", "python3-pyqt6", "python3-pyqt6.qtwebengine",
    "python3-pyqt6.qtqml", "python3-pyqt6.qtwebchannel",
    "unclutter", "x11-xserver-utils", "xdotool",
    "bubblewrap",
    "lightdm", "lightdm-gtk-greeter", "liblightdm-gobject-1-0",
)

AUDIO_PKGS = ("pulseaudio", "pavucontrol", "alsa-utils")

# 1.11 及更早版本可选组件的升级清理白名单（升级安装时按依赖检查后清理）
LEGACY_OPTIONAL_PKGS = (
    "firefox-esr", "x11vnc", "novnc", "websockify",
    "python3-websockify", "fcitx5", "fcitx5-chinese-addons",
    "fcitx5-config-qt", "fcitx5-module-wayland",
    "fcitx5-frontend-gtk2", "fcitx5-frontend-gtk3",
    "fcitx5-frontend-qt5", "libfcitx5gclient2",
)

# 旧版通用桌面（1.11 及更早）残留包，仅用于卸载兜底，不参与当前安装
LEGACY_DESKTOP_PKGS = (
    "xfce4", "xfce4-goodies", "fcitx5-pinyin", "fonts-wqy-microhei",
    "fonts-wqy-zenhei", "lxde", "lxde-core", "lxde-common", "lxpanel",
    "lxsession", "pcmanfm", "lxpolkit", "lxrandr", "lxscreenshot",
    "lxde-icon-theme", "lxde-settings-daemon", "lxqt-core", "lxqt-panel",
    "lxqt-session", "lxqt-config", "lxqt-sudo", "qterminal", "pcmanfm-qt",
    "plasma-workspace", "plasma-workspace-wayland", "plasma-workspace-common",
    "plasma-desktop", "kwin-x11", "kwin-common", "sddm-theme-breeze",
    "sddm-theme-debian-breeze", "xdg-desktop-portal-kde", "systemsettings",
    "kde-config-sddm", "gnome-session", "gnome-shell", "gnome-shell",
    "gnome-control-center", "mate-desktop-environment",
    "mate-desktop-environment-core", "mate-desktop-environment-extras",
    "kde-plasma-desktop", "gnome-core", "task-gnome-desktop", "gnome-colors",
    "gnome-disk-utility", "gnome-system-tools", "xfwm4", "xfdesktop4",
    "xfce4-panel", "xfce4-session", "xfce4-settings", "xfce4-terminal",
    "xfce4-notifyd", "xfce4-helpers", "xfce4-appfinder", "thunar",
    "thunar-data", "thunar-volman",
)

# panel.py purge-plan 的输出（当前安装会装上的桌面/声音/补包）
PURGE_PKGS = tuple(dict.fromkeys(TV_DE_PKGS + AUDIO_PKGS + DE_EXTRA_PKGS))

# 卸载脚本在 panel.py 不可用时的兜底清单（比 PURGE_PKGS 多历史残留）
PURGE_FALLBACK_PKGS = tuple(dict.fromkeys(
    PURGE_PKGS + LEGACY_OPTIONAL_PKGS + LEGACY_DESKTOP_PKGS))

# ======================================================================
# P1：离线 deb 清单
# ======================================================================
BUNDLE_DEBS_DIRNAME = "bundle/debs"
BUNDLE_DEBS_MANIFEST_NAME = "debs.sha256"

# ======================================================================
# P1：版本基线（laomi / kankan 真机 dpkg 实测，2.7.113 复核；安装包表并集 + 硬依赖 mpv）
# 键是 Debian 包名，值是真机基线版本；deps --json 会对比已装版本。
# ======================================================================
BASELINE_PKGS = {
    "accountsservice": "22.08.8-6",
    "alsa-utils": "1.2.8-1",
    "bubblewrap": "0.8.0-2+deb12u1",
    "dbus-user-session": "1.14.10-1~deb12u1",
    "dbus-x11": "1.14.10-1~deb12u1",
    "lightdm": "1.26.0-8+deb12u1",
    "liblightdm-gobject-1-0": "1.26.0-8+deb12u1",
    "lightdm-gtk-greeter": "2.0.8-2+b1",
    "mpv": "0.35.1-4",
    "openbox": "3.6.1-10",
    "pavucontrol": "5.0-2",
    "pulseaudio": "16.1+dfsg1-2+b1",
    "python3-pyqt6": "6.4.2-1",
    "python3-pyqt6.qtqml": "6.4.2-1",
    "python3-pyqt6.qtwebchannel": "6.4.2-1",
    "python3-pyqt6.qtwebengine": "6.4.0-1",
    "unclutter": "8-25",
    "x11-xserver-utils": "7.7+9+b1",
    "xdotool": "1:3.20160805.1-5",
    "xorg": "1:7.7+23",
}

# ======================================================================
# P2：随包第三方组件来源与许可（与实际文件、licenses/ 文本一一对应）
# ======================================================================
THIRD_PARTY = (
    {
        "id": "pypinyin",
        "name": "pypinyin",
        "version": "0.55.0",
        "license": "MIT",
        "source": "https://github.com/mozillazg/python-pinyin",
        "files": "server/voice-assets/pinyin",
        "license_files": ("server/voice-assets/licenses/pypinyin-MIT.txt",),
        "usage": "汉字转带声调拼音，喂 espeak-ng 合成中文回应语",
    },
    {
        "id": "espeak-ng",
        "name": "espeak-ng",
        "version": "1.51+dfsg-10+deb12u2",
        "license": "GPL-3.0-or-later",
        "source": "https://github.com/espeak-ng/espeak-ng",
        "files": "server/voice-assets/tts",
        "license_files": (
            "server/voice-assets/licenses/espeak-ng-GPL-3.txt",
            "server/voice-assets/licenses/espeak-ng-copyright.txt",
        ),
        "usage": "离线机械音（唤醒回应语 / AI 朗读兜底）；含数据与 libespeak-ng",
    },
    {
        "id": "pcaudiolib",
        "name": "pcaudiolib（libpcaudio）",
        "version": "1.2-2",
        "license": "GPL-3.0-or-later（部分 BSD-3-Clause）",
        "source": "https://github.com/espeak-ng/pcaudiolib",
        "files": "server/voice-assets/tts/lib/libpcaudio.so.0*",
        "license_files": (
            "server/voice-assets/licenses/pcaudiolib-GPL-3.txt",
        ),
        "usage": "espeak-ng 运行时音频输出依赖",
    },
    {
        "id": "libsonic",
        "name": "sonic（libsonic）",
        "version": "0.2.0-12",
        "license": "Apache-2.0",
        "source": "https://github.com/waywardgeek/sonic",
        "files": "server/voice-assets/tts/lib/libsonic.so.0*",
        "license_files": (
            "server/voice-assets/licenses/sonic-Apache-2.0.txt",
        ),
        "usage": "espeak-ng 变速合成依赖",
    },
    {
        "id": "cffi",
        "name": "cffi",
        "version": "2.1.1",
        "license": "MIT-0",
        "source": "https://github.com/python-cffi/cffi",
        "files": "server/voice-assets/voice-py/cffi",
        "license_files": (
            "server/voice-assets/licenses/cffi-MIT-0.txt",
        ),
        "usage": "vosk 运行时调用的 C 扩展（_cffi_backend 为 cp311/amd64）",
    },
    {
        "id": "pycparser",
        "name": "pycparser",
        "version": "3.12",
        "license": "BSD-3-Clause",
        "source": "https://github.com/eliben/pycparser",
        "files": "server/voice-assets/voice-py/pycparser",
        "license_files": (
            "server/voice-assets/licenses/pycparser-BSD-3-Clause.txt",
        ),
        "usage": "cffi 解析 C 声明依赖",
    },
    {
        "id": "srt",
        "name": "srt",
        "version": "3.5.3",
        "license": "MIT",
        "source": "https://github.com/cdown/srt",
        "files": "server/voice-assets/voice-py/srt.py",
        "license_files": (
            "server/voice-assets/licenses/srt-MIT.txt",
        ),
        "usage": "vosk 运行时 import 的字幕格式依赖",
    },
    {
        "id": "tqdm",
        "name": "tqdm",
        "version": "4.70.1",
        "license": "MPL-2.0 AND MIT",
        "source": "https://github.com/tqdm/tqdm",
        "files": "server/voice-assets/voice-py/tqdm",
        "license_files": (
            "server/voice-assets/licenses/tqdm-MPL-2.0.txt",
        ),
        "usage": "vosk 运行时 import 的进度条依赖",
    },
)

# P2：开发 / 测试依赖（不进装机包，与运行期台账分开）
DEV_DEPS = (
    {"name": "pytest", "use": "tests/ 自动化测试"},
    {"name": "Pillow（PIL）", "use": "tools/make_pet_*.py 生成桌宠素材"},
    {"name": "numpy", "use": "tools/ 素材/分析脚本（运行期为软依赖）"},
    {"name": "PyQt6 + QtWebEngine", "use": "skills/ 磁贴预览脚本、本地 GUI 工具"},
)
