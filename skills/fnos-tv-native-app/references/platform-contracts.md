# fnOS 电视桌面（fnos-tv-desktop）平台契约

本文件是「飞牛电视桌面」这台机器的真实运行方式，来自真机实测（fnOS + fnos-tv-desktop 2.7.215，
包用户模式 `run-as: package` + 随包 vendor）。写原生电视应用前必须先读完这一份。

## 1. 会话链路与进程树

当前桌面包以**包用户**运行，不依赖 root、真实 systemd、LightDM、Xorg 或 openbox：

```
应用中心（系统服务）
└─ cmd/main start → TRIM_APPDEST/server/fnos_tv_bundle.py（包用户守护进程）
   ├─ panel.py serve --port 18620（bwrap 内运行，管理面板 + 设置接口）
   └─ bwrap 私有命名空间
      └─ cage -d -- /usr/local/bin/fnos-tv-session
         └─ Xwayland（DISPLAY=:0）→ fnos-tv-launcher（Python3 + Qt6）
            ├─ fntv-remote.service（18690 遥控代理）
            ├─ fntv-side@live|album|files|guangya.service（8765/8766/8768/8767）
            ├─ fntv-voice@wake|asr.service（wake / ASR，unix socket /tmp/fnos-tv-asr-<uid>.sock）
            └─ QProcess 前台拉起 tv_apps.json 里的 native `cmd` ← 你的应用在这里
```

- `cage` + `Xwayland` 由随包 `vendor/bin/cage`、`vendor/bin/Xwayland` 提供，包用户直接接管 DRM/KMS；
  不再经过 Xorg/LightDM/openbox。X11 应用仍通过 `DISPLAY=:0` 工作，但必须在 `join-groups` 里按需声明
  `video`、`render`、`audio`、`input`（桌面包 `fnos-desktop` 当前已加入四组；`input` 只用于启动器读
  `/dev/input` 的遥控语音键，普通原生应用不需要读 `/dev/input`）。
- 语音/音量浮层现在是桌面级公共样式：语音提示由随包 Wayland ARGB 小程序
  `app/bin/fnos-voice-overlay`（运行时部署到 `/usr/local/bin/fnos-voice-overlay`，cage 按 app_id
  `fnos-voice-overlay` 识别并底部居中、不抢焦点）绘制；音量/静音提示统一走 `tv_volume_osd.py`
  （运行时 `/usr/local/bin/tv_volume_osd.py`，`VolumeCard` / `paint_volume_card`，居中圆角卡片 +
  橙色进度条）。第三方应用不要另起窗口抢这两个浮层。
- `fnos_tv_bundle.py` 会用 `bwrap` 把 `$TRIM_PKGVAR/runtime/` 挂到代码历史兼容的路径
  （`/usr/local/bin`、`/usr/local/share/fnos-tv*`、`/var/lib/fnos-tv`、`/run/fntv`、`/run/user`、`/tmp`），
  因此运行时看到的路径不一定是宿主真实路径；排查时用宿主 `$TRIM_PKGVAR/<...>` 对应。
- 会话里的 `systemctl --user` 是 bwrap 内提供的**最小兼容 shim**（pid 文件托管内部服务），不是宿主机真实 systemd；
  不要尝试创建 `/etc/systemd/system/*.service` 或 `systemctl enable/start` 系统单元。
- 2.7.83 起的 `fntv-privd` 特权服务、`/run/fntv-privd/privd.sock` 属于旧 root 架构，2.7.140/2.7.144 已移除；
  面板与桌面都在包用户下运行，不再有 root 常驻 helper。
- 包用户 HOME 可能是 `/vol1/@apphome/fnos-desktop`（宿主 `/home/fnos-desktop` 不存在）；
  `fnos_tv_bundle.package_env()` 注入 `HOME`、`TRIM_APPDEST`、`TRIM_PKGVAR`、`TRIM_PKGETC`、`FNOS_TV_VENDOR`、
  `PATH`（前置 `vendor/bin`）、`LD_LIBRARY_PATH`、`PYTHONPATH`、`QT_PLUGIN_PATH`、`QTWEBENGINE*` 等。

要点：

- 你的应用由**启动器子进程**方式拉起，工作目录/环境继承启动器（`DISPLAY=:0`、
  `XDG_RUNTIME_DIR=/run/user/<uid>`、`PATH` 已包含随包 `vendor/bin`）。
- 启动器拉你之前会：停掉自己的语音扫描、按「显示模式」定档（2.5.1 起只在当前刷新 <50Hz
  时才降到 1080p60，≥50Hz 保持原档，见第 9 节）、盖一层黑幕等你窗口映射后收起；你退出后它
  `show()` 回首页、按同一条规则恢复桌面档位、收尸。
