# 运行时依赖台账

> 界面字号契约（`app/lib/fntv_contracts/typography.py`）属于随包 Python 契约，不是外部依赖；
> 各原生应用、启动器、音量 OSD、网页和注入脚本统一引用它，说明见 README「界面字号契约」。

> 机器可读版在 `app/lib/fntv_contracts/deps.py`，两处必须同步改；运行时自检在
> `app/server/panel_deps.py`。当前基线：**2.7.172**，实测于 momo / laomi
> （fnOS x86_64，包用户 `run-as=package`，2026-12-22）。

## 口径：包用户 + 随包 vendor（2.7.144 起）

- **做什么**：一份当前架构真实使用的运行依赖台账 + 只读自检（CLI、面板环境状态、
  `/api/status` 摘要），缺硬依赖时明确报出随包文件路径与后果。
- **不做什么**：不执行 apt，不修改宿主 `/usr`、`/etc`、systemd、LightDM，不要求 root；
  不把宿主是否装过 `mpv / openbox / Xorg / LightDM` 当成当前应用的运行前提。
- **为什么**：2.7.144 起桌面运行环境全部随 FPK 提供在 `app/vendor`（cage/Xwayland、
  Qt6 WebEngine、PyQt6、mpv、PulseAudio、X11 工具等）；宿主基础只保证
  `/usr/bin/python3` 解释器和 fnOS 自身接口。语音资产在 `app/server/voice-assets`。

## 自检入口

```bash
# 文本报告（人看）；缺硬依赖时退出码 1
python3 app/server/panel.py deps
python3 app/server/panel.py deps --strict

# 机器可读
python3 app/server/panel.py deps --json

# 面板状态摘要（只做存在性/find_spec，不起子进程，可每 2 秒轮询）
curl -s http://127.0.0.1:<面板端口>/api/status | python3 -c 'import json,sys;print(json.load(sys.stdin)["deps"])'
```

面板网页「环境状态」卡片显示「运行时依赖」；缺硬依赖时顶部黄条提示缺哪几项。
自检**只读**，不装包、不改配置；缺失时提示重新安装当前应用包，不再给 `apt-get` 命令。

## 一、硬依赖（缺了整个功能不可用 / 拒绝运行）

当前活动台账只有 1 个宿主依赖 + 随包运行环境：

| ID | 名称 | 来源 | 用途 | 缺失后果 |
|---|---|---|---|---|
| `python3` | Python 3.11（系统解释器） | 宿主 `/usr/bin/python3` | 面板、启动器、原生应用的系统解释器；随包 PyQt6/cffi 扩展为 cp311/amd64 ABI | 全部 Python 进程起不来；随包扩展需按 ABI 重新打包 |
| `bwrap` | bubblewrap 插件沙箱 | 随包 `vendor/bin/bwrap`（0.8.0） | 插件隔离与包用户私有 runtime 命名空间 | 插件拒跑；私有运行时无法挂载，桌面/面板无法启动 |
| `mpv` | mpv 播放器 | 随包 `vendor/bin/mpv`（0.35.1） | 影视TV/直播/音乐TV/文件管理视频播放（`--wid` 内嵌，VA-API 硬解） | 视频、直播、音乐放不了 |
| `pyqt6` | PyQt6 | 随包 `vendor/python/PyQt6`（6.4.2） | 启动器与原生应用界面 | 启动器和原生应用起不来（面板 HTTP 不依赖 Qt） |
| `display-session` | cage + Xwayland | 随包 `vendor/bin/cage`、`vendor/bin/Xwayland` | 包用户直接接管 DRM/KMS，提供 Wayland 合成与 X11 兼容层 | 桌面无法启动，显示器停在控制台/黑屏 |
| `x11-tools` | X11 工具 | 随包 `vendor/bin/{xdotool,xrandr,xset,unclutter,xprop,xwininfo,xdpyinfo}` | 遥控按键注入、窗口焦点与叠放、分辨率切换、DPMS 息屏、隐藏指针 | 遥控、焦点、分辨率或息屏控制失效 |
| `pulseaudio` | PulseAudio | 随包 `vendor/bin/pulseaudio`、`vendor/bin/pactl` + `vendor/pulse` 模块/配置 | 输出切换、音量、静音、录音 | 没声音、音量键与录音失效 |
| `alsa-utils` | ALSA 工具 | 随包 `vendor/bin/{amixer,aplay,arecord}` | 3.5mm 插孔检测、麦克风增益、声卡能力探测与录音 | 插孔判断失效可能无声，麦克风增益/录音异常 |

