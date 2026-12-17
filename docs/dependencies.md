# 依赖台账

> 机器可读版在 `app/lib/fntv_contracts/deps.py`，两处必须同步改；运行时自检在
> `app/server/panel_deps.py`。基线：**2.7.113**，实测于 laomi / kankan（fnOS / Debian 12，
> x86_64，Python 3.11，2026-12-17）。

## 口径：轻量依赖治理

- **做什么**：一份声明式台账 + 装机后自检（CLI、面板环境状态、`/api/status` 摘要），
  把「代码到底缺了什么会坏、真机验证过什么版本」写清楚。
- **不做什么**：不引入 pip/poetry/uv lock，不接 Renovate/Dependabot/SCA，
  不重新 vendor 模型和 wheels，不因为台账去批量升级系统包。
- **原因**：项目约 98% 是 Python 标准库，真正的风险不是「版本漂移」，
  而是**隐形硬依赖**（bwrap）和**系统占用冲突**（ffmpeg 被 fnOS trim 占用）——
  这类问题只有装到真机上才炸，只能靠装机自检兜住。

## 自检入口

```bash
# 文本报告（人看）；缺硬依赖时退出码 1
python3 app/server/panel.py deps
python3 app/server/panel.py deps --strict

# 机器可读（给安装收尾/发版检查用）
python3 app/server/panel.py deps --json

# 面板状态摘要（只做 which/exists/find_spec，不起子进程，可每 2 秒轮询）
curl -s http://127.0.0.1:<面板端口>/api/status | python3 -c 'import json,sys;print(json.load(sys.stdin)["deps"])'
```

面板网页「环境状态」卡片会显示「运行时依赖」一行；缺硬依赖时顶部黄条提示
缺哪几项，并指向 `panel.py deps` 看修复包名。自检**只读**，不装包、不改配置。

## 一、硬依赖（缺了整个功能不可用 / 拒绝运行）

| 名称 | 来源（apt 包） | 用途 | 真机基线 | 缺失后果 |
|---|---|---|---|---|
| Python 3.11 | 系统 | 全部 Python 进程；随包 `voice-py` 扩展为 cp311/amd64 | 3.11（Debian 12） | 全部进程起不来；大版本升级需重编 cffi 扩展 |
| bubblewrap（`bwrap`） | `bubblewrap` | 插件沙箱（2.7.35 起；2.7.83 起 fail-closed） | 0.8.0-2+deb12u1 | 插件全部拒跑，面板拒绝启用，上传 409 |
| mpv | `mpv` | 影视TV/直播/音乐TV/文件管理视频播放 | 0.35.1-4 | 视频、直播、音乐放不了 |
| PyQt6 | `python3-pyqt6` | 启动器与原生应用界面 | 6.4.2-1 | 启动器和原生应用起不来（面板 HTTP 不依赖 Qt） |
| QtWebEngine（PyQt6） | `python3-pyqt6.qtwebengine` | 内嵌网页应用（相册/光鸭/登录页） | 6.4.0-1 | 网页应用不可用；Chromium 版本随包，升级要回归 |
| Openbox | `openbox` | 会话窗口管理（kiosk 去边框/叠放） | 3.6.1-10 | 会话起不来，停在登录/黑屏 |
| xdotool | `xdotool` | 遥控按键注入、窗口查找与激活 | 1:3.20160805.1-5 | 遥控器按键/焦点链路失效 |
| Xorg | `xorg` | 图形显示底座 | 1:7.7+23 | 图形界面起不来 |
| xrandr / xset | `x11-xserver-utils` | 分辨率切换、DPMS 息屏亮屏 | 7.7+9+b1 | 分辨率与息屏控制失效 |
| LightDM | `lightdm`（配 `lightdm-gtk-greeter`） | 自动登录并拉起 `fnos-tv.desktop` | 1.26.0-8+deb12u1（greeter 2.0.8-2+b1） | 不会自动进桌面 |
| unclutter | `unclutter` | 隐藏鼠标指针 | 8-25 | 画面残留指针；安装器判未装齐 |
| PulseAudio（`pactl`） | `pulseaudio` | 输出切换、音量、静音、录音 | 16.1+dfsg1-2+b1 | 没声音、音量键与录音失效 |
| ALSA 工具（`amixer`） | `alsa-utils` | 3.5mm 插孔检测、麦克风增益 | 1.2.8-1 | 插孔判断失效可能无声；麦克风增益过低 |