- 所以：**进程活着 = 应用在前台**。没有「退到后台」这回事，也不要 fork 常驻。
- 独立第三方 FPK 的网页设置服务由它自己的包用户运行，与 `fnos-desktop` 拉起的原生端不是同一个包用户；
  配置共享不要假设 `~/.config` 相同，见 `references/fpk-contracts.md` §5/§9。

## 2. 三种应用形态

| type | 数据 | 谁渲染 | 典型用途 |
|------|------|--------|----------|
| `native` | `cmd` 绝对路径 | 你的进程自己建窗 | PyQt6/mpv 自绘的高性能应用（影视TV、直播、音乐TV） |
| 网页 (`url`) | `url`（可含 `{nas}`/`{nashost}` 占位） | 启动器内嵌 QtWebEngine | 已经有 Web UI 的服务（相册、文件、面板） |
| `voice` | 无 | 启动器语音浮层 | 语音入口 |

`native` 条目**必须有 `cmd`**；`url` 条目**必须有 `url`**。name 就是桌面上显示的文字。
内置应用清单的唯一来源是 `app/lib/fntv_contracts/apps.py`（影视TV `/usr/local/bin/fnos-tv-media-run`、
直播 `/usr/local/bin/fnos-tv-live-native`、相册/文件/光鸭/面板走本地端口）。音乐TV 自 2.7.106 起
并入桌面包随包分发（`/usr/local/bin/fn-music-tv-run`，不再单独发 fpk）。这些 `/usr/local/bin/...`
是**桌面 bwrap 运行时内的路径**（宿主在 `$TRIM_PKGVAR/runtime/bin` 映射），不是宿主机要求 root 建的软链。

渲染分工（2.7.84 起）：桌面**自有站点**（影视 `/v/`、相册 8766、文件 8768）里的直链
视频，页面一 `play` 就由桌面 mpv 叠层接管，页面只留列表/UI；`blob:` 仍走原嗅探器。
第三方应用的端口不在 `nav.py` 站点表里，行为不变（还是页面自己放）。所以：
**做视频优先用 native + mpv**；若确实要用网页承载，别指望桌面替你接管播放器。

`8765` 只剩直播后端的 `/api/channels`、`/api/config`，网页版直播 UI 已在 2.7.85 退役；
`/`、`/index.html`、`/player.html` 回 410 JSON。不要把它当可嵌入页面。

## 3. 磁贴数据模型（`tv_apps.json`）

真实文件：包用户配置目录 `TRIM_PKGETC/tv_apps.json`（宿主典型 `/vol1/@appconf/fnos-desktop/tv_apps.json`，
  桌面运行时内兼容路径 `/var/apps/fnos-desktop/etc/tv_apps.json`）；不是 root-only 文件，受应用私有目录权限保护
可读镜像：桌面运行时内 `/usr/local/share/fnos-tv/tv_apps.json`（0644；宿主 `$TRIM_PKGVAR/runtime/share/fnos-tv/tv_apps.json`）

```json
{
  "nas_url": "",
  "hwaccel": true,
  "home": ["音乐tv", "TVBox", "相册", "文件管理", "红果TV"],   // 首页固定 5 格
  "apps": [
    {"name": "音乐tv", "type": "native", "cmd": "/usr/local/bin/fn-music-tv-run", "icon": "music.png"},
    {"name": "相册",   "url": "http://127.0.0.1:8766/", "icon": "app_5145e5be16.png"}
  ]
}
```

- `home` 最多 5 个名字，超出截断；不在 `home` 的照样出现在「全部应用」列表。
- `icon` 是 `/usr/local/share/fnos-tv/assets/` 下的文件名（相对名），不是绝对路径。
- **磁贴图标别用 `icon-install.png`**：应用中心每个应用目录下有 `icon.png`（干净）和
  `icon-install.png`（198px，右下角烘着一个绿色「下载箭头」角标，表示「可安装」）。
  直接拷 `icon-install.png` 当磁贴图标，会和真正装好的应用并排出现，看着像没装
  （2.4.10 之前影视TV/相册就是这个错，直播是自己 PIL 画的也画了同款徽章）。要 198px
  就用 `icon.png` 放大（LANCZOS + 轻锐化），别去抠角标——角标压在图形上，抠完边缘是残的。
- 换图标后电视上还是旧图：查 `ensure_tv_assets()` 的部署判据（2.4.10 起按 `filecmp`
  内容比对，之前只比 `getsize`，同尺寸同字节数的新图永远不部署）。