## 二、软依赖 / 有降级路径

| ID | 名称 | 来源 | 用途 | 缺失后果（降级） |
|---|---|---|---|---|
| `pypinyin` | pypinyin | 随包 `server/voice-assets/pinyin`（0.55.0） | 汉字转带声调拼音喂 espeak-ng | 回应语退回 espeak 直读汉字（按字母拼读） |
| `espeak-ng` | espeak-ng | 随包 `server/voice-assets/tts/espeak-ng`（1.51） | 唤醒回应语、机械音朗读 | 机械音朗读跳过，不影响识别与指令 |
| `voice-py` | voice-py | 随包 `server/voice-assets/voice-py`（cffi/srt/tqdm 等） | 面板下载的 vosk 运行时依赖 | 本地语音识别/唤醒不可用（可改 HTTP 识别） |
| `edge-tts` | edge-tts 播音腔运行时 | 随包 `server/voice-assets/edge-tts`（edge-tts 7.4.2 + aiohttp 等，约 13MB） | 播音腔回答语音/唤醒回应语（使用系统 Python 3.11） | 退回 espeak-ng 机械音 |
| `websockets` | websockets | 随包 `vendor/python/websockets`（10.4，纯 Python） | fnOS 登录与 CDP 取 cookie 的 WSS 客户端 | 面板/相册/launcher 登录 NAS 静默失败 |
| `ffmpeg` | ffmpeg / ffprobe | 随包 `vendor/bin/{ffmpeg,ffprobe}`（Debian 12 官方 `7:5.1.9-0+deb12u1`，从锁定 sha256 的 .deb 提取） | TTS 转码、WebP 封面兜底（视频解码由 mpv 负责） | TTS/封面兜底失效，视频播放不受影响 |
| `python3-xlib` | python3-xlib | 宿主可选模块（momo 未装） | 查找 mpv/原生窗口位置、设置 EWMH 窗口标志 | 退化为 xdotool/ctypes 路径，个别窗口状态可能不准 |
| `python3-cryptography` | python3-cryptography | 宿主自带（momo 实测 38.0.4） | fnOS 登录 RSA/AES 加解密 | fnOS 账号自动登录链路不可用 |
| `python3-numpy` | python3-numpy | 宿主可选模块（momo 未装） | 语音 VAD/推理加速 | 语音后端退回纯 Python，速度变慢 |

> 随包组件缺失的自检修复方式是重新安装当前 FPK；宿主可选模块缺失只记录降级，
> 不会让 `/api/status` 报「缺硬依赖」。

## 三、已退役 / 已迁出的旧契约（2.7.144 包用户改造）

以下条目已不属于当前运行项目，**不再出现在活动 `DEPS` 中**：

| 旧条目 | 为什么退役 |
|---|---|
| `openbox` | 包用户会话改用 cage + Xwayland 直接接管 DRM，不再运行 Openbox |
| `xorg` / `lightdm` | 不再以 root 配置 Xorg/LightDM 自动登录；显示由随包 cage/Xwayland 提供 |
| `picom` / `xcompmgr` | 包用户会话不启动外部合成器，浮层使用自带背景/退化方案 |
| `ffmpeg-trim`（系统占用） | 不再执行 apt，也不存在 apt-mark hold；进程内用随包 ffmpeg 覆盖 `/usr/bin/ffmpeg` 视图 |
| 旧系统二进制条目（`mpv`、`python3-pyqt6`、`python3-pyqt6.qtwebengine`、`python3-websockets`、`xdotool`、`x11-xserver-utils`、`unclutter`、`pulseaudio`、`alsa-utils`、`bubblewrap` 的 apt 来源） | 全部改为随包 `vendor` 条目；宿主是否安装不再参与判断 |

旧 root/apt 架构的包名单、离线 deb 常量已迁到
`app/lib/fntv_contracts/legacy_apt.py`，仅供旧代码路径/历史清理兼容，
不参与运行时依赖自检，也不代表当前安装流程会安装这些系统包：

| 常量 | 用途（仅历史兼容） |
|---|---|
| `TV_DE_PKGS` / `BASE_PKGS` / `DE_EXTRA_PKGS` / `AUDIO_PKGS` / `LEGACY_OPTIONAL_PKGS` | `panel.py` 旧非包用户分支的包表引用 |
| `PURGE_PKGS` / `PURGE_FALLBACK_PKGS` | 旧卸载清理兜底（`build_fpk.sh` 生成 `cmd/fntv-purge-pkgs.txt`） |
| `BUNDLE_DEBS_DIRNAME` / `BUNDLE_DEBS_MANIFEST_NAME` | 旧离线 deb 目录/清单名；当前包用户安装不使用 |