> 关于 **bwrap**：2.7.110 自检发现它此前没进任何安装表（真机 laomi 是被
> libwebkit2gtk 之类顺带装上的），kankan 全新精简安装后缺席、插件按 fail-closed
> 拒跑。2.7.111 起已显式加入 `BASE_PKGS` 与卸载清理表 `DE_EXTRA_PKGS`，
> 升级路径会由后台安装补齐；自检仍会在缺包的旧机器上如实提示。

## 二、软依赖 / 有降级路径

| 名称 | 来源 | 用途 | 真机基线 | 缺失后果（降级） |
|---|---|---|---|---|
| pypinyin | 随包（`app/server/voice-assets/pinyin`） | 汉字转带声调拼音喂 espeak-ng | 0.55.0（纯 Python） | 回应语退回 espeak 直读汉字（按字母拼读） |
| espeak-ng | 随包副本优先（`voice-assets/tts/espeak-ng`），系统 `espeak-ng` 兜底 | 唤醒回应语、机械音朗读 | 随包 + 系统 1.51+dfsg-10+deb12u2 | 机械音朗读跳过，不影响识别与指令 |
| voice-py（cffi/srt/tqdm 等） | 随包（`app/server/voice-assets/voice-py`） | 面板下载的 vosk 运行时依赖 | cffi 2.1.1 / pycparser 3.12 / srt 3.5.3 / tqdm 4.70.1 | 本地语音识别/唤醒不可用（可改 HTTP 识别） |
| picom | `picom` | 浮层真透明/模糊 | 9.1-1 | 退 xcompmgr；再无则抓屏磨砂（慢一点） |
| xcompmgr | `xcompmgr` | 合成器备胎 | **真机未装** | 无合成器，浮层走抓屏磨砂 |
| python3-xlib | `python3-xlib` | 查 mpv/原生窗口位置 | 0.33-2 | 退 xdotool 定位，个别覆盖层位置可能不准 |
| python3-websockets | `python3-websockets` | CDP 取会话 cookie | 10.4-1 | CDP 自动取 cookie 不可用 |
| python3-cryptography | `python3-cryptography` | fnOS 登录 RSA/AES 加解密 | 38.0.4-3+deb12u1 | fnOS 账号自动登录链路不可用 |
| python3-numpy | `python3-numpy` | 语音 VAD/推理加速 | 1:1.24.2-1+deb12u1 | 语音后端走纯 Python 路径，变慢 |

## 三、随包第三方资源（`app/server/voice-assets/`）

装机时由 `panel_display.py` 拷到 `/usr/local/share/fnos-tv/{pinyin,tts,voice-py}`；
第三方声明 `THIRD_PARTY_NOTICES.md` 与许可证全文 `licenses/` 同时部署到
`/usr/local/share/fnos-tv/`。机器可读清单位于 `deps.py` 的 `THIRD_PARTY`。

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

- `voice-py/` 里带有 `vosk-0.3.45.dist-info` 元数据，但 **vosk 包代码与模型不随包**，
  由面板下载（带 sha256 校验）；声明文件里已注明，其源码/许可见
  https://github.com/alphacep/vosk-api 。
- espeak-ng / pcaudiolib 的随包二进制取自 Debian 12 对应版本、未修改；对应源码可从
  上游仓库或 Debian 同版本源码包获取（声明里写了获取方式）。

**ABI 约束**：`voice-py` 里的 cffi 扩展是 CPython 3.11 + x86_64 编译的；
Python 升到 3.12 或换 arm64 时必须重编该 `.so`，否则本地语音识别直接失效。
另 `panel.py` 里保留 `sherpa_onnx` 残留 import 逻辑，属于旧语音后端退场遗留，不在台账内。

## 四、系统占用 / 冲突（只记录，不修复不改版本）

| 项 | 现状 | 为什么要写进台账 |
|---|---|---|
| `ffmpeg` | `/usr/bin/ffmpeg -> /usr/trim/lib/mediasrv/ffmpeg`（fnOS trim 自带 8.1.1-mediasrv） | **绝不能让 apt 升级/覆盖**：安装脚本会 `apt-mark hold`；不 hold 会撞坏 fnos 媒体服务，整条 apt 事务回滚，实测 `pulseaudio` 停在 `iU` 半安装状态 |

## 五、包名名单与离线 deb（P1 已完成）

