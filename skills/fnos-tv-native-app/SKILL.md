---
name: fnos-tv-native-app
display_name: "飞牛TV原生应用"
description: 按飞牛 fnOS 电视桌面（fnos-tv-desktop）的平台约定编写/改造电视端原生应用（PyQt6/mpv），并打包成应用中心 fpk：电视桌面磁贴注册、全部设置搬进应用中心 iframe 面板、遥控按键接管与退出、应用中心停止/升级/卸载生命周期。当用户要做飞牛电视应用、给电视应用加网页设置页、把设置挂到应用中心点图标直接打开、让应用中心「停止」真正停掉电视端进程、注册/摘除电视桌面磁贴、适配 fnos-tv 遥控或排查「只有卸载没有打开」时使用。
---

# 飞牛TV原生应用

飞牛 fnOS 电视桌面（fnos-tv-desktop）的原生应用开发与打包规范。

## 先读契约（不要凭记忆写）

1. `references/platform-contracts.md` —— 会话链路、磁贴模型、遥控链路、启动器控制 socket、**语音能力注册（通用接口）**、网页注入钩子；第 8 节是**手机 APP 与 FN Connect**（局域网发现 18691、外网 `/api/remote/*`、面板鉴权与错误语义）。
2. `references/fpk-contracts.md` —— manifest 全字段、`run-as: root`、`cmd` 生命周期、面板 iframe、实测坑与命令。

验收照 `references/acceptance-checklist.md` 逐条勾（A 桌面遥控 / B 面板 / C 生命周期 / D 打包 / E 语音声明 / F 显示与缩放 / G 桌面接口鉴权）。模板在 `assets/fpk-template/`，两个脚本：
`scripts/build_fpk.sh`（打包）、`scripts/tv_tile.py`（磁贴注册）、`scripts/verify_install.sh`（装后五项验收）。

## 平台硬约定（违反任何一条真机必坏）

| # | 约定 | 原因 |
|---|------|------|
| 1 | 应用由启动器 `QProcess` 前台拉起，**退出即回桌面**，不 fork 后台、不常驻 | 进程活着就是前台；launcher 靠进程退出判定回首页 |
| 2 | 用 Qt `keyPressEvent` 收键，**不 `XGrabKeyboard`、不抢全局键** | 手机遥控走 xdotool 打到焦点窗口，抢键会吞事件 |
| 3 | 返回键收 `Escape` + `Key_Back`(XF86Back) 两种；**根页面按两次才退出**：第一次弹「再按一次返回首页」并起 5 秒计时，5 秒内再按立即 `close()`，5 秒到没再按也 `close()` | 遥控器误触一次返回并不罕见，单按就退等于「应用凭空消失」；两次 + 超时兜底，才既防误触又保证一定有出口 |
| 3.1 | 网页型应用必须暴露 **`window.__fnosTvBack()`**（返回 true = 已处理）和 **`window.__fnosTvRoot`**（根页面）；老名字 `__tvBack` 不再被桌面认 | 桌面只按这两个名字问页面，问不到就落到浏览器历史兜底，页面里没有历史，现象就是「进了应用退不出来」（光鸭 2.3.9 真机 2026-12-08） |
| 4 | **音量键应用自己处理**（pactl），并写 `$XDG_RUNTIME_DIR/fnos-tv-volume` | 原生前台时 launcher 隐藏，收不到音量键 |
| 5 | 语音键（F8 / HID 0x00CF）归桌面，不劫持 | X 层没有这个 keycode，由启动器读 `/dev/input` |
| 6 | 全部设置放网页面板，`ui/config` 用 `type=iframe` + `port`，页面不发 `X-Frame-Options` | 应用中心点图标直接内嵌，不用遥控器打字 |
| 7 | `manifest` 的 `ctl_stop=true`、`checkport=true`、`install_type=root`、`service_port` = 面板端口 | 缺 `ctl_stop` 就只有「卸载」没有「打开」 |
| 8 | `config/privilege` 用 `run-as: root`；`cmd/install_callback` 用 `systemctl restart`，不用 `enable --now` | 否则 `systemctl` 无权、升级后旧进程占着旧路径返回 500 |
| 9 | 入口壳 `readlink -f` 自定位；`/usr/local/bin` 不留同名旧文件 | root 安装路径是 `/usr/local/apps/@appcenter/<appname>` |
| 10 | 磁贴写回带 `--merge-json`，只走面板 API；**2.7.83 起 `/api/tv-apps` 要登录态**，脚本必须带 `--password` 或 `--cookie` | 面板接口按权限表判：`/api/tv-apps` 是 session，没 cookie 直接 401；GET 又按 url 去重，会隐藏/删掉其余 native 磁贴 |
| 11 | 要外网/手机远程可用：在 `<APPDEST>/app.sock` 上监听，并把 `appcenter.app_service` 与 `trim_sac.entry` 都登记成 socket 式（安装、升级、启动后各写一次） | FN Connect 只反代「应用子域 + socket」；应用中心会把库改回端口式 → 外网 403 |
| 12 | 要被语音点名（搜索/漫游/跳页）**不改桌面代码**：磁贴上加 `voice` 声明，并在 `cmd/install_callback` 里调 `fnos-tv-voice-register register`（卸载钩子里 `remove`，都带 `|| true`） | 桌面 2.5.0 起语音是通用接口，只按清单声明路由（见 `references/platform-contracts.md` 第 6 节） |
| 13 | 不写死分辨率、不写死按宽的缩放：启动读 `QScreen.geometry()`（**逻辑像素**），元素尺寸一律 `全屏高/1080` 缩放；窗口别假设 1080p | 桌面 2.5.1 起自动按「16:9 + ≥50Hz + 面积最大」选档，4K60 屏就是 4K；`Xft.dpi=144` 下 dpr=1.5，按宽算会偏大/偏小（见 `references/platform-contracts.md` 第 9 节） |