## 四、随包第三方语音资源（`app/server/voice-assets/`）

装机时由 `panel_display.py` 拷到运行时 `/usr/local/share/fnos-tv/{pinyin,tts,voice-py}` 与 `/usr/local/share/fnos-tv-voice/edge-tts`；
第三方声明 `THIRD_PARTY_NOTICES.md` 与许可证全文 `licenses/` 同时部署。
机器可读清单在 `deps.py` 的 `THIRD_PARTY`。

| 目录 / 组件 | 内容与版本 | 许可 | 上游来源 | 许可证文件（`licenses/`） |
|---|---|---|---|---|
| `pinyin/` pypinyin | 0.55.0（纯 Python，约 3.6MB） | MIT | https://github.com/mozillazg/python-pinyin | `pypinyin-MIT.txt` |
| `tts/` espeak-ng | 1.51+dfsg-10+deb12u2（Debian 12）二进制 + `data/` + `libespeak-ng` | GPL-3.0-or-later | https://github.com/espeak-ng/espeak-ng | `espeak-ng-GPL-3.txt`、`espeak-ng-copyright.txt` |
| `tts/lib/libpcaudio.so.0*` | pcaudiolib 1.2-2 | GPL-3.0-or-later（部分 BSD-3-Clause） | https://github.com/espeak-ng/pcaudiolib | `pcaudiolib-GPL-3.txt` |
| `tts/lib/libsonic.so.0*` | sonic 0.2.0-12 | Apache-2.0 | https://github.com/waywardgeek/sonic | `sonic-Apache-2.0.txt` |
| `voice-py/` cffi | 2.1.1（含 `_cffi_backend.cpython-311-x86_64-linux-gnu.so`） | **MIT-0**（MIT No Attribution） | https://github.com/python-cffi/cffi | `cffi-MIT-0.txt` |
| `voice-py/` pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser | `pycparser-BSD-3-Clause.txt` |
| `voice-py/` srt | 3.5.3 | MIT | https://github.com/cdown/srt | `srt-MIT.txt` |
| `voice-py/` tqdm | 4.70.1 | **MPL-2.0 AND MIT** | https://github.com/tqdm/tqdm | `tqdm-MPL-2.0.txt` |
| `edge-tts/` | edge-tts 7.4.2 + aiohttp/certifi 等（约 13MB，CPython 3.11/amd64） | LGPL-3.0-only AND MIT（依赖许可见 `edge-tts-*.txt`） | https://github.com/rany2/edge-tts | `edge-tts-edge_tts-LICENSE.txt` 等 16 个 |

- `voice-py/` 里带有 `vosk-0.3.45.dist-info` 元数据，但 **vosk 包代码与模型不随包**，
  由面板下载（带 sha256 校验）；其源码/许可见 https://github.com/alphacep/vosk-api 。
- **ABI 约束**：`voice-py` 里的 cffi 扩展绑定 CPython 3.11 + x86_64；Python 升到 3.12
  或换 arm64 时必须重编该 `.so`，否则本地语音识别直接失效。

## 五、外部服务 / 运行期下载（不做本机安装检查）

- **语音模型与 vosk 运行时**：由面板下载到运行时 `/usr/local/share/fnos-tv-voice`
  并校验 sha256（SenseVoice 模型、vosk 轮子/模型）；随包只带 cffi 等依赖与 espeak-ng/pypinyin。
- **AI 问答**：外部 API 由用户自填 Key；联网检索/天气走外部 HTTP 接口。
- **fnOS 系统接口**：应用中心安装/启停、DRM/KMS、音频驱动、fnOS 登录接口随系统版本走。
- **模型/wheel 下载源**：属于外部可用性风险，断网时退化为无本地语音识别，不在台账内探测。

## 六、随包 vendor 供应链与许可证合规

随包 `app/vendor` 不是从构建机任意拷贝，而是由源码仓锁定的基线可复现地生成并在打包时强校验：