**包名单唯一来源**是 `app/lib/fntv_contracts/deps.py`：

| 常量 | 用途 |
|---|---|
| `TV_DE_PKGS` / `BASE_PKGS` / `DE_EXTRA_PKGS` / `AUDIO_PKGS` | 安装流程的包表；`panel.py` 直接引用，不再手抄 |
| `LEGACY_OPTIONAL_PKGS` | 升级安装时按依赖检查后清理的旧可选组件白名单 |
| `PURGE_PKGS` | 彻底卸载当前安装的包清单（`panel.py purge-plan` 输出） |
| `PURGE_FALLBACK_PKGS` | 面板不可用时卸载脚本的兜底清单；`tools/build_fpk.sh` 打包时生成 `cmd/fntv-purge-pkgs.txt`，`uninstall_init` 只读这份文件 |

**离线 deb**：仓库当前 0 个 deb。以后若放入 `app/bundle/debs/*.deb`，必须同时有
`app/bundle/debs.sha256`（标准 sha256sum 格式，每行 `<sha256>  <文件名>`）：

```bash
python3 tools/bundle_debs_manifest.py --write   # 重新生成清单
python3 tools/bundle_debs_manifest.py --check   # 打包前校验（build_fpk.sh 已接入）
```

安装器的 `verify_bundle_debs()` 会逐项核对清单与 hash；清单缺失、hash 不符、
目录多出未登记文件或清单路径不合法时一律 fail-closed 拒绝使用包内 deb，
继续走在线 apt，不会把未校验的包交给 dpkg。当前无 deb 时直接跳过。

## 六、外部服务 / 运行期下载（不做本机安装检查）

- **语音模型与 vosk 运行时**：由面板下载到 `/usr/local/share/fnos-tv-voice` 并校验
  sha256（SenseVoice 模型、vosk 轮子/模型）；随包只带 cffi 等依赖与 espeak-ng/pypinyin。
- **AI 问答**：外部 API 由用户自填 Key；联网检索/天气走外部 HTTP 接口。
- **fnOS 系统接口**：应用中心安装/启停、systemd、lightdm 等系统能力，随 fnOS 版本走。
- **模型/wheel 下载源**：属于外部可用性风险，断网时退化为无本地语音识别，不在台账内探测。

## 七、开发与测试依赖（不进装机包，单列）

机器可读清单位于 `deps.py` 的 `DEV_DEPS`，与运行期 `DEPS` 分开，不参与装机自检。

| 依赖 | 用途 |
|---|---|
| pytest | `tests/`（`PATH=/usr/bin:$PATH /usr/bin/python3 -m pytest -q tests`） |
| Pillow（PIL） | `tools/make_pet_*.py` 生成桌宠素材 |
| numpy | `tools/` 下的素材/分析脚本（运行时为软依赖） |
| PyQt6 + QtWebEngine | 技能脚本 `skills/飞牛tv桌面插件/scripts/preview_tile.py` 磁贴预览、本地 GUI 相关工具 |

## 八、版本基线（P1）

`deps.py` 的 `BASELINE_PKGS` 记录 laomi / kankan（Debian 12, x86_64）实测的
系统包版本（安装包表 `TV_DE_PKGS`/`BASE_PKGS`/`DE_EXTRA_PKGS`/`AUDIO_PKGS`
并集 + 硬依赖 `mpv`；软依赖的可选系统包只在 DEPS 各条目的 baseline 里记录，
不参与基线漂移，避免没装可选件的机器误报）。`panel.py deps --json` 的深查会额外输出
`baseline_versions`（逐包 expected/installed/ok 与 drift 列表）；文本报告在
「硬依赖齐全」之后打印基线漂移。漂移**只提示不判失败**——缺硬依赖才返回 1；
升级/回归后确认新版本可用，再更新 `BASELINE_PKGS`、`VERIFIED_AT`、`VERIFIED_DATE`。

## 维护约定

1. 新增/删除一个运行期依赖：改 `fntv_contracts/deps.py`，同步本文件；
   若属于系统包，同时改包名单常数与 `BASELINE_PKGS`（只有 `deps.py` 一处）。
2. 真机升级验证后更新 `VERIFIED_AT` / `VERIFIED_ON` / `VERIFIED_DATE`、`BASELINE_PKGS` 与各条 `baseline`。
3. 发版前在真机跑一次 `python3 app/server/panel.py deps --strict`，确认硬依赖齐全。