## 落地流程（七步）

**① 定参数**：`appname`（如 `fn-xxx-tv`）、显示名、磁贴名、面板端口（18630–18699）。

已被桌面占用的端口，选之前先对照（撞上就是「打开是别人的页面」或端口起不来）：

| 端口 | 用途 |
|---|---|
| 18620 | 桌面管理面板（磁贴/安装/切换） |
| 18690 / 18691 | 手机遥控代理 / UDP 发现 |
| 18632 | 语音声明注册 |
| 8765 | 直播后端（仅 `/api/channels`、`/api/config`，网页 UI 已退役） |
| 8766 / 8767 / 8768 | 相册 / 光鸭 / 文件管理 |

端口表唯一权威是桌面包 `app/lib/fntv_contracts/ports.py`；语音识别 ASR **不走 TCP 端口**，
走 unix socket `/tmp/fnos-tv-asr-<uid>.sock`（`fntv-voice@asr.service` 托管）。旧文档里的
「18765 ASR」、音乐TV 设置「18631」都已退役（音乐TV 自 2.7.106 起随桌面包分发，
设置也并进 18620 面板），别再用。

端口一旦定了不要改：manifest、ui/config、webconfig 默认值、systemd 单元四处必须一致。

**② 搭骨架**：把 `assets/fpk-template/` 复制成项目的 `packaging/fpk/`，再写 `packaging/fpk/vars`：

```bash
APPNAME=fn-xxx-tv
DISPLAY_NAME=某某TV
TILE_NAME=某某tv
WEB_PORT=18632
MAINTAINER=你的名字
```

`app/` 至少要有 `main.py`、`webconfig.py`、`webui/index.html`；`packaging/fpk/assets/icon.png` 放 ≥256 的方形图标
（没有 Pillow 的机器需同时放 `icon_64.png`、`icon_256.png`）。把本技能 `scripts/build_fpk.sh` 与
`scripts/tv_tile.py` 拷到项目 `scripts/`（打包脚本要从那里取磁贴工具）。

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

提示的样式也有讲究：**大号、居中偏上**（实测 34 号字、垂直位置约屏高 52%，黑底圆角、`20px 40px`
内边距），而不是右下角那种 20 号小 toast——电视隔两三米看，小字等于没提示。提示纯文字，
**不要顺手画一条空进度条**（音乐TV 的 OSD 组件默认带底槽，`pct=None` 时那条空槽会被看成
「音量 0%」）。三款实测口径：红果 `show_toast(..., big=True)`、音乐 `volume_osd.flash(text, None, False, 2300)`
（组件在 `pct is None` 时不画槽）、夸克 `toast.say(text, 2300)`。

`_exit_timer` 的超时连 `close()` 是刻意的：只要按过一次返回，5 秒内没再按就退出，
不会出现「提示一闪就没了、却又退不出去」的中间态。`_exit_armed_until` 用单调时钟，
不用 `QTimer` 存活来判断，避免事件循环卡顿时窗口错位。

音量（前台必须自处理）：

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