| 项目 | 位置 | 作用 |
|---|---|---|
| 固定基线 | `tools/vendor_baseline.json`（包内副本 `vendor-baseline.json`） | 固定宿主 `debian 12 (bookworm) / amd64 / glibc 2.36 / CPython 3.11`；锁定约 323 个 Debian 组件版本、1466 个随包文件 sha256、342 份许可证文本 sha256、离线 .deb sha256 及项目自建组件元数据 |
| vendor 生成器 | `tools/prepare_vendor.py` | 正常构建必须与基线逐项一致（宿主指纹、包版本、每个文件/链接哈希、许可证文本哈希）；`--unlocked` 仅用于升级依赖时生成候选清单 |
| 基线工具 | `tools/vendor_lock.py` | `sync`：按候选清单刷新基线/许可证原文/`THIRD_PARTY_NOTICES.md`；`verify`：独立复核 `vendor` 文件、清单自摘要、SBOM、许可证与声明 |
| 文件清单 | `app/vendor/VENDOR_MANIFEST.json` | 本次随包文件路径、类型、来源（宿主路径或 `deb:<sha256>:<成员>`）、sha256；带 `baseline_sha256`、`manifest_sha256`、宿主指纹 |
| SBOM | `app/vendor/SBOM.cdx.json` | CycloneDX 1.5，逐组件列出 purl、版本、SPDX 许可证表达式、源码链接、许可证文本路径与组件文件聚合摘要 |
| 第三方声明 | `THIRD_PARTY_NOTICES.md`（根目录，包内 `app/THIRD_PARTY_NOTICES.md`） | 逐项列组件、版本、许可证、源码/上游、许可证原文位置；明确 MIT 仅覆盖项目原创源码 |
| 许可证全文 | `app/vendor-licenses/` | `debian/<包名>.txt`（各 Debian 包 `debian/copyright` 原文）、`common/`（Debian `/usr/share/common-licenses`）、`custom/`（cage、VA 显示入口垫片 MIT） |
| 统一依赖锁 | `deps.lock.json` | 绑定 vendor 基线、语音资源许可、开发依赖 wheel 哈希、构建工具版本（fnpack 1.3.3 / Python 3.11 / OpenSSL 3.x Ed25519）；`tools/deps_lock.py verify` 强校验，输出无时间戳 |
| 开发依赖锁 | `requirements-dev.lock` | 固定 pytest / PyQt6 / requests 及其传递依赖版本与 Linux x86_64 CPython 3.11 wheel sha256；CI 以 `--require-hashes --only-binary=:all:` 安装 |
| 发布级 SBOM | `<fpk>.cdx.json` + `<fpk>.files.json` | 构建产物旁生成：完整组件（vendor + voice-assets）与全量文件清单摘要，绑定最终 FPK 哈希与 `deps.lock.json`；详见 `docs/supply-chain.md` |
| Release 签名 | `<fpk>.sig` + `tools/release-signing-public.pem` | 独立于 fnpack 的 Ed25519 分离签名（私钥在仓库外，权限 0600）；`release_artifact.py verify --require-signature` 离线验签 |

### 固定来源与替换

- **FFmpeg / ffprobe**：使用 Debian 12 官方 `ffmpeg_7:5.1.9-0+deb12u1_amd64.deb`
  （sha256 `2ba8ead87657c123ce6de2de5ecdbc1fb4ead9a4b317b85b8ec41e16c890fe01`）内的
  `usr/bin/ffmpeg`、`usr/bin/ffprobe`，不再取 fnOS `trim` 包 mediasrv 的 ffmpeg 8.1.1
  （其 `--enable-gpl --enable-version3 --enable-nonfree` 组合不适合随本 MIT 项目再分发）；
  该 Debian 包二进制启用 `--enable-gpl`，SPDX 记为 `GPL-2.0-or-later`。
- **Xwayland**：使用 Debian 12 官方 `xwayland_2:22.1.9-1_amd64.deb`
  （sha256 `ab9234a54433c69593983ffdcd92bfe4882ff0a6302fcc1e64607da35682c631`）内的
  `usr/bin/Xwayland`，固定版本与哈希，不再运行时 `apt-get download` 或取宿主文件。
- **libstdc++ / libzmq**：fnOS `trim` 替换过系统同名库；vendor 通过 `lib_redirects`
  固定到 Debian 包文件 `/usr/lib/x86_64-linux-gnu/libstdc++.so.6.0.30`（libstdc++6，
  `GPL-3.0-or-later WITH GCC-exception-3.1`）与 `/usr/lib/x86_64-linux-gnu/libzmq.so.5.2.4`
  （libzmq5，`LGPL-3.0-or-later WITH LicenseRef-ZMQ-exception`），不再指向 trim。
