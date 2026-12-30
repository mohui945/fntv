# coding: utf-8
"""运行时依赖台账（机器可读版）。只放数据，不写检查逻辑。

检查实现在 app/server/panel_deps.py（命令行 `panel.py deps`、/api/status 的
deps 摘要）。人读版在 docs/dependencies.md，两处必须同步改。

当前口径（2.7.144+ 包用户架构）：
- 应用不执行 apt、不依赖系统 Xorg / Openbox / LightDM / mpv；
- 桌面运行环境统一随 FPK 携带在 app/vendor（cage/Xwayland、Qt6、PyQt6、
  mpv、PulseAudio、X11 工具等）；语音资产在 app/server/voice-assets；
- 宿主基础只保证系统 Python 解释器与 fnOS 自身接口，少量可选 Python 模块
  （cryptography / Xlib / numpy）缺失时走降级路径。

字段说明：
  id         短标识（唯一）
  name       给人看的名字
  hard       True = 缺了整个功能不可用 / 拒绝运行；False = 有降级路径
  kind       "python"  系统 Python 解释器
             "vendor"  随包 vendor 文件（paths 相对 APPDEST；executable=True 查可执行位）
             "bundle"  随包资源（path 相对 APPDEST；deploy 为装机后的部署副本）
             "sys-py"  宿主系统可选 Python 模块（module）
             "system"  宿主文件（只记录，不修复；当前无活动条目）
  what       用途
  paths      随包文件路径列表（kind=vendor）
  executable 是否要求 paths 全部可执行（kind=vendor）
  path       相对 APPDEST 的文件路径（kind=bundle）
  deploy     装机后部署副本（kind=bundle，任一存在即可）
  module     要 import 的模块名（kind=sys-py）
  min        最低 Python 版本（kind=python）
  baseline   随包/宿主验证过的版本
  missing    缺失时的可见后果
  note       补充说明
"""

VERIFIED_AT = "2.7.172"
VERIFIED_ON = "momo / laomi（fnOS x86_64，run-as=package）"
VERIFIED_DATE = "2026-12-22"

# 随包 vendor 依赖的固定构建/供应链基线（数据副本；权威锁定文件为
# tools/vendor_baseline.json，构建时由 tools/prepare_vendor.py 与
# tools/vendor_lock.py 强制校验，不一致直接失败）。
VENDOR_BASELINE = {
    "schema": 1,
    "source": "tools/vendor_baseline.json",
    "package_copy": "vendor-baseline.json",
    "host": {
        "os": "debian", "release": "12", "codename": "bookworm",
        "arch": "amd64", "libc": "2.36", "python": "3.11",
    },
    "manifest": "vendor/VENDOR_MANIFEST.json",
    "sbom": "vendor/SBOM.cdx.json",
    "notices": "THIRD_PARTY_NOTICES.md",
    "license_dir": "vendor-licenses",
    "sbom_format": "CycloneDX 1.5",
    "note": "根 LICENSE 的 MIT 仅覆盖项目原创源码，不覆盖随包第三方组件",
}