**④ 写设置面板（`app/webconfig.py`）**：从 `assets/web-config/webconfig_skeleton.py` 复制，它已经做好双栈：
TCP `service_port` + `<APPDEST>/app.sock`（外网统一网关），并自动剥 `/app/<appname>` 前缀。
首页 GET 下发 CSRF cookie；`POST /api/save` 校验 CSRF 后写 `~/.config/<appname>/config.json`；
`GET /api/state` 返回 200 JSON（入口壳与 `cmd/main` 都拿它当健康检查）。
**不要**发 `X-Frame-Options`，否则应用中心 iframe 打不开。
要外网可用还要跑网关注册：`platform/gateway_fix.sh`（`install_callback` 已调用），
并在常驻进程启动 15 秒后补写一次（应用中心会回写成端口式）。

**⑤ 打包**：`bash scripts/build_fpk.sh` → `dist/<appname>.fpk`。
未签证书用 `--nosign`；`app/ui/config` 必须保留为文件（模板已生成）。

**⑥ 安装验证**（测试机可随意装）：

```bash
appcenter-cli uninstall <appname>        # 同 appname 已装时先卸（CLI 不支持覆盖升级）
appcenter-cli install-fpk /tmp/<appname>.fpk
sleep 5 && curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:<port>/
appcenter-cli list | grep <appname>      # 期望 running
bash scripts/verify_install.sh <appname> <port>
```

正式交付让用户在 Web UI 应用中心「手动安装」；升级同理（先卸再装，或 UI 升级）。

**⑦ 真机走 `references/acceptance-checklist.md`**：磁贴进入、遥控全键、音量、显示档位与缩放、退出回桌面、
应用中心「打开」内嵌面板、「停止」端口变 000 且电视端实例消失、「启动」恢复 200。

## 排查入口

| 现象 | 先看 |
|------|------|
| 应用中心只有「卸载」 | manifest `ctl_stop` 是否 true |
| 点「打开」白屏 | `ui/config` 的 port 与 `service_port` 是否一致；页面是否发 `X-Frame-Options` |
| 安装成功但端口 500 | `systemctl cat <appname>-web.service` 路径是否指向当前安装目录；`journalctl -u <appname>-web.service -n 40` |
| 局域网正常、外网 `/app/<appname>/` 403 | `ss -xl \| grep app.sock`；`trim_sac.entry` 的 `gateway_socket` 是否被应用中心改回空 |
| 手机遥控局域网能用、外网不能用 | 正常：18690 不对外，外网必须走面板 `/api/remote/*` |
| 「停止」了服务还在 | `cmd/main` 是否以 root 运行（`install.log` 里 `cmd[stop] uid=`）；stop 是否只停了 unit |
| 磁贴点了没反应 | `tv_apps.json` 里 `cmd` 是否存在、可执行；入口壳是否自定位 |
| `tv_tile.py` 回 **401** | 面板 2.7.83 起 `/api/tv-apps` 的权限类是 `session`：加 `--password <面板密码>` 或 `--cookie "fdpwd=..."` |
| 调 `/api/app-start` 回 **401** | 2.7.83 起本机接口要 `X-FNTV-Local` 头，值读 `/var/lib/fnos-tv/shared/local.token`（0640、属主 `fnos-desktop`、属组是**桌面用户主组**，fnOS 上是 `Users`；只有桌面用户在 `AppUsers` 组里时才用 `AppUsers`）；读不到先查 `id <桌面用户>` 与文件属组是否对得上 |
| 磁贴点开是一行 503 / 报错页 | 磁贴指向的**上游应用**被应用中心停了。端口在听不代表上游活着：壳型反代照样 listen、只回 503。壳里连不上 `app.sock` 时带 `X-FNTV-Local` 头 `POST http://127.0.0.1:18620/api/app-start {"pkg":"<包名>"}`，让面板去应用中心启动，再等 socket；「端口 → 包名」登记在桌面契约包 `app/lib/fntv_contracts/apps.py` 的 `LOCAL_PORT_PKGS`（不是启动器里的散变量）。 |
| 进了应用按返回没反应 | 页面钩子名字对不对：只暴露 `window.__tvBack` 的应用，桌面不认（见约定 3.1），要么改源码同时挂 `__fnosTvBack` / `__fnosTvRoot`，要么从 `__tvBack` 返回 true/false 兼容 |
| 真机报 `can't open file .../main.py` | 入口壳 APPDIR 算错或写死了旧安装路径 |

日志位置：`/var/apps/<appname>/var/install.log`（生命周期）、
`~/.xsession-errors` 或 `journalctl`（启动器与应用的 stdout）。