- **面板 GET 去重坑**：`GET /api/tv-apps` 和启动器都按 `url` 去重，`native` 条目没有
  `url`（key 恒为空串），所以面板 GET 只返回**第一个** native 条目。直接拿 GET 结果回写
  会真删掉第二个及以后的 native 磁贴。写回时必须带「完整清单」做并集
  （`tv_tile.py --merge-json /usr/local/share/fnos-tv/tv_apps.json`）。
- 磁贴只能通过**面板 API**写，不要手改 json：面板会同时更新真实文件与镜像。

### 写入方式（推荐）

```bash
python3 scripts/tv_tile.py --panel http://127.0.0.1:18620 \
  --name "音乐tv" --cmd /usr/local/bin/fn-music-tv-run --icon music.png \
  --password <面板密码> --merge-json /usr/local/share/fnos-tv/tv_apps.json
python3 scripts/tv_tile.py --list --password <面板密码>          # 查看
python3 scripts/tv_tile.py --remove --name 音乐tv --password <面板密码> --merge-json ...
```

选项：`--home/--no-home`（进不进首页 5 格，默认进且排第一）、`--home-slot N`、
`--last`（追加末尾）。`/api/tv-apps` 要求 session，必须带 `--password` 或 `--cookie`。
包用户安装回调里通常没有面板登录态：磁贴注册失败只记日志、稍后由用户登录面板补登记，
**不要让注册失败导致装包失败**（旧模板把失败写 `$TRIM_TEMP_LOGFILE` 并 `exit 1` 的做法已废弃）。

## 4. 遥控链路（手机 → TV）

```
手机 App ──POST /cmd (X-Tv-Token)──▶ tv_remote_agent:18690
   ├─ key / pointer / click / scroll ──▶ xdotool ──▶ X11 ──▶ 当前焦点窗口
   └─ home / volume / voice / open / state ──▶ 启动器控制 socket（一行 JSON 进、一行 JSON 出）
```

- 按键映射（agent 侧）：`up/down/left/right` → 方向键，`ok` → Return，`back` → Escape，
  `menu` → Menu。
- **原生应用在前台时启动器是隐藏的**，所以这些键不会经过启动器：由 `xdotool` 直接打到
  焦点窗口，你的应用用普通 Qt `keyPressEvent` 就能收到 —— 前提是你**不要去
  `XGrabKeyboard`/全局抓键**，否则 xdotool 的事件会被你自己吞掉或转发错层。
- 按键去重是公共约定（2.7.181 起、真机踩过）：X 自动重复和遥控器连发都会让一次物理按下产生多个
  KeyPress。用「`_down_keys` 按下集合 + KeyRelease 后约 90ms 再移除」或等价逻辑，保证一次按下只触发
  一次动作；长按返回/OK 也不应反复触发。
- 音量键在原生应用前台时启动器**收不到**（它隐藏了）。应用必须自己处理
  `Key_VolumeUp/Key_VolumeDown/Key_VolumeMute` 以及 `XF86AudioRaiseVolume` 等 keysym，
  调 `pactl`，并把结果写 `$XDG_RUNTIME_DIR/fnos-tv-volume`，退出后启动器会恢复这个音量。
  音量提示视觉与桌面内置应用保持一致时，可复用 `tv_volume_osd.py`（由桌面启动器拉起、且
  `PYTHONPATH` 含运行时 `/usr/local/bin` 的原生进程可直接 `from tv_volume_osd import VolumeCard`；
  独立 FPK 的 webconfig/独立进程不要假设存在该模块，需自带同款实现）。
- 嵌 mpv 的窗口分层：把 mpv 放进独立的 `QWidget`（`WA_NativeWindow`，`video_host`）并放在子控件
  最底层，顶栏/底栏/时钟/音量 OSD/加载浮层放在它上面；不要周期性 `raise()` 主窗口或浮层，
  只在焦点丢失时校正一次。否则真机表现为播放中浮层闪烁、焦点被抢、遥控按键失灵。
- 遥控器「返回」键在不同遥控器上是 `Escape` 或 `XF86Back`（Qt 里是 `Key_Back`），
  必须两种都收；启动器的 `ESC_KEYS = (Escape, Back)` 与之一致。
- 根页面必须是**两次返回才退出**：第一次弹出「再按一次返回首页」并起 5 秒计时，
  5 秒内再按立即退出，5 秒到没再按也一样退出（进程结束 → 启动器 `show()` 回首页）。
  单按就退会被误触成「应用莫名消失」，只提示不超时退又会留下没出口的中间态。