- **GPU 栈（libgbm / libdrm / libva）**：不随包构建机版本。`prepare_vendor.py`
  的 `HOST_GPU_LIBS` 将这些库排除，GL/GBM/DRM 由目标机 fnOS 的 Mesa 提供；
  VAAPI 的 `libva.so.2` / `libva-drm.so.2` / `dri/*_drv_video.so` 由
  `vaapi_gpu.py` 运行时从目标机 `/usr/trim/lib/mediasrv/lib` 动态组装到
  `runtime/va-stack/`，并在子进程通过 `vaInitialize` 实测后启用。mpv 所需的
  `libva-x11.so.2` / `libva-wayland.so.2` 是仓内自建垫片
  （`tools/vendor-prebuilt/va_shim.c`，`tools/build_va_shim.sh` 构建，MIT），
  只调用 `libva-drm` 的 `vaGetDisplayDRM`，不依赖 libva 内部 ABI；换设备、
  换 CPU/GPU、升级 fnOS 后都使用目标机成套栈，不再固定 2.25。许可证原文见
  `app/vendor-licenses/custom/fnos-tv-va-shim-LICENSE.txt`。
- **cage**：仓内 `tools/cage-src/cage-0.1.4/` 修改版源码（MIT，增加息屏控制 socket）由
  `tools/build_cage.sh` 构建，许可证原文 `app/vendor-licenses/custom/fnos-tv-cage-LICENSE.txt`。

### 升级依赖流程（必须走基线）

1. 改 `tools/prepare_vendor.py` / 基线 seed / 离线 deb 后，运行
   `python3 tools/prepare_vendor.py /tmp/vendor-new --unlocked`；
2. `python3 tools/vendor_lock.py sync --vendor /tmp/vendor-new` 刷新
   `tools/vendor_baseline.json`、`app/vendor-licenses/`、`THIRD_PARTY_NOTICES.md`；
3. 正常构建 `tools/build_fpk.sh`：`prepare_vendor.py`（不带 `--unlocked`）与
   `vendor_lock.py verify` 都会强校验宿主指纹、组件版本、逐文件哈希、许可证文本哈希与
   SBOM；最终还会把 `app.tgz` 解流后逐项核对包内清单/SBOM/基线/许可证全文与文件哈希。

许可证范围：根 `LICENSE` 的 MIT 仅覆盖本项目原创源码与资源，不覆盖 Qt6 /
PyQt6、mpv、FFmpeg、PulseAudio、cage、Xwayland、bubblewrap、ALSA、X11 工具、
espeak-ng 等第三方组件（受 LGPL-3.0、GPL-2.0/3.0、BSD、MIT、Apache-2.0 等各自约束）。

完整供应链流程（`SOURCE_DATE_EPOCH` 可复现构建、两次构建对比脚本、发布 SBOM 字段、
Ed25519 密钥管理/轮换、离线验签与 CI 覆盖）见 `docs/supply-chain.md`。

## 七、开发与测试依赖（不进装机包，单列）

机器可读清单在 `deps.py` 的 `DEV_DEPS`；精确版本与 sha256 锁在 `requirements-dev.lock`
并由 `deps.lock.json` 绑定，与运行期 `DEPS` 分开，不参与装机自检。安装：
`python3 -m pip install --require-hashes --only-binary=:all: -r requirements-dev.lock`。

| 依赖 | 用途 |
|---|---|
| pytest | `tests/`（`PATH=/usr/bin:$PATH /usr/bin/python3 -m pytest -q tests`） |
| Pillow（PIL） | `tools/make_pet_*.py` 生成桌宠素材 |
| numpy | `tools/` 下的素材/分析脚本（运行时为宿主可选） |
| PyQt6 | 技能脚本 `skills/飞牛tv桌面插件/scripts/preview_tile.py` 磁贴预览、本地 GUI 工具 |

## 维护约定

1. 新增/删除运行期依赖：改 `fntv_contracts/deps.py`，同步本文件；随包二进制还要
   同步 `tools/prepare_vendor.py` 与 `tools/build_fpk.sh` 的打包必检项。
2. 真机升级验证后更新 `VERIFIED_AT` / `VERIFIED_ON` / `VERIFIED_DATE` 与各条 `baseline`。
3. 发版前在包用户运行环境里跑 `python3 app/server/panel.py deps --strict`，确认硬依赖齐全。
4. 旧 root/apt 包表只允许在 `legacy_apt.py` 里维护，不得再混入 `deps.py` 或运行自检。
5. 严禁手改 `tools/vendor_baseline.json` 里的文件哈希或跳过 `vendor_lock.py verify`；
   随包组件升级必须按上面「升级依赖流程」重锁基线并同步 `THIRD_PARTY_NOTICES.md` 与
   `app/vendor-licenses/`，新增组件须补齐 SPDX 许可证、源码链接和许可证原文。