DEPS = (
    # ---------------------------------------------------------- 硬依赖
    {
        "id": "python3",
        "name": "Python 3.11（系统解释器）",
        "hard": True,
        "kind": "python",
        "what": "面板、启动器、原生应用的系统解释器；随包 PyQt6/cffi 扩展为 cp311/amd64 ABI",
        "min": (3, 11),
        "baseline": "3.11（fnOS 自带 /usr/bin/python3）",
        "missing": "全部 Python 进程无法启动；随包扩展需按 Python ABI 重新打包",
    },
    {
        "id": "bwrap",
        "name": "bubblewrap 插件沙箱（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/bin/bwrap"],
        "executable": True,
        "what": "插件子进程隔离（2.7.35 起 fail-closed）与包用户私有 runtime 命名空间",
        "baseline": "0.8.0-2+deb12u1（随包）",
        "missing": "插件全部拒跑；bwrap 私有运行时无法挂载，桌面/面板无法启动",
    },
    {
        "id": "mpv",
        "name": "mpv 播放器（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/bin/mpv"],
        "executable": True,
        "what": "影视TV / 直播 / 音乐TV / 文件管理视频播放（--wid 内嵌，VA-API 硬解）",
        "baseline": "0.35.1（随包）",
        "missing": "原生播放器起不来，视频/直播/音乐无法播放",
    },
    {
        "id": "pyqt6",
        "name": "PyQt6（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/python/PyQt6/QtCore.abi3.so",
                  "vendor/python/PyQt6/QtGui.abi3.so",
                  "vendor/python/PyQt6/QtWidgets.abi3.so"],
        "what": "启动器、影视TV、音乐TV 的界面框架",
        "baseline": "6.4.2（随包）",
        "missing": "启动器与原生应用无法启动（面板 HTTP 不依赖 Qt）",
    },
    {
        "id": "display-session",
        "name": "cage + Xwayland 显示会话（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/bin/cage", "vendor/bin/Xwayland"],
        "executable": True,
        "what": "包用户直接接管 DRM/KMS，提供 Wayland 合成与 X11 兼容层（2.7.144 替代 Xorg/Openbox/LightDM）",
        "baseline": "随包（2.7.144 起）",
        "missing": "桌面无法启动，显示器停在控制台或黑屏",
    },
    {
        "id": "x11-tools",
        "name": "X11 工具（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/bin/xdotool", "vendor/bin/xrandr", "vendor/bin/xset",
                  "vendor/bin/unclutter", "vendor/bin/xprop",
                  "vendor/bin/xwininfo", "vendor/bin/xdpyinfo"],
        "executable": True,
        "what": "遥控按键注入、窗口焦点与叠放、分辨率切换、DPMS 息屏、隐藏鼠标指针",
        "baseline": "随包（xdotool 3.20160805 / x11-xserver-utils 7.7）",
        "missing": "遥控器按键/焦点链路、分辨率切换或息屏控制失效",
    },
    {
        "id": "pulseaudio",
        "name": "PulseAudio（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/bin/pulseaudio", "vendor/bin/pactl", "vendor/bin/parecord", "vendor/bin/paplay"],
        "executable": True,
        "what": "随包音频服务、模块与 alsa-mixer profile-sets；输出切换、音量、静音、录音（parecord）与播放（paplay）",
        "baseline": "16.1（随包）",
        "missing": "没有声音输出，音量键/静音与语音录音失效",
    },
    {
        "id": "alsa-utils",
        "name": "ALSA 工具（随包）",
        "hard": True,
        "kind": "vendor",
        "paths": ["vendor/bin/amixer", "vendor/bin/aplay", "vendor/bin/arecord"],
        "executable": True,
        "what": "3.5mm 插孔检测、麦克风采集增益、声卡能力探测与录音",
        "baseline": "1.2.8（随包）",
        "missing": "插孔判断失效可能无声；麦克风增益与录音异常",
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
        "note": "仓库 app/server/voice-assets/pinyin/，装机后部署到 runtime/share/fnos-tv/pinyin",
    },
    {
        "id": "espeak-ng",
        "name": "espeak-ng（随包）",
        "hard": False,
        "kind": "bundle",
        "path": "server/voice-assets/tts/espeak-ng",
        "deploy": "/usr/local/share/fnos-tv/tts/espeak-ng",
        "what": "离线机械音：唤醒回应语、AI 回答朗读（克隆声线不可用时的兜底）",
        "baseline": "1.51+dfsg-10+deb12u2（随包副本）",
        "missing": "回应语/机械音朗读跳过，不影响语音识别与指令执行",
        "note": "vendor/bin/espeak-ng 也随包提供；voice-assets/tts 带独立数据与依赖库",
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
        "note": "含 _cffi_backend.cpython-311-x86_64-linux-gnu.so，绑定 CPython 3.11 + amd64",
    },
    {
        "id": "edge-tts",
        "name": "edge-tts 播音腔运行时（随包）",
        "hard": False,
        "kind": "bundle",
        "path": "server/voice-assets/edge-tts/bin/python",
        "deploy": "/usr/local/share/fnos-tv-voice/edge-tts/bin/python",
        "what": "微软神经语音的播音腔合成运行时（edge-tts 7.4.2 + aiohttp 等依赖，CPython 3.11/amd64）",
        "baseline": "edge-tts 7.4.2 / aiohttp 3.14.5（随包，使用系统 /usr/bin/python3.11）",
        "missing": "回答语音与唤醒回应语退回 espeak-ng 机械音",
        "note": "仓库 app/server/voice-assets/edge-tts/，装机后部署到 runtime/share/fnos-tv-voice/edge-tts",
    },
    {
        "id": "websockets",
        "name": "websockets（随包）",
        "hard": False,
        "kind": "vendor",
        "paths": ["vendor/python/websockets/__init__.py"],
        "what": "fnOS 登录与 CDP 取会话 cookie 的 WSS 客户端（2.7.164 起随包，修复新机静默登录失败）",
        "baseline": "10.4（随包，纯 Python）",
        "missing": "面板/相册/launcher 登录 NAS 静默失败（相册 502 / 影视无 token）",
        "note": "宿主基础镜像不保证有 python3-websockets，不再作为系统依赖",
    },
    {
        "id": "ffmpeg",
        "name": "ffmpeg / ffprobe（随包）",
        "hard": False,
        "kind": "vendor",
        "paths": ["vendor/bin/ffmpeg", "vendor/bin/ffprobe"],
        "executable": True,
        "what": "TTS 音频转码、WebP 封面兜底；视频解码由随包 mpv 自带库负责",
        "baseline": "Debian 12 官方 ffmpeg 7:5.1.9-0+deb12u1（随包，固定 hash 的 .deb 提取）",
        "missing": "TTS 机械音转码与 WebP 封面兜底失效，视频播放不受影响",
    },
    {
        "id": "python3-xlib",
        "name": "python3-xlib（宿主可选）",
        "hard": False,
        "kind": "sys-py",
        "module": "Xlib",
        "what": "查找 mpv/原生窗口位置、设置 EWMH 窗口标志（有则用，没有走 xdotool/ctypes）",
        "baseline": "宿主可选（momo 未装）",
        "missing": "窗口堆叠/状态设置退化为 xdotool 路径，播放与遥控不受影响",
    },
    {
        "id": "python3-cryptography",
        "name": "python3-cryptography（宿主自带）",
        "hard": False,
        "kind": "sys-py",
        "module": "cryptography",
        "what": "fnOS 登录的 RSA/AES 加解密；fnOS 基础系统自带 python3-cryptography",
        "baseline": "38.0.4-3+deb12u1（momo 实测）",
        "missing": "fnOS 账号自动登录链路不可用",
    },
    {
        "id": "python3-numpy",
        "name": "python3-numpy（宿主可选）",
        "hard": False,
        "kind": "sys-py",
        "module": "numpy",
        "what": "语音识别 VAD/推理加速（可选，宿主未装则纯 Python）",
        "baseline": "宿主可选（momo 未装）",
        "missing": "语音后端退回纯 Python 路径，速度变慢",
    },
)