- 语音键（F8 / Consumer usage 0x00CF）在 X 层根本不存在（keycode 超限被丢弃），由启动器
  在后台线程读 `/dev/input/event*`（`tv_remote_keys.py` 的 `VoiceKeyWatcher`）截获。**应用不要试图抢
  语音键**，也不要把 F8 当业务键。包用户模式下 `/dev/input` 的读权限来自 `config/privilege` 的
  `join-groups: ["input", ...]`（momo 实测 `fnos-desktop` 属于 `input` 组）；旧
  `60-fnos-tv-remote.rules`（Users 组 0640）是 root 架构遗留文件，包安装不会装到 `/etc/udev/rules.d`。

## 5. 启动器控制 socket（应用 ↔ 桌面）

路径：`/tmp/fnos-tv-ctl-<uid>`（Unix socket，QLocalServer），协议：一行 JSON 进、一行 JSON 出。
包用户模式下宿主真实路径为 `$TRIM_PKGVAR/runtime/tmp/fnos-tv-ctl-<uid>`（momo 默认 uid 999，即
`/vol1/@appdata/fnos-desktop/runtime/tmp/fnos-tv-ctl-999`）；应用在桌面会话内仍按逻辑路径连接。

请求类型（实测支持）：

| t | 参数 | 作用 |
|---|------|------|
| `state` | — | 返回 `{page, native, busy_voice}` |
| `home` | — | 立刻退回桌面首页（应用不需要自己退出） |
| `open` | `name` | 按磁贴名打开另一个应用（native 已在跑则激活窗口） |
| `volume` | `v=up/down/mute` | 走桌面音量 OSD 与全局音量 |
| `voice` / `voice_begin` / `voice_end` / `voice_text` | — / `text` | 语音入口与文本执行 |
| `pointer_mode` | `v=on/off` | 触控板模式（停/起 unclutter） |

只读 `state` 最常用；应用想在首页/设置里「打开另一个应用」时调 `open`，比自己 `spawn` 稳。
另有一组平台内部用/调试用请求：`speak`（读播报文本）、`plugin_state`（插件宿主自检）、
`voice_service`（启停 `wake`/`asr` 单元）、`wake`、`voice_error`、`pet_state` / `pet_wear`（桌宠）、
`audio_apply`。第三方应用用不到，支持的类型以启动器 `_ctl_apply` 为准。

## 6. 语音能力注册（通用接口，桌面 ≥ 2.5.0）

桌面只有一条链路：**语音键录音 → 识别成文字 → 按磁贴里的 `voice` 声明路由 → 交给应用**。
桌面不认识具体应用名，新应用装上来自己登记即可，桌面不用改代码。
（完整字段表与落地顺序见桌面仓库 `docs/voice-registry.md`。）

### 6.1 声明写在哪

`tv_apps.json` 每个磁贴条目上的 `voice` 键（镜像 `/usr/local/share/fnos-tv/tv_apps.json`，
启动器按镜像 mtime 热加载，约 3 秒生效）：

```json
"voice": {
  "v": 1,
  "kinds": ["music"],                 // 没点名的「播放歌曲」落到谁（music/video/live）
  "keywords": ["短剧", "红果"],        // 一句话含这个词就算点了这个应用
  "detect": ["fn-hongguo-tv-run"],    // 判断它现在正开着（命令行片段）
  "search": { "args": ["--search", "{q}"], "socket": "/tmp/x-{uid}.sock",
              "payload": {"query": "{q}"}, "timeout": 6 },
  "roam":   { "words": ["随便放"], "args": ["--roam"] },
  "pages":  { "favorites": { "words": ["我的收藏"], "args": ["--page", "favorites"] } }
}
```

动作（`search` / `roam` / `pages.<名>`）可选 `run`（覆盖启动命令）、`args`（模板，占位
`{q}` 查询词、`{uid}`、`{app}`）、`socket`、`http`（**只允许回环**）、`method`、`payload`、`timeout`、`words`。
落地顺序：应用在跑且有 `socket` → 推 socket；有 `http` → 请求；否则 `args`/`run` 带参启动；
没声明这个动作 → 只把应用打开（不猜）。失败且应用没开时退回带参启动。

### 6.2 安装时登记 / 卸载时撤销

```bash
/usr/local/bin/fnos-tv-voice-register register \
  --name "红果短剧 TV" --cmd "fn-hongguo-tv-run" \
  --json '{"keywords":["短剧","红果"],"search":{"args":["--search","{q}"]}}' || true
/usr/local/bin/fnos-tv-voice-register remove --cmd "fn-hongguo-tv-run" || true
```

