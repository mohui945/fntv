---
name: fnos-tv-native-app
display_name: "飞牛TV原生应用"
description: 按飞牛 fnOS 电视桌面（fnos-tv-desktop）的平台约定编写/改造电视端原生应用（PyQt6/mpv），并打包成应用中心 fpk：包用户架构、随包 vendor 依赖、电视桌面磁贴注册、全部设置搬进应用中心 iframe 面板、遥控按键接管与退出、应用中心停止/升级/卸载生命周期。当用户要做飞牛电视应用、给电视应用加网页设置页、把设置挂到应用中心点图标直接打开、适配 fnos-tv 遥控或排查「只有卸载没有打开」时使用。
---

# 飞牛TV原生应用

飞牛 fnOS 电视桌面（fnos-tv-desktop）的原生应用开发与打包规范。

**架构基线：fnOS 包用户模式（`run-as: package`）+ 随包 vendor（fnos-tv-desktop 2.7.144+，当前 2.7.215）。**
不要申请 root，不要 `apt-get`，不要写 `/etc`、`/usr/local`、`/var/lib` 等系统目录，不要依赖真实 systemd。

## 先读契约（不要凭记忆写）

1. `references/platform-contracts.md` —— 包用户会话链路（cage + Xwayland + bwrap）、磁贴模型、遥控链路、启动器控制 socket、**语音能力注册（通用接口）**、网页注入钩子；第 8 节是**手机 APP 与 FN Connect**（局域网发现 18691、外网 `/api/remote/*`、面板鉴权与错误语义）。
2. `references/fpk-contracts.md` —— manifest 全字段、`run-as: package`、`vendor` 依赖、`cmd` 生命周期、统一网关声明（只改 `ui/config`，禁止直写数据库）、面板 iframe、实测坑与命令。

验收照 `references/acceptance-checklist.md` 逐条勾（A 桌面遥控 / B 面板 / C 生命周期 / D 打包 / E 语音声明 / F 显示与缩放 / G 桌面接口鉴权）。模板在 `assets/fpk-template/`，脚本：
`scripts/build_fpk.sh`（打包）、`scripts/tv_tile.py`（磁贴注册）、`scripts/verify_install.sh`（装后基础验收）。

## 平台硬约定（违反任何一条真机必坏）