BY_ID = {d["id"]: d for d in DEPS}
HARD = tuple(d for d in DEPS if d.get("hard"))
SOFT = tuple(d for d in DEPS if not d.get("hard"))


# ======================================================================
# 旧 root/apt 架构的包名单、离线 deb、dpkg 版本基线已迁出到 legacy_apt.py。
# 当前运行契约不依赖这些系统包；不要在 DEPS 里再声明 /usr/bin/mpv、
# openbox、Xorg、LightDM 等旧入口。
# ======================================================================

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
    {
        "id": "edge-tts",
        "name": "edge-tts 播音腔运行时",
        "version": "7.4.2",
        "license": "LGPL-3.0-only AND MIT（内含 aiohttp/aiosignal/frozenlist/multidict/propcache/yarl Apache-2.0；certifi MPL-2.0；aiohappyeyeballs/typing_extensions PSF-2.0；attrs/tabulate MIT；idna BSD-3-Clause）",
        "source": "https://github.com/rany2/edge-tts",
        "files": "server/voice-assets/edge-tts",
        "license_files": (
            "server/voice-assets/licenses/edge-tts-edge_tts-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-edge_tts-gpl-3.0.txt",
            "server/voice-assets/licenses/edge-tts-aiohttp-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-aiohappyeyeballs-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-aiosignal-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-attrs-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-certifi-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-frozenlist-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-idna-LICENSE.md",
            "server/voice-assets/licenses/edge-tts-multidict-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-propcache-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-propcache-NOTICE.txt",
            "server/voice-assets/licenses/edge-tts-tabulate-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-typing_extensions-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-yarl-LICENSE.txt",
            "server/voice-assets/licenses/edge-tts-yarl-NOTICE.txt",
        ),
        "usage": "播音腔回答语音 / 唤醒回应语（需联网访问微软 TTS 服务）；同时保留 espeak-ng 离线机械音兜底",
    },
)

# P2：开发 / 测试依赖（不进装机包，与运行期台账分开）
DEV_DEPS = (
    {"name": "pytest", "use": "tests/ 自动化测试"},
    {"name": "Pillow（PIL）", "use": "tools/make_pet_*.py 生成桌宠素材"},
    {"name": "numpy", "use": "tools/ 素材/分析脚本（运行期为软依赖）"},
    {"name": "PyQt6", "use": "skills/ 磁贴预览脚本、本地 GUI 工具"},
)