- `--name` 或 `--cmd`（命令片段，磁贴改名也能找到）；幂等，重复登记覆盖。
- 内部先走面板 `POST /api/tv-voice`（权限类 `session_or_local`：回环且带 `X-FNTV-Local` 本机口令，
  口令在桌面运行时内 `/var/lib/fnos-tv/shared/local.token`，**不是免密**；body `{"action":"register|unregister|list"}`），
  面板没起时尝试直接改清单文件 + 0644 镜像。包用户模式下第三方独立 FPK 无权直接写桌面包的配置目录，
  通常应等桌面面板可用时走接口；注册失败带 `|| true`。
- **只认清单里已有的磁贴**：应用还没被加进桌面就登记会报错——先确保磁贴存在。
- 桌面没装/被卸时命令返回非 0，安装脚本必须 `|| true`，别让装包失败。

### 6.3 认句顺序与限制

1. 整句就是应用名 → 直接打开；2. 声明关键词（命中词最长者优先）；3. 内置意图（音量/暂停/回桌面/时间）；4. 模糊应用名。
匹配前剥句首动词（播放/打开/来/听/放/搜/找/切到…），查询词只剥「搜/找/在/里」，不剥看/听/来/去。

- 磁贴 `cmd` 必须是**可执行文件本身**，不能写成 `"/bin/bash /x.sh"`（按一个可执行 + 参数拉起，带空格会 not found）。
- `keywords` 别用单字（「歌」已被音乐tv 占）。
- socket 只允许一个监听者：先 connect 探测，连上就跳过，**不要 unlink 抢**。

### 6.4 语音入口与控制口

- 通用语音结果 socket：`/tmp/fnos-tv-voice-<uid>`
- 音乐业务 socket：`/tmp/fnos-tv-music-<uid>.sock`（收 `{"query"}` / `{"page"}` / `{"roam":true}`，回一行
  `{"ok":true,"title":"..."}` 或 `{"ok":false,"reason":"..."}`）
- 自检（不开麦克风，把文本灌进同一条链路）：控制口 `/tmp/fnos-tv-ctl-<uid>` 发
  `{"t":"voice_text","text":"红果搜赵传"}`；结果看桌面日志 `$TRIM_PKGVAR/runtime/logs/desktop.log`
  （宿主 `$TRIM_PKGVAR` 常见 `/vol1/@appdata/fnos-desktop`）中的 `[voice] 命中声明：{...}` 与
  `[tv] 启动原生应用: <cmd> ...`，或看 `$TRIM_PKGVAR/panel.log`。

## 7. 内嵌网页应用（`url` 形态）的钩子

启动器把网页装进 QtWebEngine 并注入 `tv_inject.js` / `tv_native.js`：

- 页面声明自己是应用首页：`window.__fnosTvRoot = true`（按返回直接回桌面，不再退历史）。
- 页面自定义返回：`window.__fnosTvBack = () => { ... }`。
- 播放器遥控层由 `tv_player_remote.js` 接管。

## 8. 手机 APP / FN Connect（外网遥控）

手机与电视有两条通路，电视应用只需要实现「控制 socket 里那几种 t」，协议本身由平台代理。

### 8.1 局域网：直连 18690 + UDP 发现

发现（UDP 广播 18691）：手机发 `fnos-tv-discover`，代理回一包 JSON：

```json
{"magic":"fnos-tv-here","name":"<主机名>","ip":"<电视局域网IP>","port":18690,
 "ver":"<桌面版本>","token":"<X-Tv-Token>",
 "features":["key","pointer","click","scroll","home","volume","voice","open",
             "voice_begin","voice_end","voice_text","pointer_mode"]}
```

- 回包里的 `ip` 是「按发请求那条链路反查出来的本机地址」，多网卡/VPN 不会回错。
- **token 默认不下发**：2.7.90 起按审计 F-05，回包固定带 `pair` / `need_pair`；只有先在面板
  「手机遥控配对」里打开配对窗口，回包才带 `token`（`pair:true`）并记下配对 IP，否则 `token:""`。
  窗口期内同网段可嗅探，公共 Wi-Fi 仍应关闭 18691/UDP。
- 之后所有请求带 `X-Tv-Token`；`/cmd` body ≤4KB；`/voice` 收 WAV（≤4MB）。
- 直连 18690 **不对外**，FN Connect 不反代它。

### 8.2 外网：FN Connect 只反代「应用子域」，必须走面板 /api/remote