| # | 约定 | 原因 |
|---|------|------|
| 1 | 应用由启动器 `QProcess` 前台拉起，**退出即回桌面**，不 fork 后台、不常驻 | 进程活着就是前台；launcher 靠进程退出判定回首页 |
| 2 | 用 Qt `keyPressEvent` 收键，**不 `XGrabKeyboard`、不抢全局键** | 手机遥控走 xdotool 打到焦点窗口，抢键会吞事件 |
| 3 | 返回键收 `Escape` + `Key_Back`(XF86Back) 两种；**根页面按两次才退出**：第一次弹「再按一次返回首页」并起 5 秒计时，5 秒内再按立即 `close()`，5 秒到没再按也 `close()` | 遥控器误触一次返回并不罕见，单按就退等于「应用凭空消失」；两次 + 超时兜底，才既防误触又保证一定有出口 |
| 3.1 | 网页型应用必须暴露 **`window.__fnosTvBack()`**（返回 true = 已处理）和 **`window.__fnosTvRoot`**（根页面）；老名字 `__tvBack` 不再被桌面认 | 桌面只按这两个名字问页面，问不到就落到浏览器历史兜底，页面里没有历史，现象就是「进了应用退不出来」 |
| 4 | **音量键应用自己处理**（`pactl`），并写 `$XDG_RUNTIME_DIR/fnos-tv-volume`；与桌面同会话时可复用共享 `tv_volume_osd.py` 的 `VolumeCard` / `paint_volume_card`（运行时 `/usr/local/bin`，由 `panel_audio.ensure_tv_volume()` 部署），不要另造全局抓键 | 原生前台时 launcher 隐藏，收不到音量键；四端（启动器/直播/音乐TV/影视TV）已统一同一套居中音量卡片 |
| 5 | 语音键（F8 / HID 0x00CF）归桌面，不劫持；包用户读 `/dev/input` 靠 `config/privilege` 的 `join-groups: ["video","render","audio","input"]`，不是 udev 规则 | X 层没有这个 keycode，由启动器读 `/dev/input`；`60-fnos-tv-remote.rules` 是旧 root 架构遗留文件，包用户模式下不安装到 `/etc/udev/rules.d` |
| 6 | 全部设置放网页面板，`ui/config` 用 `type=iframe`，页面不发 `X-Frame-Options` | 应用中心点图标直接内嵌，不用遥控器打字 |
| 7 | `manifest` 用 `install_type=package`、`ctl_stop=true`、`checkport=true`、`service_port` = 面板端口、`os_min_version=1.1.3100` | `ctl_stop` 缺失就只有「卸载」没有「打开」；`install_type=root` 是旧架构，已废弃 |
| 8 | `config/privilege` 用 `"run-as": "package"`（按需加 `join-groups`: `video`/`render`/`audio`/`input`）；**不申请 root、不装 apt、不写 `/etc`/`/usr/local`/`/var/lib`、不依赖真实 systemd** | 包用户没有系统写权限；`cmd/install_callback` 仍以包用户运行，`systemctl`/`chown`/写系统 unit 都会失败 |
| 9 | 入口壳 `readlink -f` 自定位，路径一律优先用 `TRIM_APPDEST` / `TRIM_PKGVAR` / `TRIM_PKGETC` / `TRIM_PKGHOME`；`/usr/local/bin` 的软链只能通过 `config/resource` 的 `usr-local-linker` 声明，不留同名普通文件 | 包安装路径是 `/vol1/@appcenter/<appname>`（旧 root 路径 `/usr/local/apps/@appcenter` 已废弃）；升级后真实安装目录可能变化 |
| 10 | 磁贴写回带 `--merge-json`，只走面板 API；**`/api/tv-apps` 是 session 权限，脚本必须带 `--password` 或 `--cookie`** | 没 cookie 直接 401；GET 按 url 去重，会隐藏其余 native 磁贴；包用户安装回调里通常没有面板登录态，失败只能记日志/稍后补登记，不能因此让装包失败 |
| 11 | 外网/手机远程可用：应用监听 `<APPDEST>/app.sock`（建议 0600），并在 **`ui/config`** 里声明 `gatewaySocket: "app.sock"`、`gatewayPrefix: "/app/<appname>"`、`url: "/app/<appname>/"` | 应用中心读取 `ui/config` 自动写入内部表；**禁止用 `psql` 直写 `appcenter.app_service` / `trim_sac.entry`**，也不要 root 重启网关 |
| 12 | 要被语音点名（搜索/漫游/跳页）**不改桌面代码**：磁贴上加 `voice` 声明，并调用 `fnos-tv-voice-register register/remove`（都带 `|| true`）；注册失败不得影响装包 | 桌面 2.5.0 起语音是通用接口，只按清单声明路由；包用户无权直写桌面的配置目录，走面板接口/本机口令 |
| 13 | 不写死分辨率、不写死按宽的缩放：启动读 `QScreen.geometry()`（**逻辑像素**），元素尺寸一律 `全屏高/1080` 缩放；窗口别假设 1080p | 桌面自动按「16:9 + ≥50Hz + 面积最大」选档；`Xft.dpi=144` 下 dpr=1.5，按宽算会偏大/偏小 |
| 14 | 运行依赖随包 vendor：PyQt6、QtWebEngine、mpv、cage/Xwayland、PulseAudio、X11 工具、ffmpeg、websockets 等放 `app/vendor`（或由 fnos-tv-desktop 随包提供）；**不假设系统 `/usr/bin/mpv` / 系统 PyQt6**；`install_init` 在 app.tgz 解压前执行，不能检查 `$APPDEST/vendor` | 宿主不再 apt 安装 PyQt6/mpv；当前桌面包硬依赖为随包 vendor 9 项，旧 apt 包名单只在 `legacy_apt.py` 用于卸载清理 |
| 15 | 按键要去重：用「按下集合 + Release 后约 90ms 移除」或等价逻辑，忽略 X 自动重复的 KeyPress；长按返回/OK 一次物理按下只算一次 | 2.7.181 起直播/原生播放器实机踩过 X 自动重复导致一次按键触发两次返回/切台；遥控器连发也不应重复动作 |
| 16 | 嵌 mpv 时把 mpv 放进单独的 `QWidget`（`WA_NativeWindow`，即 `video_host`）并置于子控件最底层，顶栏/底栏/OSD/加载浮层放在它上面；不要周期 `raise()` 主窗口或浮层 | 2.7.181–194 真机修复：mpv 与 Qt 浮层混在同一层会闪烁/被盖；周期 raise 会闪焦点并让播放中按键异常 |