```
https://<fnid>.fnos.net/app/<appname>/api/remote/...
                 └─ 统一网关 trim_http_cgi 按 app.sock 转发 ─▶ 面板进程
```

面板提供三个转发端点（手机不需要知道 18690 和 token）：

| 方法与路径 | 请求 | 行为 |
|-----------|------|------|
| `GET /api/remote/ping` | — | 透传 `{"t":"state"}`，返回 `page/native/busy_voice` |
| `POST /api/remote/cmd` | JSON（同 `/cmd`） | 原样转给 18690，带 `X-Tv-Token`；代理不可达回 `agent_unreachable` |
| `POST /api/remote/voice` | WAV（`audio/wav`） | 转给 18690 `/voice`，45 秒超时；错误 body 原样带回 |

面板鉴权（2.7.83 起是「一张接口权限表」`app/lib/fntv_contracts/api.py::ROUTES`，不在表里的接口直接 404）：

- 登录：`POST /login`，表单 `u=<面板账号>&p=<密码>`（不是 JSON；账号默认 `admin`）→
  `Set-Cookie: fdpwd=<token>; HttpOnly; SameSite=Strict; Max-Age=604800`，
  token 在面板进程内存里、7 天过期、改密即失效。首次安装默认账号 `admin` / 密码 `123456789`，
  不改就只给改密页；连错会限速（429）。
- 权限类：`public` / `session`（登录态）/ `session_or_local`（登录态或可信本机）/
  `admin`（登录且非转发）/ `local`（只收可信本机）。代码里 `panel_routes.Handler._route_gate`
  只做「有没有登记」（没登记 404），真正的认证在 `do_GET` / `do_POST`：`_auth_ok`（会话 cookie）
  或 `_local_api_ok`（只对 `session_or_local` / `local` 类开放，最终收在 `local_auth.trusted_local()`）。
- **磁贴接口 `/api/tv-apps` 是 `session`**：`GET`/`POST` 都必须带 `fdpwd` cookie。
  `scripts/tv_tile.py` 因此要 `--password <面板密码>`（走 /login 换 cookie）或
  `--cookie "fdpwd=..."`；不带登录态就是 401。
- 未登记的新接口是 404，不会「默认放行」。
- 跨站防护：`Origin` 与 `Host` 不一致直接 403；`POST /api/*` 必须 `Content-Type: application/json`
  （例外：`/api/remote/voice` 收 WAV，允许 `audio/wav`/`application/octet-stream`；
  `/api/tv-plugins/upload` 收 zip，允许 `application/zip` 等）。

### 8.2.1 本机调用口令（`X-FNTV-Local`）

桌面进程、插件、启动器调面板的 `session_or_local` / `local` 接口（如 `/api/app-start`、
`/api/ai/*`、`/api/tv-voice`），光「来自 127.0.0.1」已经不够，还要带口令头：

```
X-FNTV-Local: <token>
```

- 唯一权威位置（桌面运行时/包用户 namespace 内）：`/var/lib/fnos-tv/shared/local.token`（0640，属主 `fnos-desktop`；
  宿主实际在 `$TRIM_PKGVAR/runtime/var/lib/fnos-tv/shared/local.token`，常见 `/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv/shared/local.token`；
  属组由 `local_auth._shared_gid()` 决定：桌面用户在 `AppUsers` 组里就用 `AppUsers`，
  否则退回**桌面用户的主组**——fnOS 真机上是 `Users`）。
- 判定收在 `local_auth.trusted_local()` 一处：对端回环 + Host 回环 + 没有任何 `X-Forwarded-*`
  + 口令正确，四条全成立才放行。
- **读不到就是 401**，不是 403。排查顺序：用包用户身份检查运行时内 `/var/lib/fnos-tv/shared/local.token`
  的属主/属组（宿主看 runtime 目录），不要写死 root 的 `/home/<user>`；属组对不上时只有面板自己能读，
  桌面侧的本机调用会全部 401（这是真机踩过的坑）。

统一网关会把 `/app/<appname>` 前缀**原样**送到应用（trim_http_cgi 只剥 Host 不剥 Path），所以：
启动时读前缀（桌面面板用 `FNOS_TV_PATH_PREFIX`，第三方 webconfig 用 `APP_PATH_PREFIX`/配置前缀，
路由前剥掉）、HTML 里把前缀注入给前端（否则页面内相对请求全 404）。

入口注册在当前包用户架构下统一走 `ui/config` 声明，应用中心读取后自动写入内部表：
- **桌面面板自己**（18620）：`app/ui/config` 声明 `gatewaySocket`/`gatewayPrefix`，本地 TCP 端口仍监听；
  不再运行 `cmd/gateway_fix.sh`，也不再直写数据库；
- **第三方应用要外网**按 `references/fpk-contracts.md` §6：`ui/config` 声明 socket 网关式，
  Unix socket `<APPDEST>/app.sock`（建议 0600）与 TCP `service_port` 同时提供同一套路由。
  不要 `psql` 改 `appcenter`/`trim_sac`，不要 root 重启平台网关。

### 8.3 错误语义（手机端据此提示，不要吞成 500）

| 回包 | 含义 |
|------|------|
| `401 auth_required` | 面板密码未登录/过期，先 `/login` |
| `agent_unreachable` | 电视端遥控代理没在跑（桌面会话没起？） |
| `agent_http_404/401` | 代理在但不认这条请求/ token 不匹配 |
| `not_wav` / `bad_voice_body` | 语音不是 RIFF/WAVE 或超 4MB |
| `no_speech` / `voice_timeout` / `empty_text` | 识别侧失败，电视浮层同一条错误提示 |

### 8.4 对电视应用的约束

- 不要自己再开一个公网端口、也不要改 18690 的 token 逻辑：外网一律由平台面板转发。
- 应用要做的是把 `home/open/volume/voice/state` 这些 t 支持好（见第 5 节），手机按什么键都由平台翻译。
- 要在「语音换内容」里被点名（音乐换歌、影视搜索、进某个页面），按第 6 节在自己的**安装钩子**里登记 `voice` 声明（卸载钩子里撤销），不要改桌面代码。

## 9. 显示与缩放（桌面 ≥ 2.5.1）

2.5.1 起桌面不再写死 1920×1080@60，改成按显示器能力选档。

### 9.1 选档规则（`app/server/tv_display.py`）

1. 只在 **16:9** 的档位里挑；
2. 刷新率 **≥50Hz** 的里面取**面积最大**；
3. 没有 ≥50Hz 的 16:9，就取 16:9 里刷新最高的；
4. 连 16:9 都没有（4:3 / 5:4 老屏），用显示器 preferred；
5. 都选不出来就保持现状，不碰屏幕。

落地效果：4K60 屏上 3840×2160@60；**只有 4K30 的机器（HDMI 1.4 电视）自动退回 1920×1080@60**
（4K30 下光标拖影、Qt 重绘只剩十几帧）；21:9 带鱼屏取 16:9 里最大那档，不拉变形。
下 `xrandr` 时刷新率一起写上（`--mode 3840x2160 --rate 60.00`），已经在目标档位就不重复 modeset
（多切一次整屏重配置，用户看到的是「屏在晃」）。

进原生应用前后：`enter_playback_mode()` 只在当前刷新 **<50Hz** 时才降到 1080p60，≥50Hz 不动
—— 所以 4K60 机器上进出应用不再黑一下、不再换分辨率。退出时 `ensure_widescreen()`
（薄封装 `apply_display_mode`）按同一条规则回来。

### 9.2 面板覆盖与环境变量

管理面板「基础与桌面 → 显示模式」：当前档位、自动会选哪档、本机所有可选档位，
可锁定某一档或选「不调整（保持当前）」，保存即立即生效。

- 配置落盘（桌面运行时内）：`/usr/local/share/fnos-tv/display.json`（0644，`{"mode": "auto"}`；
  宿主实际在 `$TRIM_PKGVAR/runtime/share/fnos-tv/display.json`）；
  启动器启动时、3 秒后复查、退出应用回桌面时各读一次。
- 环境变量 `FNOS_TV_DISPLAY_MODE`：`auto` / `max`（=16:9 里最大）/ `off` / `3840x2160@60` / `1920x1080`。
  **优先级低于面板存的配置**；老开关 `FNOS_TV_DESKTOP_4K=1` 等价 `max`。
- 应用前台时切档：原生应用的窗口尺寸是启动那一刻定死的（影视TV 直接 `setFixedSize(w,h)`），
  不会自己重排。面板此时会回一句「xxx 还开着，退出重进才会排满新屏幕」，不假装没事。
  要自己扛住就监听 `QScreen.geometryChanged` / `screenChanged` 重建版式。

### 9.3 Qt 报的是逻辑像素（dpr 坑）

fnOS 默认 `Xft.dpi=144` → `QScreen.devicePixelRatio()=1.5`。同一块 4K 屏：

| 当前档位 | `QScreen.geometry()`（逻辑） | 物理像素 |
|----------|------------------------------|----------|
| 1920×1080 | 1280×720 | 1920×1080 |
| 3840×2160 | 2560×1440 | 3840×2160 |