## 落地流程（七步）

**① 定参数**：`appname`（如 `fn-xxx-tv`）、显示名、磁贴名、面板端口（18630–18699）。

已被桌面占用的端口，选之前先对照（撞上就是「打开是别人的页面」或端口起不来）：

| 端口 | 用途 |
|---|---|
| 18620 | 桌面管理面板（磁贴/安装/切换） |
| 18690 / 18691 | 手机遥控代理 / UDP 发现 |
| 18632 | 语音声明注册接口 |
| 8765 | 直播后端（仅 `/api/channels`、`/api/config`，网页 UI 已退役） |
| 8766 / 8767 / 8768 | 相册 / 光鸭 / 文件管理 |

端口表唯一权威是桌面包 `app/lib/fntv_contracts/ports.py`；语音识别 ASR **不走 TCP 端口**，
走 unix socket `/tmp/fnos-tv-asr-<uid>.sock`（桌面会话内 `fntv-voice@asr` 单元托管）。旧文档里的
「18765 ASR」、音乐TV 设置「18631」都已退役（音乐TV 自 2.7.106 起随桌面包分发，
设置也并进 18620 面板），别再用。

端口一旦定了不要改：manifest `service_port`、webconfig 默认端口、cmd/main `PORT` 必须一致；
`ui/config` 的 `url`/`gatewayPrefix` 里的 `<appname>` 必须与 `appname` 一致。

**② 搭骨架**：把 `assets/fpk-template/` 复制成项目的 `packaging/fpk/`，再写 `packaging/fpk/vars`：

```bash
APPNAME=fn-xxx-tv
DISPLAY_NAME=某某TV
TILE_NAME=某某tv
WEB_PORT=18632
MAINTAINER=你的名字
```

`app/` 至少要有 `main.py`、`webconfig.py`、`webui/index.html`；`packaging/fpk/assets/icon.png` 放 ≥256 的方形图标
（没有 Pillow 的机器需同时放 `icon_64.png`、`icon_256.png`）。原生 PyQt6/mpv 所需的库放 `app/vendor/`（`bin/`、`python/`、`lib/`、`qt6/` 等，按实际打包）。
把本技能 `scripts/build_fpk.sh` 与 `scripts/tv_tile.py` 拷到项目 `scripts/`。

**③ 写入口（`app/main.py`）**：PyQt6 全屏、`SafeApp` 兜异常、按键映射、音量、根页面退出。

```python
_KEYMAP = {
    Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
    Qt.Key.Key_Return: "ok", Qt.Key.Key_Enter: "ok", Qt.Key.Key_Space: "ok",
    Qt.Key.Key_Escape: "back", Qt.Key.Key_Back: "back", Qt.Key.Key_Backspace: "back",
    Qt.Key.Key_Menu: "menu", Qt.Key.Key_Tools: "menu", Qt.Key.Key_TopMenu: "menu",
    Qt.Key.Key_VolumeUp: "volume_up", Qt.Key.Key_VolumeDown: "volume_down", Qt.Key.Key_VolumeMute: "mute",
}
_KEYSYM = {0xFF1B: "back", 0x1008FF26: "back", 0xFF67: "menu", 0x1008FF35: "menu",
           0x1008FF13: "volume_up", 0x1008FF11: "volume_down", 0x1008FF12: "mute"}

def key_to_action(ev):
    a = _KEYMAP.get(ev.key())
    return a or _KEYSYM.get(int(ev.nativeVirtualKey()))

def go_back(self):
    if self.current_name == "home":
        self._arm_exit()             # 不 hide()；退出应用 = 回桌面
        return
    self._pop_page()

# ---- 根页面「两次返回才退出」----
EXIT_WINDOW = 5.0                    # 第一次返回后的等待窗口

def _init_exit(self):
    self._exit_armed_until = 0.0
    self._exit_timer = QTimer(self)
    self._exit_timer.setSingleShot(True)
    self._exit_timer.timeout.connect(self.close)   # 5 秒没等到第二次，也要退

def _arm_exit(self):
    if time.monotonic() < self._exit_armed_until:
        self._exit_armed_until = 0.0
        self._exit_timer.stop()
        self.close()                 # 第二次：立即退出
        return
    self._exit_armed_until = time.monotonic() + EXIT_WINDOW
    self.osd.flash("再按一次返回首页")   # 换成本应用自己的 toast/OSD
    self._exit_timer.start(int(EXIT_WINDOW * 1000))
```