所以：布局一律用 `geometry()`（逻辑）算，别读 `physicalSize`；缩放系数也别写 `width/1920`
—— 1080p 下它等于 0.667，看着「变小了」，其实是 dpr 已经替你放大过。

### 9.4 三种形态的缩放基准（2.5.1 起统一按屏高）

| 形态 | 取法 | 说明 |
|------|------|------|
| 原生 PyQt（影视TV） | `theme.set_screen(w,h)` → `scale = h/1080`（clamp 0.6~4.0），尺寸过 `T.S(px)` | 2.5.1 之前按 `w/1920` |
| 原生 PyQt（直播） | `ui_scale() = 屏高/1080`，`_px()` | 一直是按高 |
| 内嵌网页应用 | `zoomFactor = round(逻辑高/1080, 3)`（1080p→0.667，4K→1.333），`FNOS_TV_UI_ZOOM` 可覆盖 | 下限 0.5、上限 3.0 |

为什么统一按高：16:9 下按宽按高完全等价；21:9 / 4:3 下按宽算出来的界面会和桌面磁贴比例对不上，
一边偏大一边偏小。应用里所有尺寸都走 `T.S()`（设计稿 px × scale），别直接写像素。

### 9.5 性能参考（真机 27" 4K60，EDID T270LG）

全屏 QWidget 连续重绘：1080p ≈164fps，4K ≈52fps（逻辑 2560×1440，物理 3840×2160）。
真实首页还叠着图片与阴影，帧率会更低。结论：4K60 能用但有压力，
不要在全屏 widget 上做每帧全量重绘（`repaint()` 整窗），用局部 `update(rect)`。

## 10. 关键源码位置（排查时直接看）

下表的桌面运行时路径是**包用户运行环境内**的视图；源码在仓库 `app/` 或 `app/server/`。
宿主真实安装目录以 `TRIM_APPDEST` 为准（常见 `/vol1/@appcenter/fnos-desktop` 或稳定入口 `/var/apps/fnos-desktop/target`）。

| 主题 | 文件（源码在仓库 `app/`，运行时通过 `$TRIM_APPDEST` 或 bwrap 映射访问） |
|------|------|
| 包用户守护/生命周期 | `app/server/fnos_tv_bundle.py`（`start/stop/status`、`cage`/`Xwayland`、`bwrap`、最小 `systemctl` shim） |
| 启动器/键处理/拉起原生/收尸 | `fnos-tv-launcher.py`（`open_app`、`_launch_native`、`_native_finished`、`_ctl_apply`） |
| 遥控代理与 xdotool 链路 | `tv_remote_agent.py` |
| 语音键 / 音量全局抓取 | `tv_remote_keys.py`、`tv_volume.py`（唯一音量实现） |
| 公共音量 OSD / 语音浮层 | `tv_volume_osd.py`（四端统一音量卡片）、`app/bin/fnos-voice-overlay`（Wayland ARGB 语音胶囊）、`live_native.py` 的 `video_host` 分层与 `_down_keys` 按键去重 |
| 面板 HTTP / 接口路由 / 页面 | `panel.py`、`panel_routes.py`（`/api/tv-apps` 等）、`panel_static.py` |
| 会话服务定义 | `fnos_tv_svc.py`；bwrap 运行时生成最小 `systemctl` shim 管理内部单元 |
| 接口权限表 / 端口 / 应用清单 / 路径 / 依赖 | `app/lib/fntv_contracts/api.py`、`ports.py`、`apps.py`、`paths.py`、`deps.py`、`legacy_apt.py` |
| 依赖自检 | `app/server/panel_deps.py`（支持 `vendor`/`bundle`/`sys-py`，修复提示是重装应用包） |
| 网页注入 | `tv_inject.js`、`tv_native.js`、`tv_player_remote.js` |
| 显示选档 / display.json | `tv_display.py`（`pick_display_mode`、`decide`、`playback_fallback`） |
| 会话脚本 | `$TRIM_PKGVAR/runtime/bin/fnos-tv-session`（bwrap 内映射 `/usr/local/bin/fnos-tv-session`，由 bundle 生成） |
| 桌面入口配置 | `$TRIM_APPDEST/ui/config` |
| 日志（宿主） | `$TRIM_PKGVAR/panel.log`、`$TRIM_PKGVAR/install.log`、`$TRIM_PKGVAR/runtime/logs/desktop.log`、`$TRIM_PKGVAR/runtime/logs/` |