提示的样式：**大号、居中偏上**（实测 34 号字、垂直位置约屏高 52%，黑底圆角、`20px 40px` 内边距），
不要右下角 20 号小 toast；提示纯文字，不要顺手画空进度条。

`_exit_timer` 的超时连 `close()` 是刻意的：只要按过一次返回，5 秒内没再按就退出。
`_exit_armed_until` 用单调时钟，不用 `QTimer` 存活来判断。

音量（前台必须自处理；`pactl` 由启动器注入的随包 vendor PATH 提供）：

```python
def handle_volume(action):
    if action == "mute":
        subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
    else:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@",
                        "+5%" if action == "volume_up" else "-5%"])
    pct = int(subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                             capture_output=True, text=True).stdout.split("%")[0].split()[-1])
    open(os.path.join(os.environ["XDG_RUNTIME_DIR"], "fnos-tv-volume"), "w").write(str(pct))
    self.osd.flash("音量: %d%%" % pct)
```

调用随包 **mpv** 时优先用 `shutil.which("mpv")`/`PATH` 中的 vendor mpv，不要写死 `/usr/bin/mpv`；
fnos-desktop 的启动环境会把 `vendor/bin` 前置到 PATH，并把 vendor 版本覆盖到部分 `/usr/bin/<tool>`。
独立第三方 FPK 则需在自己的入口壳 `bin/<appname>-run` 里把本包 `vendor/bin`、`vendor/lib`、`vendor/python` 注入环境。

需要「打开别的应用 / 回桌面 / 语音」时，调启动器控制 socket（一行 JSON）：

```python
import json, socket, os
CTL = "/tmp/fnos-tv-ctl-%d" % os.getuid()
def ctl(req):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(6); s.connect(CTL)
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
        return json.loads(s.makefile().readline() or "{}")
# ctl({"t": "open", "name": "相册"}) / ctl({"t": "state"}) / ctl({"t": "volume", "v": "up"})
```

**④ 写设置面板（`app/webconfig.py`）**：从 `assets/web-config/webconfig_skeleton.py` 复制，它做好双栈：
TCP `service_port` + `<APPDEST>/app.sock`（统一网关），并自动剥 `/app/<appname>` 前缀。
首页 GET 下发 CSRF cookie；`POST /api/save` 校验 CSRF 后写配置；`GET /api/state` 返回 200 JSON。

包用户下特别注意：
- 配置不要写死 `/home/<user>/...`。包用户的 HOME 可能是 `/vol1/@apphome/<appname>`（桌面包当前为
  `/vol1/@apphome/fnos-desktop`，`/home/fnos-desktop` 不存在）。webconfig 优先用 `TRIM_PKGETC`；
  由 fnos-desktop 启动器拉起的原生端属于 `fnos-desktop` 包用户，与独立第三方 FPK 的包用户不一定相同。
- 第三方 FPK 要把配置共享给桌面端时，放在双方可读的固定位置（如本应用 `TRIM_PKGETC` 下 0644 配置）
  或由原生端经本机 socket/API 读取；不要把 `~/.config/<appname>` 当成跨包用户必然共享。
- 保存的配置文件权限按内容敏感度收紧；模板用 0644 是为了让桌面包用户读取，敏感密钥请改走受控 API 或加密存储。
- **不要**发 `X-Frame-Options`，否则应用中心 iframe 打不开。

**统一网关声明**：不要 psql 写库。`packaging/fpk/ui/config` 里配置 `gatewaySocket`、`gatewayPrefix`
与 `url`，应用中心安装/升级时自动登记；面板进程只需同时监听 `<APPDEST>/app.sock`。

**⑤ 打包**：`bash scripts/build_fpk.sh` → `dist/<appname>.fpk`。
未签证书用 `--nosign`；`app/ui/config` 必须保留为文件（模板已生成）。
原生依赖放 `app/vendor/`，打包脚本会随 `app/` 一并收进 `app.tgz`；不要把依赖写回 apt 或系统目录。

**⑥ 安装验证**（按用户规则：测试安装必须从 Web UI 进入应用中心手动安装，禁止 SSH `dpkg` 直装）：

```bash
# 先通过 Web UI 应用中心上传 / 从 NAS 选择 fpk 手动安装；等待安装完成
bash scripts/verify_install.sh <appname> <port>
```

`verify_install.sh` 只读检查版本、包用户运行身份、面板 HTTP、`/api/state` 和 `app.sock`；
应用中心「停止 / 启动」请在 Web UI 验证，不得用 `appcenter-cli install-fpk` 或 `dpkg` 绕过 Web UI。

**⑦ 真机走 `references/acceptance-checklist.md`**：磁贴进入、遥控全键、音量、显示档位与缩放、退出回桌面、
应用中心「打开」内嵌面板、「停止」端口变 000、「启动」恢复 200，以及包用户/无 root 检查。

## 排查入口

| 现象 | 先看 |
|------|------|
| 应用中心只有「卸载」 | manifest `ctl_stop` 是否 true |
| 点「打开」白屏 | `ui/config` 的 `url`/`gatewayPrefix`/`gatewaySocket` 与 `appname` 是否一致、`service_port` 是否与 webconfig 端口一致；页面是否发 `X-Frame-Options` |
| 安装成功但端口 500 | 看 `$TRIM_PKGVAR/panel.log` 或 `$TRIM_PKGVAR/install.log`；`cmd/main` 是否按包用户拉起 webconfig、端口是否在听；不要查不存在的 systemd unit |
| 外网 `/app/<appname>/` 403 | `ss -xl \| grep app.sock`；`ui/config` 是否声明 `gatewaySocket`/`gatewayPrefix`；安装回调和面板是否因升级没刷新 `ui/config`；**不要**直写 appcenter/trim_sac 数据库 |
| 手机遥控局域网能用、外网不能用 | 正常：18690 不对外，外网必须走面板 `/api/remote/*` |
| 「停止」了服务还在 | `cmd/main stop` 是否停掉自己包用户的 webconfig；独立第三方 FPK 无法跨用户杀 fnos-desktop 拉起的原生实例，需靠应用自己的控制 socket/退出机制 |
| 磁贴点了没反应 | `tv_apps.json` 里 `cmd` 是否存在、可执行；入口壳是否自定位到 `TRIM_APPDEST` |
| `tv_tile.py` 回 **401** | `/api/tv-apps` 权限类是 `session`：加 `--password <面板密码>` 或 `--cookie "fdpwd=..."` |
| 调 `/api/app-start` 回 **401** | 本机接口要 `X-FNTV-Local` 头，值读桌面运行时的 `/var/lib/fnos-tv/shared/local.token`（宿主在 `$TRIM_PKGVAR/runtime/var/lib/fnos-tv/shared/local.token`）；属主 `fnos-desktop`、0640，属组按桌面用户主组/`AppUsers` 决定 |
| 磁贴点开是一行 503 / 报错页 | 磁贴指向的上游应用被应用中心停了。端口在听不代表上游活着；带 `X-FNTV-Local` 头 `POST http://127.0.0.1:18620/api/app-start {"pkg":"<包名>"}` 让面板启动，再等 socket；「端口 → 包名」登记在 `fntv_contracts/apps.py` 的 `LOCAL_PORT_PKGS` |
| 进了应用按返回没反应 | 页面钩子名字对不对：只暴露 `window.__tvBack` 的应用桌面不认，挂 `__fnosTvBack` / `__fnosTvRoot` |
| 真机报 `can't open file .../main.py` | 入口壳 APPDIR 算错或写死旧 root 路径 `/usr/local/apps/...` |
| 原生应用没有声音 / 找不到 mpv | 检查随包 `vendor/bin/mpv`、`vendor/bin/pactl` 是否存在；启动器是否把 vendor 路径注入 PATH/LD_LIBRARY_PATH；不要改用系统 apt 安装 |

日志位置：桌面 `$TRIM_PKGVAR/panel.log`、`runtime/logs/desktop.log`、`runtime/logs/` 下各服务日志（宿主 `$TRIM_PKGVAR` 常见为 `/vol1/@appdata/fnos-desktop`）；安装/生命周期日志 `$TRIM_PKGVAR/install.log`。`~/.xsession-errors` 是旧 Xorg/openbox 时代路径，不再作为主排查入口。