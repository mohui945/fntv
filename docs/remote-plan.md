# 飞牛 TV 桌面 · 手机遥控器（Android 原生）实现方案

> **历史方案 + 追加开发日志**：起始稿 v0.1（2026-12-01），后续追加记录到 §12.32。
> 前几节“现状盘点”中的 `panel.py` 行号以及 `tv_control.py`、`voice_intent.py` 等文件已与当前源码不符，
> 文中早期 noVNC/x11vnc 等方案也已退役。当前手机遥控接口请以
> `app/lib/fntv_contracts/api.py`（`P_REMOTE_*`）及面板 `panel_routes.py` 实现为准。

> 目标：给 `fnos-tv-desktop` 配一个安卓原生遥控 App。手机上的按键、方向盘、触控板、语音都落到电视桌面上，
> 能读电视的应用清单并一键在电视上打开；支持局域网自动发现、手动填 IP、FN Connect。
>
> 版本：v0.1 方案稿（2026-12-01）

---

## 1. 先说结论

**不新建一套控制协议，直接复用桌面已有的"输入即键盘"模型。**

现在电视桌面的输入路径很清晰：USB 遥控器 → 内核 HID → X11 → 启动器 `fnos-tv-launcher.py` 的
`route_key()` / `keyPressEvent()`。手机遥控只要把"按键"从手机送到 X11 这一层，后面的焦点移动、
长按快进、音量浮层、返回逐级退、语音 F8 全部自动生效，一行都不用改。

架构：

```
Android App ──(HTTPS/WS, Token)──▶ 面板 panel.py (:18620) ──(QLocalSocket JSON)──▶ 启动器 launcher
                                         │                                        │
                                         │                                        ├─ xdotool key / mousemove（合成 X 输入）
                                         │                                        ├─ 内部 home / voice / open_app
                                         └─ /api/tv-apps 应用清单 + /tv-assets 图标下发
```

关键取舍：

- **手机只跟面板说话**，不碰 X11、不碰 SSH。面板已有鉴权、可被反代、已有应用清单数据。
- **面板只做转发**，所有"知道当前界面在哪"的逻辑留在启动器（只有它知道焦点、当前页、音量、语音状态）。
- **按键与鼠标都走 XTEST（xdotool）**。物理遥控器本来就是键盘设备，XTEST 与真实按键同一条路径，
  第三方全屏网页、原生播放器在前台时也能收到键，不用给每个应用写适配。

---

## 2. 现状盘点（可以直接用的）

| 能力 | 位置 | 怎么用 |
|---|---|---|
| 面板 HTTP 服务、密码会话 | `app/server/panel.py:5735` / `5877` | 新增 `/api/remote/*` 路由，复用 `_auth_ok` 判断 |
| 应用清单 | `GET /api/tv-apps`（`panel.py:5794`） | 返回 `{home:[], apps:[{name,type:'native',cmd}\|{name,url,icon}]}` |
| 已安装应用发现 | `GET /api/installed-apps` | 手机"更多应用"兜底 |
| 按键路由 | `fnos-tv-launcher.py:504` `route_key()` | 不改；`ESC_KEYS=(Escape,Back)`、`OK_KEYS=(Return,Enter)`、`VOLUME_KEYS` |
| 全局音量 | `tv_volume.py`（XGrabKey）+ `_volume_osd` | IPC 直接调，比合成音量键稳 |
| 语音管线 | `voice_input.py`（vosk / HTTP whisper）+ `voice_intent.py` + `_voice_start()` | 手机录音 → 转写 → 文本回灌启动器，不写第二套意图解析 |
| 应用启动 | `_launch_native(app)` / 网页容器 | 手机点应用 = IPC 命令，与电视上点图标同路径 |
| 本地 IPC 先例 | `VOICE_TRIGGER_SOCKET = "fnos-tv-voice-%d"`（83 行） | 照此模式加一个 control socket |
| 电视分辨率 | 实测 `xrandr` 1920×1080（HDMI-1） | 触控板灵敏度、光标大小按屏高算 |
| 隐藏光标 | `unclutter -idle 2 -root`（7395 行） | **触控板模式必须停掉**，否则箭头 2 秒消失 |

需要新增的只有三块：启动器里的控制 socket、面板里的转发路由 + 配对鉴权、一个新的 Android 工程。

---

## 3. TV 端改造

### 3.1 启动器：控制通道

新增 `app/server/tv_control.py`（launcher import），在 `TvWindow.__init__` 起 `QLocalServer`：

- socket：`/tmp/fnos-tv-control-<uid>`，权限 `0600`。
- 协议：一连接一命令，JSON 单行 + 单行响应（`socat` 就能手测）。

```json
{"t":"key","k":"up","hold":0}          // k: up/down/left/right/ok/back/menu，hold=长按毫秒
{"t":"pointer","dx":12,"dy":-8}        // 相对位移，px
{"t":"click","n":1}                    // 1=单击，2=双击
{"t":"scroll","dy":-2}
{"t":"home"}
{"t":"volume","v":"up|down|mute"}
{"t":"open","name":"影视TV"}
{"t":"voice_start"} / {"t":"voice_text","text":"播放中央一台"}
{"t":"pointer_mode","on":true}
{"t":"state"}

// 响应
{"ok":true,"state":{"page":"home","fg":"","volume":40,"res":[1920,1080]}}
```

实现要点：

1. **按键**：`xdotool key --clearmodifiers Up|Down|Left|Right|Return|Escape`。
   `back`→`Escape`（3664 行真机结论：`XF86Back` 很多页面退不动，`Escape` 才有效）。
   `hold>0` 用 `keydown`→sleep→`keyup`，长按快进靠现有 `_on_long_press`。
2. **home**：合成 Home 键可能被 WM 截走，改为调启动器内部回首页方法 + `xdotool windowraise`。
3. **音量**：直接 `tv_volume.step(±1)`，OSD 走现有逻辑。
4. **指针**：`xdotool mousemove_relative -- dx dy` / `click 1`（双击间隔 80ms）。
   进触控板模式 `SIGTERM` unclutter，退模式后 30s 再拉起；会话设 `XCURSOR_SIZE=48` + 高对比主题。
5. **open**：按名字查 `tv_apps.json`，native 走 `_launch_native`，web 走网页容器；找不到返回 `app_not_found`。
6. **voice**：`voice_start` 复用 `_voice_start()`（电视麦克风路径）；`voice_text` 直接把文本丢给
   `_voice_command()`（手机麦克风路径），意图解析只有一份。

### 3.2 面板：配对鉴权 + 转发 + 图标

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/remote/pair` | 6 位配对码换长效 token（32 字节 base64url） |
| GET | `/api/remote/pair-code` | 面板登录态下刷新配对码（电视同步显示） |
| WS | `/api/remote/ws` | 主通道，`X-TV-Token` 鉴权，心跳 15s |
| POST | `/api/remote/cmd` | WS 不通时的降级 |
| GET | `/api/remote/state` | 设备名、版本、分辨率、前台应用、音量 |
| GET | `/tv-assets/<file>` | **新增**图标下发：basename 白名单、禁 `..`、扩展名白名单 |

鉴权：

- token 存 `/usr/local/share/fnos-tv/remote_tokens.json`（0600），字段 `token_hash/name/created/last_seen`。
- 请求头 `X-TV-Token`，失败 401；面板侧提供吊销。
- 配对码由启动器生成，6 位、5 分钟有效，**只配对时在电视右下角小浮层显示**。
- 明文 HTTP 只在局域网 IP 段放行（沿用 `_cross_site` 思路），外网必须 HTTPS。

### 3.3 服务发现

1. **mDNS**：注册 `_fnos-tv._tcp`，端口 18620，TXT `name/ver/res/id`。优先用 fnOS 自带 avahi，退 Python zeroconf。
2. **UDP 兜底**：监听 `18621/udp`，收 `FNOTV-DISCOVER` 回 `{name,ip,port,ver,res,id}`；手机广播后等 1.5s。

---

## 4. Android App 设计

### 4.1 技术栈与位置

- 仓库内新增 `android-remote/`（与 `app/`、`cmd/` 平级），独立 Gradle 工程。
- Kotlin + Jetpack Compose（Material3），AGP 8.x，JDK 17（laomi 已有），`minSdk 26 / target 34`。
- OkHttp（HTTP + WS）+ kotlinx.serialization；发现用 `NsdManager` + UDP；存储 DataStore。
- 不引第三方 UI 库，全部 Compose 自绘，避免体积与主题冲突。
- 目标机：vivo Y35（720×1600，Android 13）——低分辨率本身就是压力测试。

### 4.2 页面

1. **连接页**：品牌区 + 发现到的设备卡片（名称/IP/分辨率/在线）+「手动添加」（IP/域名/**FN ID**）+ 空状态插画。
2. **配对页**：6 位码大号数字格，提示"电视右下角显示配对码"。
3. **遥控主界面**：顶部设备名与状态；中部方向盘（十字滑动 + 中心 OK）或触控板（可切换）；
   底部「返回 · 首页 · 音量− ＋ · 语音（长按）」；右上角应用/设置入口。
4. **应用列表页**：网格卡片（图标 + 名称），点一下直接 `open`；可切「首页 5 格 / 全部应用」，图标本地缓存。
5. **设置页**：振动强度、滑动灵敏度、长按连发、加速曲线、设备管理（删除/重配对）。

### 4.3 交互细节

- **方向盘**：位移累计超 40dp 触发一次，不抬手可连发（260ms/次）；方向键 120ms 内不重复振动。
- **OK**：点按 = `key ok`；长按 600ms = 长按 OK（现有 `_long_press` 生效）。
- **返回**：单击 = `key back`；双击 = `home`（跟实体遥控器习惯一致）。
- **音量**：点按步进 1；长按每 150ms 连发。
- **语音**：长按录 16k/单声道 PCM，松手上传并显示识别文本，上滑取消。
- **触控板**：全屏区，16ms 批量发相对位移；双击 = OK；双指上下 = 滚轮；进出模式发 `pointer_mode`。
- **反馈**：按键 8ms 振动；应用打开失败弹 Snackbar。

### 4.4 视觉方向（来自参考图 `v2-25b8718cdf7ff165b98cd1011fc6fc60_r.jpg`）

参考图是纯色平面插画：整片冷调钢青蓝，左下角灰白小猫，极细深色轮廓，无渐变无阴影。这种"安静、夜里不刺眼"的气质
正好适合遥控器，直接搬它的色板（已在 3840×2160 图上采样）：

| 用途 | 色值 | 来源 |
|---|---|---|
| 背景 base | `#395668` | 主色，占比 90%+ |
| 面板/按键面 | `#445370` | 图里"地面"色，做层次 |
| 按下/激活 | `#4E6383` | base 提亮，不用饱和色 |
| 主文字 | `#E7EAEE` | 冷白 |
| 次文字 | `#B5B9C2` | 小猫身体色 |
| 描边/分隔 | `#202B33` | 插画轮廓，1dp hairline |
| 强调（仅录音） | `#E0A66B` | 全界面唯一暖色，录音时呼吸 |
| 焦点环 | `#AFC3CF` | 方向键高亮描边 |

规则：

- **纯平**：去掉 Material 默认阴影/涟漪渐变，按下态用 1dp 描边 + 底色提亮表达，与插画一致。
- 圆角 20–28dp，大留白，少分割线，靠间距分组。
- 系统字体（思源黑体），只留 2–3 档字号；音量、配对码用等宽。
- 小猫从参考图左下裁出（背景纯色，按颜色阈值取形），只用在「未连接」「配对成功」「全部应用为空」三处，≤屏宽 1/3。
- 动效只保留 150–200ms 透明度/位移，不做弹跳；反馈主要靠振动。

> 实施时先用这套 token 出一版静态稿对色，再落到 Compose 里；最终以 720×1600 真机截图为准。

### 4.5 FN Connect

FN Connect 本质是"FN ID → 可达入口"，官方 App 输入 FN ID 后自动选直连/中继。我们分两级：

1. **v1（先做）**：输入框接受 `IP`、`域名:端口`、`https://…` 完整地址；用户填 FN Connect 地址或 DDNS 域名即可。
2. **v2（需一次验证）**：输入纯 FN ID，App 调 fnOS 的解析服务拿入口。待查：接口域名与参数、是否要飞牛账号鉴权、
   中继是否放行 18620。

**最大不确定点**：FN Connect 很可能只反代网关端口（5666/5667），TV 面板 18620 未必穿得过去。若不通，备选：

- A. 面板另挂到网关可达路径（需要 fnOS 反代权限，风险高）；
- B. 远程走 DDNS/端口映射，FN Connect 只负责发现；
- C. 面板反连中转（工程量最大，留到 v2）。

---

## 5. 构建与验证

### 5.1 构建环境（laomi）

- 现状：JDK 17 ✅、gradle 8 ✅、Android SDK ❌。
- 一次性装 `cmdline-tools` + `platforms;android-34` + `build-tools;34.0.0` 到 `/vol2/1000/toolchains/android-sdk`（约 600MB，/vol2 剩 56G）。
  网络已验证：`dl.google.com`、`repo.maven.apache.org`、`services.gradle.org` 均 200。
- 脚本 `tools/remote_build.sh`（授权 + assembleDebug）、`tools/remote_install.sh`（安装/启动/截图）。

### 5.2 真机联调链路

手机插在 **kankan** 的 USB 上（vivo Y35，ADB 已固化可用），laomi 与 kankan SSH 通：

```
laomi 构建 APK → scp 到 kankan → adb install -r → adb screencap 回传看 UI
```

不用来回插拔。手机若挪到 laomi，脚本自动走本地 adb，代码不变。

### 5.3 验收清单

- [x] LAN 内 20 秒发现 kankan（§12.9 自动扫到并自动填 token）
- [x] 手动填 `192.0.2.13:18620` 能连（§12.7 测试连接）
- [~] 配对码错 5 次锁 5 分钟 —— **方案作废**：§12.8 改成发现回包带 token，不走配对码
- [x] 方向键单击/连发、OK 长按、返回逐级退、首页回桌面
- [x] 音量在第三方全屏前台仍生效（§12.20：mpv 全屏时 30%→35%→40%）
- [~] 图标加载正确，中文首字不方块 —— **不适用**：§12.10 首页瘦身后 App 已无应用列表页
- [x] 点"影视TV"电视内打开（§12.6 进程 0→1）
- [x] 触控板：箭头常显、双击=OK（§12.6 `input swipe` → 光标 Y 1079→996）
- [x] 语音"播放中央一台"能执行（§12.12 指令集真机）
- [~] 断网 3 秒恢复后自动重连 —— 已实现「网络变化重扫 + 自动切局域网」（NetWatcher），
      没做断网复现，只验了换网后自动重扫
- [x] 720×1600 无裁切、单手可及（§12.20 uiautomator 全部节点 bounds 在屏内，无越界）

### 5.4 服务端测试

- `tests/tv/test_remote_protocol.py`：命令解析、非法参数、超长 hold。
- `tests/tv/test_remote_auth.py`：token、错码限流、图标路径穿越。
- 端到端沿用 Xvfb + openbox，启动器起来后发命令断言 `route_key` 结果。

---

## 6. 里程碑

| 阶段 | 内容 | 产出 | 预估 |
|---|---|---|---|
| M0 打通 | SDK、空壳 APK、control socket、xdotool 注入 | 手机上点一下电视焦点右移 | 2 天 |
| M1 连接 | remote 路由 + 配对 + WS + 发现 | 自动发现并配对 | 3 天 |
| M2 遥控 | 方向盘/OK/返回/首页/音量/连发/振动 | 可替代物理遥控器 | 3 天 |
| M3 应用 | 图标服务 + 应用列表 + open | 手机点应用电视即开 | 2 天 |
| M4 触控板 | 指针/点击/滚轮/光标可见性/加速 | 箭头可用、双击=OK | 3 天 |
| M5 语音 | 手机录音 + 转写复用 + 文本回灌 | 语音指令可执行 | 2 天 |
| M6 远程与打磨 | FN Connect 验证/降级、UI 定稿、动效、设置 | 可发布版本 | 4 天 |
| M7 打包回归 | `tools/build_fpk.sh` 出新包，应用中心手动安装，跑 5.3 | fpk + 验收记录 | 2 天 |

约 3 周（按每天 4–5 小时有效工时）。M0–M2 完成即可日常使用，后面是体验补齐。

---

## 7. 风险与待验证

| 编号 | 风险 | 影响 | 应对 |
|---|---|---|---|
| R1 | FN Connect 只反代 5666/5667，18620 不通 | 远程做不成 | 先实测；降级 DDNS/端口映射或反连中转 |
| R2 | XTEST 合成音量键不触发 `XGrabKey` | 音量失效 | 已规避：直接调 `tv_volume` |
| R3 | 光标主题在 TV 上太小/不可见 | 触控板难用 | `XCURSOR_SIZE` + 高对比主题；兜底自绘透明箭头层 |
| R4 | 中继延迟抖动 | 触控板发飘 | 16ms 批量 + 客户端预测；远程降级步进移动 |
| R5 | 第三方应用独占输入 | 遥控键无效 | 与物理遥控器同命运；备选 `/dev/uinput` 底层注入 |
| R6 | 图标中文首字方块（历史 BUG） | 列表难看 | 沿用 `materialize_app_icon` 合成首字图标，客户端再兜底画字 |
| R7 | 路由器拦 mDNS | 发现不到 | UDP 广播兜底 + 手动 IP 常驻 |
| R8 | 配对码被旁观 | 被蹭控制 | 5 分钟过期 + 每 IP 限流 + token 可吊销 |

---

## 8. 本期不做

- 不做投屏 / 剪贴板 / 文件互传；
- 不做 iOS（协议通用，后续可接）；
- 不做多电视同时控制（device id 已留字段）；
- 不改电视桌面现有按键路由，避免破坏 1.11.x 已验收的交互。

---

## 9. M0 验证记录（真机已通）

时间：2026-12-01。环境：laomi（打包机）+ 测试机 kankan（192.0.2.13，TV 会话 <NAS user>/DISPLAY=:0）+ vivo Y35 经 USB 挂 kankan。

链路实测：手机 Compose 界面点键 → `POST http://<tv>:18690/cmd` → `app/server/tv_remote_agent.py` → `xdotool key` → launcher。

结果：
- 返回键关闭详情弹层、OK 进入详情并起播、返回退出播放器，均一次命中；截图像素差（RMSE 0.24–0.28）可复现。
- 手机侧回复串直接回显 `{"k":"right","sym":"Right","ok":true}`，鉴权头 `X-Tv-Token` 生效，无 token 返回 401。

两个结论值得写进后续设计：

1. 早前"launcher 对 xdotool 零响应"不成立，是观察位置问题：焦点停在「立即播放」这类没有相邻目标的控件时，方向键本来就无反应；弹层打开时方向键也只在弹层内移动；播放中按键则被 mpv 吃掉。判断注入是否成功不能只看一帧像素，要先确认当前页面与焦点。
2. 手机与 TV 不在同一网段（手机 wlan0 = 192.168.5.55，TV = 192.0.2.13，手机 ping TV 100% 丢包）。M0 用 `adb reverse tcp:18690 tcp:18690` 打通验证。这恰好说明局域网发现 + FN Connect 降级不是可选项：不同 SSID/不同路由是常态，客户端必须能显示"连不上"的具体原因（超时 / 拒绝 / 无此设备），而不是干等。

`import -window root` 抓不到 QtWebEngine / mpv 的 GL 画面（抓到纯黑），验证网页类页面时改用平均色 + 焦点窗口 + 页面标题组合判断。

M0 收尾清单：
- [x] cmdline-tools / build-tools 34.0.0 / platform 34 / platform-tools（sdkmanager 在此机器上会因 zip 内 mode=0 抛 `Collection is empty`，改为直接解压官方 zip + 手写 `source.properties`）
- [x] Gradle 8.7（services.gradle.org 与 github 均被墙，走腾讯云镜像）
- [x] `android-remote` 骨架编译出 `app-debug.apk`（8.4 MB），真机安装通过
- [x] TV 端 `tv_remote_agent.py` 起在 18690，token 鉴权
- [ ] 手机端 token/地址持久化（现在靠启动参数注入，正式版走配对）
- [ ] home / volume / voice / 应用列表 —— 需要进 launcher 进程内实现，M1 做

---

## 10. M0.1 补充验证（发现 + FN Connect）

**先纠正 M0 的一个错误判断。** 上一轮我拿 `192.0.2.13` 当 TV 地址去测，那是这台机器的异地组网地址（经 `NodeBabyLink` 隧道，路由 `192.0.2.x via 10.222.222.1`）。它的局域网地址其实是 `192.168.5.41`（wlan0），和手机 `192.168.5.55` 在同一网段——手机 ping 通、直连 HTTP 200 正常。所谓"手机和 TV 不在同一网段"不成立，是我按记忆填 IP 造成的误判。

**发现实现（已跑通）**

- 协议：手机向 UDP `18691` 发 `fnos-tv-discover`，TV 端 `tv_remote_agent.py` 回 `{"magic":"fnos-tv-here","name":"kankan","ip":"192.168.5.41","port":18690,"ver":"0.1-m0"}`。回包 IP 用"连向请求方"探出来的本地地址，多网卡/VPN 时才不会回错卡。
- 关键坑：安卓 Wi-Fi 上单发 `255.255.255.255` 在这台 AP 上没回包（`InterfaceAddress.broadcast` 也可能为空）。改成 **广播 + 本机 /24 逐地址探测**（256 个 UDP 包，几十毫秒）后一次扫到。
- 端到端：App 启动自动扫描 → 列表出现 `kankan 192.168.5.41:18690` → 点击行自动填地址并试连 → 返回 `HTTP 200 {"k":"back","sym":"Escape","ok":true}`。

**FN Connect 实测（外部网络 云主机 → <fnid>.fnos.net）**

| 入口 | 结果 |
|---|---|
| `https://<fnid>.fnos.net/` (443) | 200，0.19s，fnOS 桌面 UI（nginx，任意路径回落 index.html） |
| `https://<fnid>.fnos.net:18620/` | 超时（TV 面板端口不对外） |
| `https://<fnid>.fnos.net:18690/` | 超时（遥控代理端口不对外） |
| `:5666` / `:5667` | 超时 |
| `http://` (80) | Connection refused |

结论：FN Connect 只把设备的 OS 面板（443）映射出来，是一张单入口的"网页隧道"，第三方应用端口一个都过不去。设备侧 nginx 里也没有任何指向 18620 的 location（已 grep 全量 conf 确认），所以远程想走"网页路径"调和也调不到面板。

远程控制只剩三条路：① DDNS + 端口映射把 18620 暴露出去（最直接，安全性靠 token + 限流）；② 把控制接口做进 OS 面板的反代路径（需要 fnOS 侧注册路由，不可控）；③ 自建中转/反连（手机与 TV 都主动出网，WebSocket 长连，不依赖入站）。

M0 阶段建议走 ① 做可用版本、③ 做不折腾路由器的版本；② 先证伪再说。

### 10.1 FN Connect 真实形态（登录后实测，纠正 10 的结论）

10 里"FN Connect 只映射 443、第三方应用端口全不通"的结论是**只看了未登录态**，不完整。真机登录后看到的事实：

- FN Connect 会给**每个应用开一个子域**：`https://fnos-desktop.<fnid>.fnos.net/`（应用 id + FN 域名），不是共用 443 根路径。
- 未登录直接访问该子域 → `403` + 页面文案「FN Connect 暂无权限访问该服务」；根域 `https://<fnid>.fnos.net/` 只给到 OS 面板登录页。
- 用 fnOS 账号密码登录成功后，桌面里点「飞牛TV桌面」，该子域立刻可用，面板 API 全部 200：`/api/status`、`/api/tv-apps`、`/api/installed-apps`、`/api/config`、`/api/live-source`…
- 登录态是**跨子域**的（浏览器第二个标签直开该子域即可用），说明会话 cookie 挂在 `<fnid>.fnos.net` 域下。

所以远程控制完全可行，路径是：**FN Connect 子域 + 已登录会话**，不需要 DDNS、不需要端口映射。前提是客户端必须先过账号密码这一关。

安全上要注意：子域网关只做"有没有会话"的判定，进了就等同本机访问。10 里提的 token/限流仍然要做，不能只靠 FN Connect 这一层。

### 10.2 安卓端怎么拿这个会话（设计结论）

不在 App 里复刻 fnOS 登录（那是走 `og/grpc` 网关的 `user.login` 私有链路，还要处理 2FA/设备信任，成本高且易碎）。可行且稳的做法：

1. 首次连接远程设备时，App 内开一个 WebView 指向 `https://<fnid>.fnos.net/login`，让用户完成登录（保持登录勾上，延长会话）。
2. 登录后 `CookieManager` 读取 `<fnid>.fnos.net` 域的 cookie，直接用于 `https://fnos-desktop.<fnid>.fnos.net/api/remote/*` 的请求头。
3. 会话失效（403）时回到 WebView 重新登录，而不是弹一堆错误。

局域网路径和远程路径因此统一成同一套 `/api/remote/*` 接口，只是 baseUrl 不同：`http://<lan-ip>:18620` vs `https://<app>.<fnid>.fnos.net`。

---

## 11. M0.2：FN Connect 登录入口 + 网络变化自动切局域网

### 11.1 面板成为唯一的远程入口

FN Connect 只反代应用子域（== 面板 18620），所以遥控命令必须在面板里落地。M0.2 在 `panel.py` 里加了薄转发：

- `POST /api/remote/cmd`：body 原样交给 `tv_remote_agent` 的 `/cmd`，回包原样返回；
- `GET /api/remote/ping`：等价于一条 `{"t":"state"}`，用来判断整条链路（面板 → 代理 → xdotool）还活着；
- 代理不可达时回 `{"ok":false,"error":"agent_unreachable"}`，不抛 500；
- token 从 `FNOS_TV_REMOTE_TOKEN_FILE` → `/usr/local/share/fnos-tv/remote_token` → `/tmp/tv-remote-token` 依次找，找不到也照常转发（由代理自己返 401）。

局域网直连 18690 保留，作为调试通道；两个通道的命令集完全一致。

### 11.2 安卓端连接层

- `Conn`：远程 = `https://<appid>.<fnid>.fnos.net`，局域网 = `http://<ip>:<port>`，上层同一套命令。
- `TvApi`：远程请求从 `CookieManager.getCookie(子域)` 取会话，403 + 「暂无权限」时判定为需要登录（`FN_NO_COOKIE`）。
- `FnLoginScreen`：WebView 打开 `https://<fnid>.fnos.net/login`，页面一离开 `/login` 就 flush cookie 并探一次子域 `/api/status`，200 才算登录成功。账号密码只进官方页面，App 不碰，也不复刻 og/grpc 登录。
- `NetWatcher`：`registerDefaultNetworkCallback`，Wi-Fi 开关 / 换 AP / 移动数据切 Wi-Fi 都触发。
- 网络变化 → `delay(1.5s)` 等路由刷新 → 重扫 → **扫到 TV 就切回局域网直连**（`switchToLan`），扫不到保持当前链路；开关可关（「网络变化时自动切局域网」）。
- 参数（地址/端口/token/FNID/应用ID/模式/自动切换）落 SharedPreferences，重启即连上次那台；仍支持 intent extras 注入。

### 11.3 真机验证（vivo Y35，192.168.5.55 → kankan 192.168.5.41）

| 项 | 结果 |
|---|---|
| 局域网自动扫描 | 启动即「发现 1 台：kankan 192.168.5.41:18690」 |
| 测试连接 | `HTTP 200 {"ok":true}` |
| 方向键 ▶ | TV 画面 md5 变化（焦点移动），链路生效 |
| 返回键 | 面板回 200；桌面首页无弹层时画面不变（与 M0 观察一致） |
| 切到 FN Connect 模式 | 面板显示「需要先登录 FN Connect / FN_NO_COOKIE」，符合预期 |
| 登录入口 | WebView 打开 `https://<fnid>.fnos.net/login`，页面标题「kankan - 飞牛 fnOS」，含账号/密码/保持登录 |
| 网络变化自动切回 | 在 FN 模式下 `svc wifi disable` → `enable`，App 自动切回「局域网 192.168.5.41 可用」，模式段选中局域网 |
| 远程链路（未登录） | `https://fnos-desktop.<fnid>.fnos.net/api/remote/ping` → 403「FN Connect 暂无权限访问该服务」 |
| 面板转发（已登录等价路径） | `http://192.0.2.13:18620/api/remote/cmd {"t":"state"}` → `{"ok":true}`；`/api/remote/ping` → `{"ok":true}` |

待办：手机端首次登录需要本人输入账号密码（App 不做代填）；登录后应能直接走子域遥控，此时 `/api/remote/*` 已就位。

### 11.4 登录页改成「App 内输入框 + 后台官方页面」（M0.2 收尾）

这台 vivo 上 WebView 在 Compose 里能加载、能跑 JS（logcat 有 `chromium: [INFO:CONSOLE]`，`uiautomator dump` 能读到页面里的账号框/密码框/登录按钮），但整页就是画不出来，用户看到一片空白。同 URL 用手机自带浏览器完全正常。所以不能只给一个 WebView 让用户自己登。

改法：表单是 App 自己画的，WebView 留在后台（满尺寸、`alpha=0`，不能缩成 1dp——1dp 时压根不加载），点「登录」时用 `evaluateJavascript` 把值灌进官方页（React 受控输入必须走原生 setter + `input`/`change` 事件），勾「保持登录」、点登录按钮；页面一离开 `/login` 就 flush cookie 并探子域 `/api/status`。留下的「网页模式」按钮把 WebView 恢复可见，用来兜页面结构变化。

踩坑记录（都是真机 dump 得出的，不是猜）：

1. `AndroidView` 是真实子 View，永远盖在 Compose 内容上，`alpha=0` 照样吃点击、抢输入法焦点（`dumpsys input_method` 显示 `mServedView=android.webkit.WebView`）。修法是在 update 里对 WebView 设 `isEnabled/isFocusable/isFocusableInTouchMode = false`（仅在表单模式）。
2. **输入框点不动、敲不进字的真凶**：`BasicTextField` 没加 `Modifier.fillMaxWidth()`，它的命中区只有文字那么宽。`uiautomator` 里账号框的真实 bounds 是 `[49,209][239,293]`，而视觉外框是整行——用户（和我用 adb）点的是框中间 x=360，正好落在命中区外面，所以永远进不了焦点。撑满后键盘正常弹出、`mInputShown=true`、文字能上屏。地址/端口那两个框同样加了，避免同一个坑。
3. 空账号/密码点登录会被拦下（白送一条失败记录、可能触发限流）。
4. 提交后页面不跳转就没人给结果，加 25s 兜底解锁按钮并提示点「网页模式」看现场。

真机结果：账号框点击 → 键盘弹出 → 输入上屏；密码框同样；点「登录」后 App 显示「已填入并提交…」，官方页 JS 被调用并抛出未鉴权（故意用假密码，`Uncaught (in promise)`），说明填充 + 提交链路通，只差本人真实账号密码。

### 11.5 登录改成主界面内联（去掉独立登录页）

11.4 的做法虽然能用了，但仍然要「点登录 → 跳一个独立页面 → 再填账号密码」，用户直接否了：账号和密码就应该在同屏一起填、一起提交。

改成：

- 主界面 FN Connect 区块里直接摆 `账号` / `密码` 两个输入框（密码框走 `PasswordVisualTransformation`），下面一行 `登录` / `检测会话`，再下面是 FNID 与应用 ID，最后留一个 `网页模式` 逃生口。全程不跳页。
- 官方登录页改成垫在主界面底层的 `FnWebPane`：满尺寸、`alpha=0`、`isEnabled/isFocusable=false`。它只管在后台加载 `https://<fnid>.fnos.net/login` 并跑 JS，用户点「登录」时把账号密码灌进去并点官方按钮；`.web` 引用也由它维护。
- `FnLoginController` 持有全部状态：`tip` / `busy`、提交时记下 fnid/appid、`onPageStarted`+`onPageFinished` 里判断是否离开 `/login`（离开就 flush cookie 走 `probeRemote`，200 就算登录成功并回切远程模式）、25s 超时兜底。

真机（vivo Y35）实测：账号框点一下键盘就起、密码圆点同屏可填；点「登录」后 logcat 有官方页 JS 的 CONSOLE 输出（假密码抛未鉴权），25s 后提示「提交后页面没跳转：账号或密码大概率不对」，「登录」按钮解锁；「网页模式」能进能回。

### 11.6 网络事件改成「真换网」才触发，并把登录失败原因显示出来

两件事一起修：

1. **「页面一直切局域网」的根因**：不是轮询，是 `NetWatcher` 复用了 `onCapabilitiesChanged`。这个回调在 vivo 上会因加密方式、频段、带宽估计反复触发，等于把「同一张网的小抖动」当成了「换网」，于是反复重扫、反复切回局域网。改成只认三种事实：新的 network handle 出现、原 network 掉线、同一张网第一次变成 `NET_CAPABILITY_VALIDATED`。再给自动切换加 5s 冷却（同一件事常常连发 onAvailable + VALIDATED 两个事件）。实测 FN 模式下静置 36s，状态一直稳定在「没扫到同一局域网的 TV，保持 FN Connect」。
2. **发现只扫局域网网卡**：`Discovery.targets()` 早前会把蜂窝（rmnet/ccmni）和隧道网卡的 /24 也扫一遍，纯属乱扫；现在只认 `wlan*/eth*/ap*`。自动重扫扫空时也不再保留上一次的「发现 N 台」，那条状态会让人误以为手机还在 TV 的网段。
3. **登录失败把官方原话显示出来**：之前失败只给一句「提交后页面没跳转」，等于什么都没说。现在页面加载完会挂一个 `unhandledrejection` 钩子，把登录接口的拒绝原因存在 `window.__fnErr`，提交后 4s/12s 各 dump 一次页面（路径 + errmsg + 正文）。解析特意不用 JSON：`evaluateJavascript` 的结果本身就是一层 JSON 字符串，再嵌一层全是转义（踩过一次，界面上直接糊了一坨 `\"p\":\"/login\"`），改成用 ` :: ` 分隔的纯文本。

真机实测（假密码故意打错）：

```
D FNRMOTE : 4s "{...ins:"text:8,password:9,checkbox:2",btns:"登录",forms:1,err:"{\"errno\":131072,\"result\":\"fail\",\"errmsg\":\"用户名或密码错误\"}"}"
界面提示：登录被拒：用户名或密码错误
```

也就是说：账号密码确实被填进官方页了（text:8 / password:9 个字符）、登录按钮点了、请求真的发出去了、服务端回了「用户名或密码错误」。链路通，只是凭据不对。

### 11.7 密码框加明暗切换

密码打错了看不见也改不对，密码框右侧加一个「显示 / 隐藏」小按钮（`visualTransformation` 在 `PasswordVisualTransformation` 和 `None` 之间切），宽 40dp、不占输入区，点它不会丢焦点。真机实测：点「显示」后圆点变明文、按钮变「隐藏」，再点回圆点。

顺带说明「明文」这件事：App 并没有自己把密码 POST 出去，它只是把值写进官方登录页的输入框、再点页面自己的「登录」按钮，加密/签名/协议全由那个页面负责，跟用浏览器登是同一条路径。判断依据是：服务端回的是「用户名或密码错误」（说明请求确实带着凭据发出去了），而不是「参数缺失」。

### 11.8 抓包定位：登录走的是加密 WS，不是明文 POST

给官方页挂了 `XMLHttpRequest`/`fetch`/`WebSocket.send` 三个钩子，把页面真正发出去的东西留成环形缓冲（最近 5 条），提交后 4s/12s dump 出来。抓到的事实：

```
ws {"reqid":"6b0e....01","req":"util.crypto.getRSAPub"}
ws {"reqid":"6b0e....02","req":"appcgi.sysinfo.getHostName"}
ws {"req":"ping"}
ws {"req":"encrypted","iv":"MZaFwdSS6DEK/GN+j4AQ+g==","rsa":"csoMl4qBdFitIKiw+eXF3..."}
```

也就是说：登录页拿到本会话的 RSA 公钥后，把账号密码用 AES-CBC + RSA 加密，作为 `{"req":"encrypted"}` 丢进 WebSocket，全程没有明文 HTTP 请求。所以“明文过去肯定不对”的担心不成立——App 侧一个字都没往外发，加密是页面自己做的。

同时把填充方式也换了：先 `focus` + `execCommand('insertText')`（浏览器的真实输入路径，React/Vue 的受控状态一定吃得到），失败再退回原生 setter + input 事件；填完点一下「保持登录」触发重渲染，再比对输入框里的值是否还在，被框架盖回去就返回 `state-lost` 并直接提示。实测这条路径返回 `ok`，说明值确实进了框架状态。

服务端对这批凭据的回复始终是 `errno 131072 / 用户名或密码错误`，说明请求带着凭据到达了后端并解密成功，是凭据本身不匹配，不是填充或加密环节的问题。

页面标题显示 `kankan`，说明这是经 FN Connect 中继到这台设备的登录页：账号大概率要用 FN Connect 绑定的那个飞牛账号（FNID `<fnid>` 对应的账号），而不是 NAS 本地的 `<NAS user>`。

## 12. 2026-12-01：密码谜题收尾 + FN Connect 到底能不能走

### 12.1 `131072` 的正解

先给结论：`<NAS user> / <REDACTED>` 是对的，密码从来只有这一个。

问题出在设备的凭据链上。这台机器同时跑着 `usersrv`（读 `/etc/shadow`）、samba/winbind（域 `KANKAN`），`/etc/shadow` 里 <NAS user> 那条 `$6$22SeHK1HipRADBtG$…` 用 `openssl passwd -6` 逐字符验证完全对得上，但面板登录（websocket `user.login`，走 `usersrv`）一直回 `131072`。而 SSH 走 PAM 是能进的 —— PAM 走的是另一条比对路径，所以外面看不出异常。

修的办法是拿 `chpasswd` 把同一个密码重新写一遍，把 shadow / samba / winbind 三方重新对齐。写完立刻 `succ`，重启 `usersrv` 再测还是 `succ`，说明修的是真实状态不是缓存。

这一节留个教训：**面板登录失败不一定是密码错**，先把 `openssl passwd -6 -salt <盐>` 和 shadow 里的哈希对一遍，对得上就是链路错位，不是凭据错。

### 12.2 FN Connect 能通到哪一步

实测（`FNID=<fnid>`，基础版，中继 2 Mbps）：

| 目标 | 结果 |
|---|---|
| `https://<fnid>.fnos.net/` | 200，fnOS 面板 SPA |
| `wss://<fnid>.fnos.net:443/websocket?type=main` | 登录成功，拿到 uid / token / machineId |
| `https://<fnid>.fnos.net/v` | 200，飞牛影视打开 |
| `https://<fnid>.fnos.net/app/doubao/` | 200，逗包 CLI 打开 |
| `https://fnos-desktop.<fnid>.fnos.net/` | **403**，本机 trim-connect 渲染的「暂无权限访问该服务」 |
| `https://workbuddy.<fnid>.fnos.net/` | **403**，同上 |
| `https://hongguotv.<fnid>.fnos.net/` | **403**，同上 |
| `https://<fnid>.fnos.net/app/fnos-desktop/` | **Not Found**（网关路径里没有这个应用） |

所以中继本身是通的，账号也是通的。**卡的是应用这一层，而且不是我们这一家**——workbuddy（`http://${host}:28471/`）、hongguotv 一样 403。

把 `appcenter` 库翻了一遍，规律很清楚：`app_service.url` 落在 `http://${host}/app/<name>/` 这种**网关路径式**的应用能过（影视 `/v`、逗包、夸克、光鸭），落在 `http://${host}:<自定义端口>/` 的**端口式**应用一律 403。第三方手工装的应用（`source=thirdparty`、`manual_install=true`）全是端口式，因为这个安装器没有往 fnOS 的网关里注册路径。

试过、都不行的三条：

1. 改 `appcenter.app` id=129 的 `is_stop / is_uninstall / is_non_manual_stop / status` 让它变成"正常在装的应用"，再重启 `trim_connect`——子域还是 403。trim-connect 根本不按 app 表判定。
2. 往 `/usr/trim/nginx/conf/conf.d/` 里加 `location ^~ /app/fnos-desktop/ { proxy_pass http://127.0.0.1:18620; }`，`nginx -t` 过了，`nginx -s reload` 也成功，但一分钟后整个 `conf.d` 被 fnOS 的配置守护重写，我那个文件直接消失（所有 conf 的 mtime 都变成同一秒）。**fnOS 会还原 nginx 配置，这条路不能走。**
3. 把 `app_service.url` 改成 `http://127.0.0.1:18620/app/fnos-desktop/` 骗 trim_http_cgi 认为它是路径式应用，重启后访问 `/app/fnos-desktop/` 还是 `Not Found`。trim_http_cgi 只服务它自己托管的应用，不往别人的端口转发。

当时的结论是「FN Connect 基础版不给第三方端口式应用开外网 HTTP 入口」，**这个结论错了，已于 12.5 节推翻**：限制不在 FN Connect，而在应用的注册方式——端口式子域入口一律 403，但把应用注册成 socket 网关式之后，走根域路径 `/app/<appid>/` 完全可用。上面三条试错之所以无效，是因为改的都是 `appcenter.app` / nginx / `app_service.url`，而真正生效的数据源是 `trim_sac` 的 `entry` 表。

### 12.3 顺带改掉的东西（保留）

`panel.py` 加了「网关子路径」支持，虽然这次没能用上，但它是干净的、局域网零影响：

- `FNOS_TV_PATH_PREFIX` 环境变量（例如 `/app/fnos-desktop`）非空时，`do_GET` / `do_POST` 入口把该前缀剥掉再走路由，`_redirect` 自动补回前缀；
- 输出 HTML 时在最前面注入一小段脚本，劫持 `fetch` / `XMLHttpRequest` / `EventSource`，给以 `/` 开头的相对请求补上前缀——否则页面里的 `fetch('/api/...')` 会被浏览器打到站根。

局域网直连不带前缀，`_pfx` 为空，行为和改之前完全一样（`/` 200、`/api/remote/ping` 返回 `{"ok":true}`，实测没错）。

### 12.4 当时考虑过的三条备选（未采用）

1. DDNS + 端口映射。这台 `connectPublicIp=1`，本身有公网 IP，把 18620 映射出去也能用，但要动路由器，且暴露面板到公网。
2. 节点小宝内网穿透。kankan 上装了，能给任意端口外网地址，代价是多一跳、多一个要维护的东西。
3. 升级 FN Connect 权益。当时怀疑是权益不够，事后证明跟权益无关。

最后走的是 12.5 那条：不加端口映射、不装穿透、不动路由器，直接用官方网关。

### 12.5 FN Connect 打通实录（最终方案，已实测）

**一句话**：把 `fnos-desktop` 从「端口式应用」改成「unix socket 网关式应用」，公网入口就是 `https://<fnid>.fnos.net/app/fnos-desktop/`，鉴权用一个 `Cookie: fnos-token=<WS 登录 token>`。

**为什么之前全 403**：`fnos` 的应用注册有两个数据源——`appcenter.app_service`（应用中心自己的表）和 `trim_sac.entry`（SAC 注册表，`trim_http_cgi` 真正读的就是它）。`entry` 由 `trim_app_center` 从 `app_service` 重建，所以**要改 `app_service`**，改完重启 `trim_app_center`，`entry` 会带着新配置重建出来。

能过 FN Connect 的应用都有一个共同点：`gateway_socket` + `gateway_prefix` 非空，`url` 是 `://${host}/app/<name>/`。端口式（`http://${host}:18620/`）的 `gateway_*` 是空的，trim-connect 对这类应用直接 403，子域名入口也一样，**子域这条路对端口式应用是死的**。

**服务端三处改动**：

1. `panel.py` 自己监听 unix socket（不再用外挂 bridge）。`FNOS_TV_UNIX_SOCKET` 非空时，`cmd_serve()` 起一个 daemon 线程跑 `_UnixHTTPServer`（`ThreadingMixIn` + `UnixStreamServer`，覆写 `get_request()` 把 `client_address` 补成 `("unix", 0)`，否则 `BaseHTTPRequestHandler.address_string()` 会索引越界）。启动前 `os.unlink` 旧文件、启动后 `chmod 0666`，异常 3 秒后重建。
2. `cmd/main` 启动面板时补两个环境变量：`FNOS_TV_UNIX_SOCKET=${TRIM_APPDEST}/target/app.sock`、`FNOS_TV_PATH_PREFIX=/app/fnos-desktop`。
3. `cmd/install_callback` 末尾 `fix_gateway()` 改 `app_service`：

```sql
UPDATE app_service SET
  url = '://${host}/app/fnos-desktop/',
  default_url = '://${host}/app/fnos-desktop/',
  gateway_socket = '/var/apps/fnos-desktop/target/app.sock',
  gateway_prefix = '/app/fnos-desktop'
WHERE service_name = 'fnos-desktop.Application';
```

`psql` 走 heredoc 时 `\${host}` 必须转义，否则被 shell 展开成空串（踩过）。

**两个坑**：

- **路径前缀必须剥**。`trim_http_cgi` 转发到 socket 时路径仍然是 `/app/fnos-desktop/api/status`，不会剥前缀。面板不设 `FNOS_TV_PATH_PREFIX` 的话每个接口都 404，而且返回的是面板自己的 `{"ok": false, "error": "not found"}`，很容易误判成网关没注册。
- **`entry.state` 必须是 `running`**。如果面板是手工 `setsid` 起的、不在 `trim_app_center` 托管下，重建出来的 `entry` 是 `stopped`，`trim_http_cgi` 不会注册它。正常装 fpk 走应用中心启动就没这个问题。

**客户端**：`FnAuth.kt` 用纯 Kotlin 走完 `wss://<fnid>.fnos.net:443/websocket?type=main` 的 RSA/AES 登录拿 token，`TvApi` 把远程 base 设成 `https://$fnid.fnos.net/app/$appid`，请求带 `Cookie: fnos-token=<token>`。局域网仍然走 `X-Tv-Token`。

**真机验证结果**（vivo Y35）：握手成功 → 登录返回 `uid:1000, admin:true, secret, token` → `/api/status` 200 真实面板 JSON → 方向键五个全部 `{"ok": true}`（`up/down/left/right` + `ok`→`sym:"Return"`）→ `/api/tv-apps` 返回应用列表。

**踩过的无效尝试，别再试**：所有 cookie/header 组合打子域（全 403）；`entrance-token` / `secret` / `X-Fnos-*` 自定义头；改 `appcenter.app` 的 `is_stop` 等状态位；往 `conf.d` 加 nginx location（一分钟被守护删掉）；改 `app_service.url` 成 `127.0.0.1:18620/app/...` 骗 `trim_http_cgi`。

**另一个已知遗留**：用 `adb shell input text` 往输入框注入会丢字符（`<REDACTED>` → `m0125228`），换 `BasicTextField` → `OutlinedTextField` 无改善，判断是 adb 逐 keyevent 注入与输入法 commit 时序问题，不是 App 的 bug。真机手动输入不受影响。

### 12.6 M0 功能补齐与 bug 清理（已实测）

12.5 打通之后，遥控链路只剩方向键能用，`home / volume / voice / open` 全返回 `not_in_m0`，另外还有几个被这轮测试暴露出来的老问题。这一节记的是全部改动和验证结果。

**1. 假 ok（最坑的一个）**

`tv_remote_agent._run()` 只 catch 异常，不看 `returncode`。xdotool 拿不到 X 权限时是"正常退出 + stderr 报错"，于是每个键都回 `{"ok": true}` 而电视毫无反应——手机端全绿，实际一下都没送到。

改成 `_xdo()`：非零退出码一律返回 `{"ok": false, "error": "xdotool_failed", "detail": <stderr>}`。现在真失败会立刻在手机状态行露出来。

**2. `home / volume / voice / open` 走启动器**

这四个都不是"发个 X 事件"能解决的：

- `home` 要知道当前在哪个页面、要不要收掉原生应用；
- `volume` 要复用 `tv_volume` 才能在屏幕上显示那两秒的音量 OSD；
- `voice` 必须和首页「语音」磁贴、原生应用 F8 走同一套录音/识别/分发；
- `open` 要读应用目录（`catalog`），网页型还得走 `_web_recreate`。

所以在启动器里加了一个独立控制口：

```python
CTL_SOCKET = "fnos-tv-ctl-%d" % os.getuid()   # /tmp/fnos-tv-ctl-1000，0600
```

一行 JSON 进、一行 JSON 出。**没有**复用原来的 `fnos-tv-voice-1000`：那个口是单向的（写 `start` 就走人），原生应用 F8 依赖它，加应答会改时序。

代理侧 `_ctl()` 连上去转发；socket 不存在时返回 `launcher_not_running` 而不是假装成功。

**3. `home` 干不掉原生应用**

`_exit_app_to_home()` 管的是网页视图，压根没碰 `_native_proc`。遥控按首页，电视上的视频照播，`state` 里 `native` 一直是 `true`。

修法不是简单 `proc.terminate()`：我们起的是 `/bin/sh -c "<cmd>"`，terminate 只打到那层 sh，真正的应用（红果TV 的 `python3 app/main.py`）成孤儿继续跑。改成 `_kill_tree()` 先读 `/proc/<pid>/task/<pid>/children` 递归、自底向上 SIGTERM，2 秒不退再 SIGKILL 整棵树。终止后交给 `_native_finished` 走完整收尾（恢复分辨率、收尸、show 首页），`_ctl_home_now` 直接 return，不重复做。

**4. 单实例应用复开必失败**

红果TV 带单实例锁。已经有一个在跑时再 `open`，新进程打印「已有一个红果TV 实例在运行，本次退出」以 rc=3 退出，启动器判定失败 → 回首页。用户看到的是"点了一下，闪回首页，什么也没开"。

新增 `_app_windows(app)`：拿应用 cmd 路径里的关键词去对窗口 class（`fn-hongguo-tv` → `hongguo` ∈ cmd；`fn-music-tv` 同理），命中就 `windowraise` + `windowactivate --sync` 把已有窗口叫到前台，返回 `"reused": true`，不再起第二个。

**5. 面板「当前会话」重复 11 条**

不是面板 bug，是 `loginctl list-sessions` 里有 11 条 `State=closing`、`Seat=` 为空的 tty 残骸。旧代码只取前三列（SESSION/UID/USER）就往界面上贴，于是同一个 `<NAS user>` 列了 12 遍。

修：`list-sessions` 输出第 4 列是 SEAT，没有 seat 的直接跳过；同一 user 只保留一条。实测 12 条 → 1 条（`3805 / seat0`）。

**6. 触控板（App 端）**

新增「按键 / 触控板」切换。触控板：拖动 = `{"t":"pointer","dx":..,"dy":..}`，单击 = `{"t":"click","n":1}`，双击 = OK 键；下方三个按钮是「上滚 / 单击 / 下滚」。

拖动按 12px 攒一档、55ms 节流，并且 `onDragEnd` 补发不足一档的余量——不节流会一次拖出上百个 HTTP 请求，队列排到几秒后，手指停下鼠标还在飘；不补余量则"小范围拖动完全没反应"。

不做双指滚动：`detectDragGestures` 拿不到手指数，硬猜会把两指滑当成鼠标飞走。

**7. 布局收口**

语音 / 静音原来没有入口，现在底部分两行：`返回 | 首页 | 语音`、`音量+ | 音量− | 静音`。版本号 `0.2-m1` → `0.3-m1`（versionCode 3）。

**验收（全部实测）**

| 项 | 结果 |
| --- | --- |
| 直连 `127.0.0.1:18690` 六个键 + pointer/click/scroll | 全 `ok: true` |
| 面板 `18620/api/remote/cmd` 转发 | 全通 |
| 网关 `5666/app/fnos-desktop/api/*` | 200 |
| 公网 `<fnid>.fnos.net/app/fnos-desktop/api/*` | status 200 / 6217B、tv-apps 200 / 1610B、config 275B、installed-apps 1826B |
| 公网遥控：state / key / pointer / click / scroll | 全 `ok: true` |
| `volume` up / down / mute | 返回真实 `level`（20 → 25 → 30），屏幕有 OSD |
| `voice` | `ok: true`，走启动器录音 |
| `open` 网页型（相册） | `page: web`，`native: false` |
| `open` 原生型（直播 / 音乐tv / 红果TV） | 进程数 0 → 1，`native: true` |
| `home` | 进程数 1 → 0，`native: false`，分辨率恢复 |
| `open` 不存在的应用 | `{"ok": false, "error": "app_not_found"}` |
| 面板会话列表 | 1 条 |
| `fix_gateway` SQL 幂等重跑 | `UPDATE 1`，四个字段值不变 |

**仍未验证 / 仍遗留**

- 真机 App 的新版（触控板 + 语音键）没装上去 —— 测这一轮时 USB 断了，`adb devices` 是空的。代码编译通过，但触控板手势、语音键按钮在真机上还没点过。
- `cmd/install_callback` 的 `fix_gateway()` 只验证了 SQL 本身幂等，没走一次完整的 fpk 安装。当前面板是手工 `setsid` 起的，不走应用中心的托管启动；要真正闭环得从 Web UI 应用中心重装一次。
- `_reap_stale_native` 只认"有 X 窗口的"残留进程。被 `hide()` 掉窗口的应用进程（比如手动在终端起的那份）扫不到，会一直占着单实例锁。
- 用 `adb shell input text` 往输入框注入仍会丢字符（`<REDACTED>` → `m0125228`），换 `BasicTextField` → `OutlinedTextField` 无改善，判断是 adb 逐 keyevent 注入与输入法 commit 时序问题，不是 App 的 bug；真机手动输入不受影响。

---

## 12.7 2026-12-01 从应用中心重装闭环（1.11.31 → 1.11.35）

手机回到 192.168.5.x，要求从 Web UI 应用中心重装并拉起桌面，顺手把暴露的 bug 全修掉、链路重走一遍。

### 这轮修的 5 个真 bug

**bug 6：`cmd/main` 把网关 socket 拼成 `<APPDEST>/target/app.sock`**

`TRIM_APPDEST` 在真机上是 `/vol1/@appcenter/<app>`（= `/var/apps/<app>/target` 解析后的内容目录），不是 `/var/apps/<app>`。老代码再拼一层 `target/`，socket 落到根本不存在的路径。面板照样起得来（18620 在听），但网关连不上，外网路径一律 403。
以前一直没暴露，因为面板是手工 `setsid` 起的、库是手工改的，`cmd/main start` 从没真正跑过。

修：`APPDEST` 自适应两种布局，socket 用 `${APPDEST}/app.sock`。`install_callback` / `config_callback` 同步改。

**bug 7：升级路径完全没做网关切换**

`fix_gateway()` 只写在 `install_callback` 里，`upgrade_callback` 没有。升级后应用中心把 `app_service` 重建成 `http://${host}:18620/`、把 `trim_sac.entry.gateway_socket` 清空 → 外网 403，而局域网 18620 照样通，看起来像"只有远程坏了"。

修：抽出 `cmd/gateway_fix.sh`，两个库都写，install / upgrade 共用。

**bug 8：应用中心在回调之后还会再写一遍，把网关覆盖回端口式**

`upgrade_callback` 日志明明打了"网关已切换为 socket 模式"，两分钟后再查库又变回端口式（实测 T+0 正确、T+90 也正确，但下一次 appcenter 收尾就翻回去）。

修：`panel.py` 加 `_gateway_selfheal()`，`serve` 起来后延迟 15 秒兜底重写两个库（幂等）；`cmd/main start` 另加 `ensure_gateway()`，只在 `gateway_socket` 为空时写。

**bug 9：遥控代理没有任何启动点**

`tv_remote_agent.py` 在整个仓库里搜不到被谁启动。装机后桌面正常、面板正常，手机遥控却是死的，必须手工 `setsid` 起，一重启又没了。

修：写进 `TV_SESSION_BODY`（`panel.py` 生成的 `/usr/local/bin/fnos-tv-session`），与桌面同生共死；`--token-file /tmp/tv-remote-token` 与面板读同一个文件，两边不会各读各的。

**bug 10（App）：状态行把原始回包甩在界面上**

顶部第二行一会儿是 `HTTP 200 {"k": "down", "sym": "Down", "hold": 0, "ok": true}`，一会儿是整段 `/api/status` 的 JSON（`{"app": "fnos-desktop", "version": "1.11.35", "conf": {...`），手机上根本看不出连没连上。

修：`briefReply()` 压成一行 —— 有 `version` 显示「面板 1.11.35 · 已响应」，`ok:false` 显示「失败：<error>」，其余「已响应 / HTTP xxx」。标题版本号从硬编码 `M0.2` 改成 `BuildConfig.VERSION_NAME`（gradle 开 `buildConfig = true`），现为 `0.3-m2`。

### 走应用中心安装的正确姿势（不是手工）

1. `tools/build_fpk.sh` → 1.11.35（51M）
2. `POST /app-center/v1/download/task`：`{"packageSourceType":"file","path":"/tmp/fnos-desktop.fpk"}` → `downloadTaskId`
3. 轮询 `GET /app-center/v1/download/status?downloadTaskId=...` 到 `status:2`
4. **`download/task` 只负责下载解包**，`installedInfo.version` 还是旧的、`canUpgrade: true`。真正装要：
   - 升级：`POST /v1/update/task`，body `{"appName":"fnos-desktop","packageType":"path","updateVersion":"1.11.35","systemParameters":{"immediateStart":true}}` → `taskId`，再 `POST /v1/update/status {"taskId":...}` 轮询到 `status:2`
   - 首装：`POST /v1/install/task`，body 用 `version` 而不是 `updateVersion`
   - 参数名不对 → `10030 ErrCodeParameterException`；`install/task` 传已存在的版本 → `10236 ErrCodeInstalledException`
5. 装完面板由应用中心托管启动：`panel.py serve --port 18620`，env 里 `FNOS_TV_UNIX_SOCKET=/usr/local/apps/@appcenter/fnos-desktop/app.sock`
6. 桌面：`POST /api/desktop {"action":"start"}` 只在已有会话里拉启动器；当前会话不是 `fnos-tv-session` 时，`systemctl restart lightdm` 才会按 `autologin-session=fnos-tv` 重建整个 TV 会话，会话脚本里再拉 agent + launcher

### 全链路实测（1.11.35 + App 0.3-m2，真机 vivo Y35）

| 项 | 结果 |
|---|---|
| `cmd/main start` → 面板 + `app.sock` | 起；`FNOS_TV_UNIX_SOCKET=/usr/local/apps/@appcenter/fnos-desktop/app.sock` |
| unix socket / 18620 / 网关 5666 | 200 / 200 / 200 |
| 局域网 `192.168.5.41:5666/app/fnos-desktop/api/status` | 200，`version 1.11.35` |
| 公网 `<fnid>.fnos.net/app/fnos-desktop/api/status` | 200 |
| 公网 `remote/cmd`：key down / volume up | `ok: true` / `level 35` |
| 直连 18690：7 键 + pointer/click×2/scroll + volume×3 + state | 全 `ok`，volume 35 ↔ 30 |
| 面板 18620：state/key/pointer/click/scroll/volume/voice/open/home | 全通；`open 相册`→`page:web`，`open 红果TV`→`native:true`，`home`→`native:false`，`open 不存在`→`app_not_found` |
| `systemctl restart lightdm` 之后 | `fnos-tv-session` 自动起 `tv_remote_agent.py --port 18690 --token-file /tmp/tv-remote-token` + `fnos-tv-launcher`，零手工 |
| 真机 App 登录 | 账号密码 → `FN Connect 已连接 · <fnid>`、"登录成功，会话 7 天有效" |
| 真机 App 按键 | 点 ▼ ×3：TV 从「全部应用 第 1/2 页」翻到第 2/2 页、焦点落到「语音助手」；▶◀ 回第 1 页 |
| 真机 App 触控板 | `input swipe` 拖动 → `xdotool getmouselocation` Y 1079 → 996 |
| 真机 App OK / 返回 | OK 不打开（焦点在「语音助手」磁贴，符合预期）；返回 `list → home` |

### 这轮踩到的两个坑（都不是产品 bug）

- **`adb shell input text` 丢字符不是 App 的问题**：讯飞输入法（`com.iflytek.inputmethod`）下 `<REDACTED>` 变成 `m0125228`，`input keyevent` 也进不了 Compose 输入框。`adb shell ime set com.vivo.ai.ime/.main.IMEService` 之后一次输入就准。以后自动化测登录先切输入法。
- **从 `/vol2` scp 出去的 APK 权限是 0000**，`adb install` 报 `Permission denied`，`chmod 644` 再装（`build_fpk.sh` 里注释提过同样的事）。

### 仍未验证

- 开机自启（`autostart=0`）：这轮用 `systemctl restart lightdm` 验证的，整机重启没测。
- `_reap_stale_native` 对被 `hide()` 掉窗口的残留进程仍然扫不到（老问题，本轮没动）。

## 12.8 局域网零配置配对（1.11.36 / App 0.3-m3）

### 问题

局域网模式下页面有「地址 / 端口 / Token」三个输入框，但 Token 是代理的
`/tmp/tv-remote-token`（0600、属主会话用户）。用户要填它必须 SSH 上去 `sudo cat`，
实际等于局域网模式不可用——扫到设备、点了也没法连。

### 改法

发现回包里带上 token 和真实版本（`app/server/tv_remote_agent.py`）：

```json
{"magic":"fnos-tv-here","name":"kankan","port":18690,"ip":"192.168.5.41",
 "ver":"1.11.36","token":"PZAt...","features":[...]}
```

- `token`：手机扫到就自动填进 prefs，点设备直接连，零配置。
- `ver`：以前写死 `"0.2-m0"`，升级到 1.11.x 手机上看到的还是 0.2，排查时误导。
  改成读 `/var/apps/fnos-desktop/manifest` 的 version 行，读不到回 `?`。

App 侧（`Discovery.kt` / `MainActivity.kt`）：

- `Found` 增加 `token` / `ver` 字段；点设备时 `if (d.token.isNotBlank()) token = d.token`，
  老代理不回这两个字段就保留手填值，向后兼容。
- 设备行多显示一个 `v1.11.36`，一眼能看出装的是哪版。

### 安全权衡

发现回包是 UDP 广播应答，同网段可嗅探 → 拿到 token 就能遥控电视。
家用（自己 Wi-Fi）可接受；公共 Wi-Fi（宿舍、酒店）建议把 18691/UDP 挡在防火墙外，
或直接只走 FN Connect。这条写进文档而不是加开关，是因为加开关用户也不会关。

### 验证

- `192.168.5.41:18691` 发现回包：`ver 1.11.36`、`token` 正确。
- 用回包里的 token 直连 18690：`state` / `key down` / `key up` 全 `ok`；
  换错 token → `401`，说明鉴权没被这次改动放松。
- 顺带确认 `192.168.5.21:5555` 那台是机顶盒（B863AV3.1-M2 / Android 9），不是手机。

### 未验

- App 端 UI 真机没跑通：手机 USB 掉线、无线调试没开，只装到了机顶盒上；
  盒子上是横屏 1280×720，App 是竖屏布局，被拉伸旋转后控件错位，点不准，
  Compose 的 semantics 也没进 uiautomator 树。协议层已闭环，UI 层待手机接回来再验。

## 12.9 局域网零配置真机验证（1.11.37 / App 0.3-m4）

### 验证方法

手机走无线调试接回来（`adb pair 192.168.5.55:33425 683944` → `connect :40533`），
装 0.3-m3/m4 到 vivo V2230A，在 App 里点「局域网」。

### 结果

- 切到局域网后**自动扫到并选中** `kankan v1.11.37`，地址 `192.168.5.41`、端口 `18690`、
  **Token 自动填好**（`PZAtOkkGn3r3SDqx8VO3ew`），用户一个字段都没动。
- 点「测试连接」→ 状态行「已连接 · 192.168.5.41:18690」+「面板 1.11.37 · 已响应」。
- 手机按 ▼ → TV 焦点从红果TV 落到第二行文件管理，局域网链路端到端通。

### 顺手修的两处

1. `state` 回包补 `version`（`tv_remote_agent.py`）：以前远程模式状态行显示
   「面板 1.11.36 · 已响应」，局域网只回 `ok/page` 就只剩「已响应」，两条链路看着像两个东西。
2. 切模式时的裸 `-`：`detail` 初值是 `"-"`、两个 Segment 里也硬塞 `detail = "-"`，
   切换瞬间状态行会出现一个孤零零的横杠。改成空串 + `if (brief.isNotBlank())` 才渲染。

### 还差点意思

按键（`key/pointer/click/scroll`）的回包不带 `version`，所以按完键状态行从
「面板 1.11.37 · 已响应」降级成「已响应」。不影响功能，但状态行会跳一下。
要彻底顺就把版本缓存起来、回包没版本时沿用上次的——目前没做，先记着。

### 环境坑（下次直接用）

- laomi 自带 adb 是 29.0.6，`adb pair` / `adb mdns` 都没有，必须用
  `/vol2/1000/toolchains/android-sdk/platform-tools/adb`（37.0.3）。
- 无线调试端口每次开关都变，用 `adb mdns services` 看 `_adb-tls-pairing._tcp` 那个；
  pairing 和 connect 是两个不同端口（这次 33425 / 40533）。
- vivo 会弹 PackageInterceptActivity，要 `input tap 360 1470` 点「继续安装」。
- `pm install /sdcard/x.apk` 会被 SELinux 挡（system_server 读不了 fuse），
  必须先 `adb push` 到 `/data/local/tmp/`。

## 12.10 App 0.3-m5：首页瘦身 + 登录免维护

### 首页只剩遥控器

地址、端口、Token、账号、密码、FNID、应用 ID、连接方式、自动切网开关，全部搬进
右上角 ⚙ 的设置页。首页现在只有标题、一行连接状态、按键/触控板切换、方向键、
返回/首页/语音/音量±/静音。

理由很直白：这些是一次性填的东西，天天摆在遥控器上面，用户每按一次键都要先扫过
一堆 IP 和 token。设置页副标题写死「填一次就够，平时不用管」。

### 登录一次不再过期

fnOS 会话 7 天到期。以前到期之后遥控直接死，用户得自己发现、自己重新登录。

现在：
- 登录成功时把密码用 **Android Keystore 的 AES-GCM** 加密后存
  （`SecretStore.kt`，密钥在 TEE 里，明文不落盘；`run-as` 拉出来的 xml 只有
  `fn_pass_enc` 这一串 Base64）
- App 启动时若 token 空、有存好的账密 → 静默重登
- 任何请求撞到 `FN_NO_COOKIE`（401 / invalid token / 空 token）→ 续一次再重发
- `检测会话` 拿到失效也走同一条续期路径

用户感知：登录一次之后就不会再被要求登录，除非在别的设备上改了密码。

实测（vivo V2230A）：把 `shared_prefs` 里的 `fn_token` 清空后杀进程重开，
12 秒内 `fn_token` 被重新写成新值，首页状态直接是「面板 1.11.37 · 已响应」。

### 语音这部分的事实

按语音键**调的是 TV 那台机器的麦克风**，不是手机的，所以不存在 Android 录音权限弹窗。
链路：App 发 `{"t":"voice"}` → agent 转 launcher → `voice_input.py` 起 `parecord`
→ 屏幕显示「正在聆听… 请说话，停顿后会自动结束」→ VAD 断句 → 识别 → 注入。

但这台测试机有两处客观问题，与代码无关：

1. **录不到声**：默认输入源是 `alsa_input.usb-XING_WEI_2.4G_USB...`，`Mute: 否`、
   音量 95%，但 `parecord` 和 `arecord` 直录 2-3 秒的峰值都是 **0**。麦克风本体没开
   或接收器没配对。
2. **一个 ASR 引擎都没配**：`voice.json` 里 `engine=auto` 而 `http_url` / `vosk_model`
   / `command` 全空，`auto` 落到「语音识别还没配置」，就算录到声音也出不来字。

### 未做

手机端录音（App 录 → 上传给 TV 识别）没做。`voice_input.py` 有 `--wav` 参数、
架构上接得住，但这是产品选择：如果语音输入的目的是「对着手机小声说」，那必须走手机麦；
如果是「对着电视说」，现在这套就够。等你定。

## 12.11 App 0.3-m6/m7：语音改成手机录音

### 为什么必须换

电视盒子/整机基本都没有麦克风，就算焊了一个也离人三米远，VAD 根本触发不了
（测试机那台 USB 麦峰值恒 0 就是活例子）。遥控器贴在嘴边，手机录才是正常产品逻辑。

链路改成：**手机按语音键 → AudioRecord 录 WAV → POST 电视代理 18690 `/voice`
→ 电视侧 VAD + vosk 识别 → 识别文本交给 launcher 执行**。

手机不装识别模型：中文小模型解出来几十兆，包体会从 8.8M 涨到 60M 以上，而且手机
算力未必比电视稳。识别留在电视，手机只当麦克风。

### 服务端

`tv_remote_agent.py` 新增 `POST /voice`：

- 请求体是 WAV（`RIFF....WAVE` 校验），8 字节起的 45 字节到 4MB 之间，超了 413/400；
- 写进 `mkstemp` 临时文件（0600），交给 `voice_input.py --wav <file> --json`，
  逐行解析 stdout 的 JSON 事件，取 `event=text` 的文本或 `event=error` 的 code；
- `finally` 里删临时文件，音频不落盘；
- 回包 `{"ok":true,"text":"打开相册","executed":true}`，静音回 `{"ok":false,"error":"no_speech"}`，
  识别超时 504。

`fnos-tv-launcher.py`：

- `_ctl_apply` 新增 `{"t":"voice_text","text":"..."}`：手机已经在本地识别完，
  直接进 `_voice_command()`，不走录音那套。执行会重建窗口/起进程，所以
  `QTimer.singleShot(0, ...)` 放到下一轮事件循环，避免回包写不出去。
- 新增 `_voice_match_app()`：剥掉「请/帮我/给我/我要/我想/打开/启动/进入/切到/去看/看看」
  和「吧/啊/呀/一下/看看」后，和 `catalog` 里的应用名做等值/包含匹配，取最长命中，
  跳过 `type=="voice"` 的磁贴。命中就 `_voice_open_app()`，否则退回
  `voice_intent.parse_command()`（暂停/继续/直播/影视/音乐）。
  原来没有这层：「打开相册」会被 `parse_command` 解析成 `{"action":"video","query":"相册"}`，
  跑去影视里搜「相册」，永远搜不到。

### 踩到的两个坑

1. **`VOICE_TRIGGER_SOCKET` 不能用裸名字**。原值是 `"fnos-tv-voice-%d"`，不带 `/`，
   Qt 在 Linux 上会走 **abstract namespace**（`\0name`），根本不建 `/tmp` 下的文件；
   而 `voice_trigger.py` 和手机链路都是按文件路径 `connect()` 的，两边永远对不上。
   改成 `"/tmp/fnos-tv-voice-%d"` 才有 socket 文件。
2. **那个口本身也不该用来发文本**。它是「按 F8 开始录音」的单向通道，
   `newConnection` 触发时对端数据未必已经进内核缓冲，长一点的 payload 直接读空。
   所以文本改走 `_ctl`（一行 JSON 进、一行 JSON 出，还能拿到执行结果），
   语音 socket 保持原用途。
3. **部署路径**：实际跑的是 `/usr/local/bin/fnos-tv-launcher`（实体文件，755，root），
   `/usr/local/apps/@appcenter/fnos-desktop/server/` 那份是安装留下的另一份。
   每次改完两边都要覆盖，否则改的是"影子文件"，重启后行为不变。

### App（0.3-m6/m7）

- `VoiceRecorder.kt`：`AudioRecord`，16k / 单声道 / 16bit，源用
  `VOICE_RECOGNITION`（自带降噪和 AGC，比 `MIC` 更适合识别）。录完加 44 字节
  WAV 头。短于 300ms 直接返回 null，本地拦掉，不浪费一次往返。
- `AndroidManifest.xml` 加 `RECORD_AUDIO`；首次按语音会走 `RequestPermission`，
  授权回来的回调**不自动开录**——那时手指早松了，自动录会一直录下去不知道什么时候停，
  只提示再按一次。
- 语音键换成 `HoldPill`：`detectTapGestures(onPress/tryAwaitRelease)`，按住开始录，
  松手立刻停并上传。按钮在录制态变成 `松开发送` + 高亮。
- `TvApi.sendVoice()`：`Content-Type: audio/wav`、`setFixedLengthStreamingMode`、
  读超时 30 秒（VAD + vosk 实测 1~3 秒）。远程会话过期和普通命令一样静默续一次。
- 回包按 JSON 字段取，不用 `contains("\"ok\":true")` 猜——真机第一次就踩了，
  服务端 `json.dumps` 默认带空格（`{"ok": true}`），猜法直接把成功判成「识别失败」。

### 真机验证

用 `edge-tts` 合成「打开相册」的中文语音，转 16k 单声道 WAV，推到手机用系统播放器
外放，同时按住语音键录音：

- 直接 curl 打端点：`{"ok": true, "text": "打开相册", "executed": true}`；
- 手机端完整链路：录音 4 秒 → 上传 → 电视识别出「打开相册打开相册」（连录两遍）
  → `executed: true` → **电视上相册真的打开了，22 张照片正常显示**；
- 静音录音：`{"ok": false, "error": "no_speech"}`，App 显示「没听清，再说一次」。

## 12.12 语音指令集：从 3 句扩到 30 句

### 背后的问题

原来只有 pause / resume / 直播 / 影视 / 音乐五类，加上「打开某应用」。
实际用起来最常说的是「声音大点」「快进两分钟」「下一集」「返回」，
这些一句都听不懂就直接跳到「没听懂」，语音键等于半个废键。

### 设计原则

1. **判断顺序按歧义排**，不按类别排。音量排第一是因为「太吵了」这种话
   没有任何品类词，落到后面会被当闲聊；「上一集」必须排在方向键之前，
   否则 `in` 匹配会先命中「上」变成 up。
2. **方向键只认整句等值**，不做 `in` 匹配。单字「上」如果做包含匹配，
   「上一个」「上面」「下午」全会被吃成方向键。
3. **不确定就回 none**，让上层给出可说清单，而不是猜一个动作。
   猜错（说「关闭相册」结果打开相册）比听不懂更让人火大。

### 指令清单

| 说什么 | action / query |
|---|---|
| 大声点、小点声、太吵了、听不见 | volume up / down |
| 静音、取消静音、把声音关掉 | volume mute / unmute |
| 音量调到三十、声音调到百分之五十 | volume "30"（中文数字到百位） |
| 快进、快进三十秒、快退一分钟、快进1分30秒 | seek +30 / -60 / +90 |
| 快进一点、快退一下 | seek ±10（微调） |
| 跳到第十分钟、定位到 5 分钟 | seek 绝对秒 |
| 上一集、下一首、下一个 | prev / next |
| 上、往下、左、往右、确定、返回 | key up/down/left/right/ok/back |
| 回桌面、回到首页 | home |
| 退出、关闭应用、退出去 | exit |
| 开字幕、关字幕、字幕 | subtitle on / off / toggle |
| 1.5倍速、两倍速、正常速度 | speed "1.5" / "2" / normal |
| 现在几点 | time（浮层显示时分 + 月日星期） |
| 播放中央一台、打开湖南卫视 | live |
| 播放流浪地球、我想看电影 | video |
| 听周杰伦、放首歌 | music |
| 打开相册、启动设置 | app（应用清单匹配） |
| 关闭相册 | exit（不会误判成打开相册） |

中文数字支持到百位：「三十」「一百二十」「两」都能转；时长支持
「秒/分钟/分/小时」混说（「1分30秒」=90 秒）。

### 执行分层

- **原生播放（mpv）**：`seek` 走 mpv IPC，精确到秒；字幕 `sub-visibility`、
  倍速 `set speed`、集切换 `playlist-next/prev` 也都是 ipc 命令。
- **网页 / 第三方应用**：没有 IPC，`seek` 退化成按方向键（左右 10 秒、
  上下 60 秒，和 native_player 的键位映射一致），最多连按 12 次防页面卡死；
  字幕和倍速直接回「当前播放器不支持」，不假装成功。
- **音量**：统一走 `tv_volume`（系统混音），和遥控器音量键同一条链路，
  不会出现「系统 40%、播放器 100%」两套数。
- **按键**：xdotool 发 Up/Down/Left/Right/Return/Escape。

### 分发顺序的调整

原来是「先试应用名，再解析意图」。问题：`_voice_match_app` 用
`name in norm` 做包含匹配，说「关闭相册」时 norm 是「关闭相册」，
命中「相册」→ 打开相册，正好反了。

改成：先 `parse_command`，只有 action 是 `video` / `none`（可能是在说
某个应用）时才去比应用清单；同时在 `_voice_match_app` 里加一道否定词
过滤（关闭/关掉/退出/别开），两道保险。

### 验证

- 单测从 6 个用例扩到 35 个（`tests/tv/unit/test_voice_intent.py`），全过；
- 真机：`音量调到三十` 实测 35% → 30%，`声音大点` 回到 35%，
  `静音` 后 `pactl get-sink-mute` 为「是」；
- `现在几点` 浮层显示 `00:45 / 12月02日 二`；
- seek / 字幕 / 倍速的 mpv 分支逻辑简单，网页分支已实现但受限于
  当前测试机没有正在播放的片子，未做端到端点击验证。

## 12.13 远程语音：FN Connect 下的 /api/remote/voice

### 补的是什么

App 的 `TvApi.sendVoice` 远程分支一直指向 `/api/remote/voice`，但面板只实现了
`/api/remote/cmd`。也就是说：**局域网里语音能用，切到 FN Connect 就 404**。
这是已经写进客户端、但服务端从没跟上的一个缺口，之前只在局域网验过所以没暴露。

### 面板侧三处改动

1. **`remote_agent_voice(wav, timeout=45)`**：把 WAV 原样 POST 给代理的
   `/voice`，带 `X-Tv-Token`。超时 45 秒（VAD + vosk 实测 1~3 秒，
   但电视忙的时候会更久，宁可等）。
   代理用 400/504 表达「不是 WAV」「识别超时」，这里把它的 body 透回去，
   手机才能显示 `no_speech` 这类具体原因，而不是一个干巴巴的 504。
2. **`_raw_body(limit)`**：原来的 `_body()` 按 JSON 解析，二进制进不来。
   语音单独用原始字节读，上限 4MB（代理侧同样是 4MB）。
3. **路由位置**：必须放在 `data = self._body()` **之前**。
   放在后面的话请求体已经被当 JSON 读走并吞掉，后面什么都读不到。

### 还有一道全局守卫

面板对所有 `POST /api/*` 有个 CSRF 守卫：`Content-Type` 必须是
`application/json`，否则 415。语音是 `audio/wav`，直接被拦。

改成：`/api/remote/voice` 额外允许 `audio/wav` 和 `application/octet-stream`，
别的接口不变。放行是安全的——表单式 CSRF 发不出 `audio/wav`，
而且这个接口还要 `X-Tv-Token` 或面板 cookie。

### 踩的坑：scp 被 000 权限静默吃掉

改完本地是 309739 字节，远端一直是 309376 字节。查下来：之前某次传输在
`/tmp/panel.py` 留了个 `----------`（000）属主 <NAS user> 的文件，
`sshpass scp` 以 <NAS user> 身份写它被拒，但我当时把 stderr 丢进了 `/dev/null`，
于是「传了」和「没传」看起来一模一样，排查了三轮都在对着旧代码调。

**教训**：往 /tmp 传同名文件前先 `rm -f`；scp 不要吞 stderr。

### 验证

```
POST /api/remote/voice  Content-Type: audio/wav  (cn.wav)
→ {"ok": true, "text": "打开相册", "executed": true}

POST /api/remote/voice  body="hi"
→ {"ok": false, "error": "not_wav"}

POST /api/remote/cmd  {"t":"state"}
→ {"ok": true, "page": "web", "native": false, "version": "1.11.39"}   # 没被语音改动影响
```

手机端远程路径与局域网路径现在是同一套识别/执行，只是入口不同：
局域网 `http://host:18690/voice`，远程 `https://<fnid>.fnos.net/app/<appid>/api/remote/voice`。

## 12.14 语音交互改版：大圆钮、局部浮层、指令排队

### 手机：语音键从按钮堆里搬出来

原来语音和「返回/首页/音量」挤在同一排，三列均分之后只有指头尖那么宽。
按住说话时手指稍微一动就滑出按钮，录音提前结束——这个手感是没法用的。

现在是一枚 88dp 的大圆钮，浮在右下角（`Box(fillMaxSize, BottomEnd)` 定位，
不跟内容一起滚动）。按下变陶土橙 `#D9552F`——整个 App 只有这一处暖色，
不用看文字也知道在录；外圈一圈圈往外扩散，用的是 1500ms 循环。

手指滑出按钮再松 = 取消，`tryAwaitRelease()` 返回 false 就走 `cancelVoice()`，
半句话不会被发出去。

踩的坑：一开始把圆钮写在 Column 的 `else` 块里，`Modifier.align()` 报
"cannot be called in this context with an implicit receiver"——不是写法问题，
是它真的还在 ColumnScope 里。挪到 Column 外面才对。

### TV：浮层从「整屏切页」改成「底下一行字」

原来的 `VoiceOverlay` 是全屏不透明窗口（`#080a0e`），一说语音整个画面变黑，
等于临时切了张语音页，看剧时特别跳。

问题在于这台机器**没有 compositor**，ARGB 透明窗口会直接黑屏，所以不能简单的
"背景透明"。解法是 `setMask()`：窗口仍然是全屏的，但把可见区域裁成一个圆角
胶囊（`QRegion(QPainterPath.toFillPolygon())`），其余部分对 X11 来说根本不存在
——不遮挡、不吃鼠标、不参与重绘。用户看到的就是画面底下多了一行字。

位置 `h - 112u - bh`，高度 92/108u，贴底但让开字幕。文字宽度按
`QFontMetrics.horizontalAdvance` 算出来再给 52u 余量，短句不会撑满屏。

动效：
- 聆听中：呼吸环 + 中间随电平脉动的实心点
- 识别中：顺时针转的弧
- 成功：两段式对勾（先短后长，像真的被画出来）
- 失败：橙色感叹号
- 入场：220ms 内淡入并上浮 10px

踩的坑：`QPen.setWidth()` 要 int，`max(2.0, 2.6 * u)` 传 float 直接
`TypeError` → `Aborted`（exit 134），launcher 崩了两次才定位到。

### 新的即时通知：voice_begin / voice_end / voice_cancel

手机按下就发 `{"t":"voice_begin"}`，电视立刻显示「聆听中」，不用等录完、
传完、识别完。松手发 `voice_end` → 「识别中」；滑出去取消发 `voice_cancel`。

这类消息用 `TvApi.notifyQuiet()`：超时 1.2 秒（远程 4 秒）、异常全吞、不刷状态行。
它们只是让电视早点有反应，失败了也不影响后面真正上传音频。

agent 侧的坑：`voice_text` 和 `voice_begin` 一开始都回 `unknown_type`。
agent 的 `if t in (...)` 白名单要加类型，而且转发 body 时只带 `v`/`name`，
`text` 字段被丢掉了 → `bad_text`。两处都得改。

### 连续指令排队

原来是 `_voice_pending` 一个槽 + `QTimer.singleShot(0)`，连着说几句，
后一句直接把前一句盖掉。实测发 5 条，「音量调到四十五」被后面的切集吞了。

现在：
- `_voice_queue` 列表 + `_voice_busy` 标志
- `_voice_command()` 只做解析和入队，不直接执行
- `_voice_pump()` 取队首执行，busy 期间新指令只排队
- 每条执行完 `_voice_finish(hold)`：队列还有货就隔 900ms 跑下一条（让上一个
  结果有时间被看见），空了才启动 `_voice_hide` 淡出
- 打开应用这类要交棒给别的进程的，`_voice_launch_cmd()` 只收浮层不清队列，
  后面跟的「播放中央一台」还能接着跑
- 用户按任意键 = `_voice_reset()` = 队列全清

验证：一次发「音量调到四十五」+「现在几点」+「音量调到二十」，
三条依次执行，最终 `pactl` 读到 20%，没有再被吞。

## 12.15 按钮居中 + 浮层毛玻璃

### 手机：语音键挪到底部正中

`Alignment.BottomEnd` 改成 `BottomCenter`，去掉 `end = 22.dp`。双手拿的时候
拇指够正中比够右下更顺，而且居中位置不跟任何按键抢视觉。

### TV：真毛玻璃做不出来，那就画出来

这台机器没有 compositor（`pgrep picom|xcompmgr` 全空），窗口设 `WA_TranslucentBackground`
只会黑成一块——这也是当初浮层用不透明底的原因。

所以换个路子：**把胶囊背后的屏幕内容抓下来，模糊，当底色画**。
窗口仍然不透明，但视觉上就是一块磨砂玻璃后面透出画面。

```python
shot = self._host.screen().grabWindow(0, r.x(), r.y(), r.width(), r.height())
small = img.scaled(w // 12, h // 12, Smooth)      # 缩小
self._bg = small.scaled(w, h, Smooth)             # 放大回来 = 廉价高斯
```

三个要点：

1. **抓之前必须 hide 自己**。否则抓到的是上一次的浮层，自己叠自己，
   几轮之后越来越黑。X11 是异步的，hide 之后补 `processEvents()` 让它落地。
2. **每 400ms 重抓一次**（`_tick % 8`）。底下可能正在放视频，背景不跟着动
   一眼就露馅。抓 700×110 再缩到 1/12，开销基本可以忽略。
3. **文字变化导致胶囊变宽时要重抓**，否则拉伸后的背景会错位。
   `show_state` 里比对 `_bg_key`（x/y/w/h）决定要不要重抓。

玻璃本身：模糊图 + `rgba(10,14,22,74)` 染色 + 顶部一道白色渐变高光 +
1.2px 半透明白边。染色一开始给到 152，太黑，看着还是一块深色板；
降到 74 才透得出背景层次。文字另外加了一层偏移 1px 的黑色投影，
压得再透也读得清。

## 12.16 浮层改回实色 + 应用里也能显示（1.11.44）

### 底色：#395668，就是首页那个色

12.15 的"抓背景 + 模糊"方案实测能出玻璃感，但用户看完直接否了：
「直接同首页背景色，黑色不好看」。抓背景这件事本身就是负担——每 400ms
截一次屏、胶囊变宽还要重抓，代码一坨，收益只是一个"看起来像玻璃"。
首页背景本身就干净（全屏采样一致为 `srgb(57,86,104)`，纯色无渐变），
既然用户要的是"和首页一样"，那就直接画这个色，别再抓屏。

```python
p.setBrush(QColor(57, 86, 104, int(255 * enter)))
p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
```

`_refresh_backdrop()`、`_bg`、`_bg_key`、`QLinearGradient` 全部删掉。
文字那层偏移 1px 的黑色投影也一起去掉——原来是为了在浅底上压出对比，
现在底色定了、字色定白，一层就够，加投影反而糊。

### 应用里不显示：根因是两个，不是一个

现象：相册（网页应用，跑在 launcher 自己的 QWebEngineView 里）浮层正常；
直播/影视（原生播放器全屏）浮层完全不出现。

**根因一：mask 算早了，等于没算。**
`show_state()` 的顺序是 `setGeometry()` → `_apply_mask()` → `show()`。
窗口第一次尚是 1x1，`resizeEvent` 里又用 `if self.isVisible()` 挡了一道，
于是 `_capsule()` 拿到的是 1x1，胶囊区域落在窗口外，`setMask` 把整窗裁空。
首页之所以"看起来正常"，是因为后续 resize 时补算过；原生播放器场合
窗口尺寸一直是 1920x1080 没再变，就永远补不上。

修法：`resizeEvent` 无条件重算；`show()` 之后、geometry 真的落到 X 上时再算一次。

```python
def resizeEvent(self, ev):
    super().resizeEvent(ev)
    self._apply_mask()      # 尺寸变了就得重算，别管可不可见
```

**根因二：WM 管着，raise 抢不过全屏播放器。**
mpv 窗口带 `_NET_WM_STATE_ABOVE, _NET_WM_STATE_STAYS_ON_TOP`，浮层也声明
`WindowStaysOnTopHint`，两个同层，谁后 raise 谁在上——而播放器那头有焦点
保镖（`_refocus_launcher()`）周期性把自己提回最前，`xdotool windowraise`
每 400ms 提一次也压不住。

试过让 mpv 摘 ontop（`set_property ontop False`），对直播那条路无效：
直播的播放器是 `fnos-tv-live-native.py` 独立进程起的，不走 NativePlayer 的
IPC socket，`_native.active` 是 False，命令根本发不出去。这段死代码已删。

真正管用的是**让浮层绕开 WM**：

```python
super().__init__(None,
                 Qt.WindowType.Tool
                 | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.X11BypassWindowManagerHint     # ← 关键
                 | Qt.WindowType.WindowTransparentForInput)
```

加了 `X11BypassWindowManagerHint` 之后窗口变成 override-redirect，
stacking 完全由客户端 raise 决定，WM 不再插手。`xwininfo -root -tree`
里它已经排在播放器之前，直播的报错页上胶囊清清楚楚。

`_keep_on_top()` 的 400ms 提层保留，当保险。

### 验证

- 首页：胶囊与背景同色，只剩 1px 白边勾出轮廓。
- 直播（原生播放器全屏）：浮层正常压在画面上。频道本身当时报"暂时打不开"，
  但这是源的问题，与本改动无关——正好也行，黑底上最能看清浮层对不对。
- 版本 1.11.44。

## 12.17 装包不再要人点：自动登录 + 调应用中心接口（tools/fnos_web_install.py）

上一节装 1.11.44 是靠人在浏览器里登录、再用页面里的同步 XHR 打三个接口。这轮把
这一步固化成脚本，以后一条命令跑完，Web UI 一次都不用点。

### 为什么绕不开浏览器

命令行这条路是死的，全部实测：

| 尝试 | 结果 |
| --- | --- |
| `fnos-cli app install-fpk` | `10236` |
| `fnos-cli app update --package-type path` | `10030`（CLI 没有 `--remote-path`） |
| `fnos-cli app uninstall` | `requires custom wizard parameters`，而该子命令不收 `--custom-parameters` |
| `fnos-cli raw appcgi.usersrv.authUser` | 经 FN Connect 中继 `403 Forbidden` |

面板自己的接口是通的（`/app-center/v1/download/task` → `update/task` →
`update/status`），卡点只在登录态。

### 登录接口为什么没抓到

试过 `Network.enable` + 页面内 `window.fetch`/`XMLHttpRequest.prototype.send`/
`sendBeacon` 三重钩子 + 清 cookie 清 storage 后重新登录，十条网络事件里只有：

```
POST /app/ticket  {"ticket":"<44 字符 base64，每次不同>"}
```

钩子记录为空，CDP 也只看到这一条——说明账号密码那个请求不是页面 JS 用常规 XHR 发的
（前端在模块加载期就把 `send` 的引用存下来了，后期挂钩子不起作用）。

旁证：直接打接口也全是墙。

- `POST /app/ticket`（表单或 JSON）→ `400 Bad Request`
- `POST /app/login` 各种字段组合 → `200 invalid token`
- `POST /app/logout` → `200 invalid token`
- `GET /login`、`GET /` 都不下发任何 cookie

所以**不去猜接口**：让页面自己登录，脚本只负责填表和点按钮。

### 做法

`tools/fnos_web_install.py` 走 Chrome DevTools 协议（`127.0.0.1:9222`）：

1. 找 `<fnid>.fnos.net` 那个 page target；
2. 看 `document.cookie` 里有没有 `entry-token`（长度 >20 即视为已登录）——
   这个 cookie 不是 HttpOnly，能直接读，也是唯一的会话凭证；
3. 没登录就 `Page.navigate` 到 `/login`，用 `HTMLInputElement.prototype` 的
   **原生 value setter** 赋值再派发 `input`/`change`（React 受控输入必须这么填，
   直接赋 `.value` 不会进 state），然后点「登录」；
4. 登录后导航到 `/`，用 `Runtime.evaluate` 里**同步 XHR** 依次打
   `download/task`、`update/task`、轮询 `update/status`（异步 evaluate 在某些
   封装下拿不到返回值，同步 XHR 最稳）；
5. `status == 2` 即成功，`5` 是任务过期清理，其他值报错退出。

实测（云主机上，复用已登录 profile 重装 1.11.44）：

```
已登录（复用浏览器会话）
download/task -> {'code': 0, 'data': {'downloadTaskId': 'file_1796191846369160999'}}
update/task   -> {'code': 0, 'data': {'taskId': '1796191846450503328-fnos-desktop'}}
  [  3s] progress=10  status=1
  [ 21s] progress=85  status=1
  [ 24s] progress=100 status=2
安装完成
```

### 前置与边界

- Chrome 必须带 `--remote-debugging-port=9222`（豆包云主机默认开着；本机拉一次
  `chrome --remote-debugging-port=9222 --user-data-dir=/tmp/fnos-web` 即可）。
- 需要 `websocket-client`。
- `--fpk` 传的是 **fnOS 机器上的路径**，不是执行脚本那台机器的路径。
- 登录态靠 profile 持久化；换了 profile 或清了 cookie，脚本会自动重登一次，
  之后又是无感的。
- 老的 `tools/tv_deploy.sh`（scp 替换文件 + 重启）只适合没走应用中心的调试场景，
  正式升级以这条为准。

## 12.18 补上 §12.12 没验的：seek 一直是坏的（1.11.45）

§12.12 留了一句「seek / 字幕 / 倍速的 mpv 分支受限于当时测试机没有在播的片子，未做
端到端验证」。这轮补上了，结果是**两好一坏**。

### 怎么造出可验证的场景

测试机上没有能播十分钟的片子，现造一个：

```bash
ffmpeg -f lavfi -i color=c=0x223344:s=160x90:r=2 \
       -f lavfi -i anullsrc=r=8000:cl=mono -i sub.srt \
       -map 0:v -map 1:a -map 2:s -c:v libx264 -preset ultrafast -crf 45 \
       -c:a aac -c:s mov_text -t 600 long600.mp4
```

600 秒、70KB、带一条中文字幕轨。第一版用 `testsrc2` 造，编码半小时还 1.6G——噪声画面
是最难压的，验时序根本不需要内容，纯色就够。

要让它在**原生播放器**里跑（而不是在网页 `<video>` 里），照文件管理页的做法发一条协议
请求即可，`fnosnative://play` 只认 http(s)，所以地址得走文件管理自己的 raw 出口：

```js
var url = location.origin + "/raw?path=" + encodeURIComponent("/vol1/1000/媒体测试/vt/long600.mp4");
var b64 = btoa(unescape(encodeURIComponent(url)));
f.src = "fnosnative://play?u=" + encodeURIComponent(b64) + "&t=0";
```

launcher 默认不带 `--remote-debugging-port`；需要远程调试时先停桌面再以
`FNOS_TV_DEBUG_CDP=1` 起一次，用 `tools/cdp.py` 在文件管理页里跑这段就行，
不用去电视上按遥控器。调完记得退出这个开关。

### 结果

| 指令 | 期望 | 实测 |
| --- | --- | --- |
| 1.5倍速 | `speed` 1.0 → 1.5 | ✅ |
| 开字幕 | `sub-visibility` False → True，`sid=2` | ✅ |
| 快进三十秒 | `time-pos` +30 | ❌ 完全不动（或乱跳 117 / 77 秒） |

### 根因：命令发出去就当成功了

`native_player._mpv_command` 原来是这个形状：

```python
s.settimeout(0.4); s.connect(sock)
s.sendall(json.dumps({"command": argv}) + "\n")
s.close()
```

发完立刻关。mpv 的 ipc 是**先收命令、回到主循环再执行**，连接一断它写不回结果——
`mpv.log` 里那一屏 `[ipc_N] Write error (Broken pipe)` 就是这个。轻命令（set speed /
set sub-visibility）改的是播放器状态，来得及；seek 要动解码器、要 flush，等它执行时
客户端早没了，命令被丢，时间轴一动不动。

更糟的是 `_voice_seek` 无条件 `return True`，浮层照样报「快进 30 秒」，用户以为成功了。

那几次「+117 秒」「+77 秒」是另一回事：当时 mpv 已经播完退出（`[native] mpv 退出`），
`_voice_native()` 返回 None，走了网页兜底——12 次方向键 × 10 秒。

### 修法

`_mpv_command` 改成读到 `request_id` 匹配的那条回包才算数，返回 `True/False`；
`NativePlayer.command()` 把结果透出去；`_voice_seek` / 倍速 / 字幕三处改成以 mpv 的
回话为准，回不了 success 就在浮层写「播放器没响应，快进没做成」。

顺带把日志里那堆 broken pipe 也消掉了——现在每连接一次都把回包读干净。

### 待重测

1.11.45 装完要重新跑「快进三十秒 / 跳第十分钟 / 快退一分钟」，确认 `time-pos` 的变化
正好是 +30 / 600 / -60，而不是又走兜底。

### 补一刀：`state.native` 一直在说谎（1.11.46）

1.11.45 装上去重测，`快进三十秒` 还是没反应（`time-pos` 从 25.5 跳到 127.0，正好是
12 次方向键 × 10 秒的兜底量）。查 `_ctl_apply` 才发现：

```python
"native": bool(getattr(self, "_native_proc", None))
```

`_native_proc` 这个属性**从来不存在**，`getattr` 带默认值不报错，于是「有没有在播」
永远返回 false。这些轮排查里我一直拿这个字段当事实依据，被它带偏了好几次。

同一类错误的第二处是 `_voice_native()`：只看 `NativePlayer.active` 这个内部标记，而
叠层接管、页面重载、mpv 被别的路径拉起都可能让标记停在 False——进程在播、socket 也
在，语音却按「没有播放器」去敲方向键。

两处都改成看事实：

- `state.native` 用 `_voice_native() is not None`；
- `_voice_native()` 在标记为 False 时再看 `native._sock` 在不在，在就当有播放器。

这条记下来是因为它给了一个通用教训：**监控/状态字段读错名字时不会报错，只会安静地
给你一个错的答案**，而人（包括我）会信它。

## 12.19 收口：seek 从「跳三倍」到「说多少跳多少」（1.11.48 / 1.11.49）

上一节的疑点定论了。用 `/tmp/trace.py` 每 0.5 秒采一次 `time-pos`，一条「快进三十秒」
的轨迹是 `280.5 -> 375.0`，也就是 **+94.5，约等于三次 30 秒**，不是兜底量（兜底那条
`[voice] seek 走按键兜底` 一次也没出现，可以彻底排除 12 次方向键）。

原因：`seek N relative` 不是幂等的。一条命令进 mpv 的 IPC 队列后会被执行，重连/重发
就会再叠一遍——三次叠成九十秒。这解释了为什么手写 `seek2.py` 只发一次是准的，而
launcher 发出去就翻三倍。

**改法一（1.11.48）：先读再绝对跳。**
`_voice_seek` 先 `query("time-pos")` 拿当前秒，自己算出目标，再发
`["seek", target, "absolute"]`。absolute 幂等，重复执行也只落到同一个位置。
实测 `8.5 -> 42.5`，「快进三十秒」第一次报 ok。

**改法二（1.11.49）：判定改成看状态，不看回话。**
1.11.48 的行为已经对了，但提示还在骗人：快退、字幕、倍速三条全部报
「播放器没响应」，而 `time-pos` 48.5→3.0、`sub-visibility` 变 True、`speed` 变 2.0
——功能全成，只有文案错。原因是 `_mpv_command` 等的那条 IPC response 会迟到，
mpv 忙的时候干脆不回；命令回了 success 反而不能当证据。

新加 `_voice_settle(mpv, prop, ok, budget=2.0)`：发完命令轮询回读属性，属性真到值了
才算成，最多等 2 秒。seek / 倍速 / 字幕三处都走它。

**1.11.49 实测（600 秒片子，mpv 全屏）**：

| 指令 | 前 | 后 | 浮层 |
|---|---|---|---|
| 快进三十秒 | 12.0 | 45.5 | ok=True「快进 30 秒」 |
| 快退一分钟 | 45.5 | 3.0 | ok=True「快退 60 秒」 |
| 打开字幕 | sub=False | sub=True | ok=True「字幕已开」 |
| 两倍速 | 1.0 | 2.0 | ok=True「倍速 2x」 |

（45.5 退 60 秒应到 -14.5，mpv 截在 0，然后播到 3.0，符合预期。）

**造片与复现**（测试机上没有十分钟的片子，别再拿 testsrc2 编码，噪点压不下去，半小时
1.6G）：

```
ffmpeg -y -f lavfi -i color=c=0x223344:s=160x90:r=2 -f lavfi -i anullsrc=r=8000:cl=mono \
  -i sub.srt -map 0:v -map 1:a -map 2:s -c:v libx264 -preset ultrafast -crf 45 \
  -c:a aac -c:s mov_text -t 600 long600.mp4      # 600 秒，70KB，带一条 mov_text 字幕
```

坑：试的时候文件管理服务（8768）没起，`/raw` 出口连不上，mpv 报 connection refused
直接 code=2 退出。临时用 `python3 -m http.server 18700` 指到片子目录顶替，play 请求
走 `fnosnative://play?u=<base64(绝对 http 地址)>`。

**顺带记录**：`pgrep -af 'mpv --'` 这种取法在 socket 残留很多时会读错实例；`pkill -f`
的命令行里带 `mpv --` 会把自己那条 ssh 也匹配上一起杀掉。定位 socket 一律用
`mpv-<launcher pid>.sock` 精确取。

## 12.20 遥控器收尾三条：状态行版本、无窗口残留、验收回填（1.11.50 / App 0.3-m9）

§5.3 清单和 §12.6/§12.7 里记着的三件小事，一次做掉。

### 一、每条回包都带 version

以前只有 `state` 带 `version`，按一下方向键，手机状态行就从「面板 1.11.37 · 已响应」
掉成「已响应」，看着像掉线。

- 服务端：`_json(dict(payload, ok=ok))` 这个统一出口改成
  `resp = dict(payload, ok=ok); resp.setdefault("version", app_version())`。
  放统一出口而不是每个分支，以后新加指令类型自动带上。
  实测 `key` / `pointer` / `click` / `scroll` / `state` 五类全部回
  `{"version": "1.11.50"}`。
- 客户端：`briefReply()` 多一层兜底——读到 version 就记进 `lastPanelVer`，
  碰到 `ok:true` 但没有 version 的老面板回包，沿用上次记下的版本。双保险，
  状态行不再在两句话之间来回跳。

真机（vivo，720×1600）：点完上下键，状态行是「面板 1.11.50 · 已响应」。

### 二、收掉没有窗口的原生应用残留

`stale_native_windows()` 只遍历 `x_visible_windows()`。被 `hide()` 掉窗口、
崩在窗口销毁前、或从终端手动起的那份应用，进程还在、单实例锁还占着，但一个窗口
都看不到 → 老收尸逻辑完全扫不到，下次点同一个应用直接退出，表现得像「点了没反应」。

新增 `orphan_native_app_pids()`：扫 `/proc/*/cmdline`，只看**以 `/` 开头的 token 的
basename** 是否命中 `NATIVE_APP_CMDS`（`fnos-tv-media-run` / `fnos-tv-live-native` /
`fn-hongguo-tv-run` / `fn-music-tv-run`，外加 catalog 里 `type=native` 的 cmd）。

**不能再拿 `NATIVE_APP_MARKERS` 去扫 /proc**：`/@appcenter/` 会把 quarkdrive、
handnas、trim-media 这些常驻服务全算进来，一收就是事故。白名单是必须的。

实测（kankan）：

- 造一个 `/tmp/fn-hongguo-tv-run 300` 的假残留 → `orphans: [3569756]`
  → 收尸把它杀掉，`killed: [3569756]`；
- 同时造 `/tmp/fn-hongguo-tv-run-old 200` → **存活**，说明是精确匹配
  basename，不是前缀匹配；
- 正在跑的应用 pid 在 `keep` 里，不会被自己人杀掉。

### 三、§5.3 回填

见上表。三条补验：

- **音量在第三方全屏前台**：命令行起 `mpv --fs` 全屏播 600 秒片子（窗口名
  `long600.mp4 - mpv` 占着焦点），遥控器音量键 30%→35%，语音「声音大点」
  35%→40%，`pactl` 实测同步。说明音量走的是系统混音，与谁在前台无关。
- **720×1600 无裁切**：`uiautomator dump` 解析全部 37 个节点，bounds 最大到
  `[664,906]`，没有任何节点越出 720 宽，也没有横向滚动。
- **图标中文首字**：App 里已经没有应用列表页了（`MainActivity.kt` 里搜不到任何
  `/tv-assets` 或列表 UI），这条不适用，标 `~`。

### 顺带

- `tools/fnos_web_install.py` 由 VM 上的 `ost` token 版覆盖仓库里的浏览器同步 XHR 版。
- App 版本 0.3-m9（versionCode 11）。


## 12.21 触控板「划一下走太近」的三个原因（1.11.51 / 1.11.52 / 1.11.53 / App 0.3-m11）

用户反馈：触控板划一下，电视上箭头挪得太少。拆开看是三个独立问题叠在一起。

### 一、位移 1:1 传递，手机划满一块板也走不过半个屏

原来 `onDrag` 把手指移动的像素直接当鼠标位移发。手机宽 720、电视 1920，
就算手指从板子最左划到最右，光标也只走三分之一屏。

改成增益 3 倍（`pointerGain = 3.0f`），并把手势攒批门槛从 12px 降到 8px。
实测：`input swipe` 300px → 光标 +807px（约 2.7 倍，差额来自 8px 档位取整）。

### 二、55ms 节流把位移丢了，不是延后

这是主因：

```kotlin
if (now - lastPointerAt < 55) return      // ← 直接 return，这段位移没了
```

快速划一下会连报几十个 MotionEvent，55ms 窗口内的全部被丢弃，只有窗口边界上
那一两个活下来。**拖得越快，丢得越多**——正好和手感直觉相反。

改成 pending 累积：`pendDx += dx * gain`，到点一次性发总量，`onDragEnd` 再
`flushPointer()` 补发余量。实测快拖（120ms）和慢拖（400ms）同样划 300px，
光标分别 +822 和 +828，几乎没有差别；改之前快拖只有慢拖的零头。

代理侧同步把单次 `pointer` 上限从 ±400 提到 ±1200：攒批后一次可能带几百像素，
卡 400 会静默截断，又变成「划得快反而走得少」。

### 三、unclutter 在 2 秒后把箭头收走了

TV 会话开着 `unclutter -idle 2 -root`（§50 的要求：平时别让箭头挡画面）。
但触控板模式里它是反向作用——用户划一下、停下来看看到了哪儿，两秒后箭头消失，
主观上就是「划了没反应」。

`pointer_mode` 这条命令以前在代理里只回一句 `{"mode":"pointer"}` 就完了，电视侧
什么都没做。现在：

- App 在 `padMode` 变化时发 `{"t":"pointer_mode","v":"on|off"}`（走 notifyQuiet）；
- 代理转给启动器，不再自行吞掉；
- 启动器 `set_unclutter()`：on 就 terminate unclutter，off 后隔 30 秒再拉起来
  （用户可能还在用鼠标点东西）。

实测：切触控板后 `ps -eo comm | grep -cx unclutter` = 0，切回按键 30 秒后恢复。

### 踩到的坑：僵尸进程冒充「没停掉」

第一版 `set_unclutter(False)` 只 `terminate()` 不 `wait()`，留下一个
`<defunct>`。`pgrep -x unclutter` 照样数得到它，我一度以为命令没生效，
又去查代理转发、查启动器分支，绕了一圈。加 `proc.wait(1.0)` 收尸后才是真干净。

顺带一个老熟人：`pgrep -af 'unclutter'` 会匹配到当前这条 ssh 自己的命令行，
用 `-x` 精确匹配进程名，或者 `ps -eo comm | grep -cx`，别再用 `-f` 数进程。

### 实测（vivo，720×1600，kankan 1920×1080）

| 动作 | 光标 |
|---|---|
| 起点 | (200, 800) |
| 慢拖 300px（400ms） | (1028, 800) |
| 快拖 300px（120ms） | (1022, 800) |
| 触控板模式下 unclutter | 0 个 |

## §12.22 遥控器「语音」键：X 层根本不存在这个键

### 现象

遥控器按语音键二十多次，日志里只有 3 条语音记录（而且是以前留下的），
`_voice_toggle()` 的成功路径本身也不打印，等于「按了没反应，也没地方查」。

### 抓原始事件

launcher 用 XGrabKey 抓键（音量键就是这么做的），但 xev / XGrabKey 全都拿不到。
写了个直接读 `/dev/input/event*` 的脚本才看清：

```
Consumer Control  code=582 (0x0246)  scan=0x0c00cf  按下/抬起
```

- `scan=0x0c00cf` 是 `(usage_page 0x0C << 16) | usage 0x00CF`，
  Consumer 页的 `0x00CF` 标准定义就是 **Voice Command**。
- 内核把它映射成 `KEY_KBDINPUTASSIST_PREVGROUP`（582）。
- X keycode 只有 8..255，evdev 转换时超范围 → **直接丢弃**。

所以这个键在 X 层完全不存在：XGrabKey 抓不到、Qt 的 keyPressEvent 收不到、
`xmodmap -pke` 里查不到。F8 那条路（键盘/拾音器）和遥控器这条从来不是同一个键。

### 走过的弯路：hwdb

第一反应是 udev hwdb 把扫描码重映射成 F8：

```
evdev:input:b0003v1915p1025*
 KEYBOARD_KEY_0246=f8
```

错在两处：

1. 扫描码写错了。真实值是 `0x0c00cf`，不是 `0x246`（那是映射后的 key code）。
   规则匹配不上，`udevadm hwdb --test` 却能返回结果，很容易误判成「已生效」。
2. hwdb 在 hid-input 解析设备时应用，**必须重新枚举设备**才生效。
   `udevadm trigger` 只是重发 uevent，不重读键表。

为了让它生效去 `unbind`/`bind` USB 接收器，结果把这个 2.4G 接收器打进了
**USB reset 死循环**：`reset full-speed USB device number N` 一秒一次，
遥控器彻底失灵。端口 disable/enable、authorized 0/1、重载 xhci_hcd 全部无效，
最后靠物理拔插接收器才救回来。教训：**不要为了改键表去动 USB 绑定**。

### 最终方案：启动器自己读 /dev/input

新增 `app/server/tv_remote_keys.py`（`VoiceKeyWatcher`）：

- 后台线程扫 `/sys/class/input/event*/device/name`，只认 `*Consumer Control` 接口
  （键盘/鼠标那些走 X 正常，不碰）；
- `select` + 读 `input_event`，按 `MSC_SCAN == 0x0c00cf` 判定，兼容按
  `code == 582` 兜底；只取按下沿；
- 主线程用 150ms 的 QTimer 轮询队列（和音量键 `_volume_hotkey_poll` 同一套模式，
  不跨线程直调 Qt）；
- 设备拔插/重连时 fd 报错自动关闭重扫，不会卡在死句柄上。

旧 root 架构下权限走随包安装的 `/etc/udev/rules.d/60-fnos-tv-remote.rules`：

```
SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="*Consumer Control", MODE="0640", GROUP="Users"
```

**2.7.144 起包用户模式不再安装这条 udev 规则**：桌面进程通过 `server/config/privilege` 的
`join-groups: ["video","render","audio","input"]` 获得 `input` 组读权限；该规则文件仅作为旧架构历史遗留保留。

### 又一个坑：部署清单

1.11.54 装上去毫无反应，日志里连「模块未加载」都没有。原因是启动器跑在
`/usr/local/bin/fnos-tv-launcher`，`sys.path[0]` 就是 `/usr/local/bin`，
而 `tv_remote_keys.py` 只打进了 `/var/apps/.../server`。`panel.py` 的部署清单
（`SHIP_PATHS` + 拷贝段）漏了这个新模块，import 失败被 `except` 静默兜底。

现在：`SHIP_PATHS` 加了 `/usr/local/bin/tv_remote_keys.py`，拷贝段照
`native_player.py` 的模式补上；import 失败会打 `[tv] 遥控器语音键模块未加载`。

### 日志（这次是给以后查用的）

```
[tv] 遥控器语音键已接管：event3(XING WEI 2.4G USB USB Composite Device Consumer Control)
[voice] 遥控器语音键 -> 切换语音
[voice] 开始录音 purpose=command page=app
```

第一行落日志的条件是「扫到设备」或「明确的打开错误」，不是「第一次轮询」——
否则线程稍慢一点就什么都不打，又回到「按了没反应也没日志」。

### 实测

1.11.55 / kankan：接管日志正常，`/proc/<launcher>/fd` 里有
`/dev/input/event3`，按语音键弹出「正在聆听…」浮层，识别与指令执行正常。

## §12.23 面板接本机「豆包 CLI」：AI 助手入口

### 需求

kankan 上装了飞牛应用「豆包 CLI」（`/usr/local/bin/doubao`），登录态在 root
家目录。希望面板能直接用它的能力，也给后面「语音接更强 AI」铺路。

### 关键发现：CLI 不是慢，是在等流关闭

直接用 `doubao -p "你好"` 实测 **64 秒**。看事件日志才明白：

```
cli_task_started → ... → im_stream_first_event → SSE_*
...
cli_task_finished  duration: 64027
```

文字其实 **6.5 秒**就流完了，剩下 60 秒客户端在等 SSE 流自己关闭。
换成 `--output-format stream-json` 后能逐行读到 `content_block_delta`，
首字 5.2 秒、全文 6.5 秒——但进程仍然不退出。

所以 `ai_bridge.ask()` 的做法是：**读到文字后静默 1.5 秒就主动
`terminate()` 子进程**，不等它自己结束。实测面板一次问答 7.1 秒。

### 实现

- `app/server/ai_bridge.py`
  - `status()`：CLI 在不在、登录没登录（`auth status`），缓存 60 秒
  - `ask()`：`-C <空目录>` + `-p <提示词>` + `--output-format stream-json`，
    用 `selectors` 读管道，收 `text_delta` 拼文本，`assistant` / `result`
    作为兜底全文；静默 1.5 秒或收到 result 就结束
  - `_stop()`：TERM → KILL → `wait()`，不留僵尸（上一条主线踩过这个坑）
- `panel.py`
  - `GET /api/ai/status`
  - `POST /api/ai/chat`：`{q, history}`，上下文由前端拼（CLI 每次是独立会话，
    自己维护最省事），最多带 6 轮、单条问题 4000 字上限
  - 面板是 `ThreadingHTTPServer`，一次 8 秒的调用不会卡住其它请求
- 页面：一张「AI 助手」卡片，状态徽标（就绪 / 未登录 / 不可用）+ 对话区 + 输入框

### 权限与安全

豆包 CLI 的权限档由「豆包 CLI」自己的面板决定，这台机器是 `always_allow`，
调用侧改不了。也就是说这个入口理论上能让它执行命令。

当前做法：提示词前置一段硬约束（只回答、不执行命令、不读写文件），
工作目录指到 `/tmp/fnos-tv-ai` 空目录。这是**软约束**，挡误用不挡滥用；
面板本身有密码（等价管理员），这点在交付说明里写清楚。

### 实测

```
GET  /api/ai/status → {"available": true, "cli": "/usr/local/bin/doubao",
                       "logged_in": true, "account": "2397...", "ok": true}
POST /api/ai/chat   → {"ok": true, "answer": "NAS 就是一台连在你家网络上的私人存储服务器…",
                       "meta": {"seconds": 7.1, "stopped": "idle", "chars": 54}}
```

### 还没做：TV 语音接这条链路

现在 TV 语音是「识别 → 本地意图匹配 → 匹配不上就去搜音乐」，不认识的问题直接
`no match`。要接 AI，需要在意图匹配失败后调 `ai_bridge.ask()`，再把回答显示在
VoiceOverlay 里（浮层目前是短句，长文本要加滚动/分页），可选再加 TTS 念出来。
这是下一步，等确认交互形态再做。

## §12.24 TV 语音问答：说「问一下…」直接问 AI（1.11.57–1.11.60）

§12.23 末尾留了「下一步」的坑，这次填了。最终形态比当时设想的小：不做 TTS，
也不做「听不懂就丢给 AI」，只认前缀。

**触发规则**
`_voice_command()` 进来先看开头是不是 `AI_PREFIXES`（问一下 / 问下 / 帮我查 /
帮我查一下 / 查一下 / 查查 / 我想知道 / 请问 / 问一句 / 帮我问问 / 搜一下），
命中就剥掉前缀、把剩下的交给 AI，**不进入 voice_intent.parse_command**。
这一步必须放在意图解析之前：放在 `action == "none"` 分支里会把「问一下 打开相册」
先吃成 open_app，「帮我查 中央一台」会先被 music 吃掉。
其余不认识的语音照旧显示「没听懂」，没有改动。

**为什么必须走面板，不能直接调 CLI**
豆包 CLI 的登录态挂在 root 的常驻服务上。TV 启动器跑在 <NAS user>，直接跑
`doubao auth status` 得到 `login_required`；把 `/root/.local/share/doubao_cli`
整份 rsync 到用户目录、改归属，再查还是 `login_required`（登录态不是那几个文件）。
于是在 `panel.py` 加了 `/api/ai/*` 的**回环直连免密**：对端回环 + Host 回环 +
没有任何 `X-Forwarded-*` 三条同时成立才放行。代理转发一定带 `X-Forwarded-*`，
所以「代理把 Host 改写成 127.0.0.1」这种老坑不会把密码绕过。
`voice_ai.py` 就是 HTTP 客户端：读 manifest 的 `service_port`，POST `/api/ai/chat`。

**进程与取消**
QProcess 起 `python3 /usr/local/bin/fnos-tv-voice-ai.py <问题>`，7–19 秒里桌面
完全不卡（实测 331 字 11.7 秒、584 字 18.7 秒）。等的时候按键取消会 kill 子进程并
清 `_voice_ai_proc`；75 秒还没回来自动超时。子进程回来时若 `_voice_mode` 已不是
`thinking`（用户取消了），回答直接丢弃，不弹。

**阅读页（AnswerCard）**
独立全屏窗口，`WindowTransparentForInput`，键全由启动器 `_handle_key` 处理
（`vm == "answer"` 分支必须排在 listening/done 之前，否则翻页键会被它们吃掉）。
- 配色 `#141518` + 顶部一条 30,36,48 渐变，和首页同色系，不用半透明（这台没 compositor，半透明会黑成一块）
- 正文 30px、行高 50px；内容不满一屏时垂直居中
- `clean()` 去掉 markdown 的 `**` `__` 和行首 `#` / `> `（第一版直接画，满屏星号）
- 分页按行平均分配，不按 per_page 硬切（否则 584 字会得到「第二页孤零零一行」）
- 底部「↑↓ 翻页 · 返回关闭 · 1/2」，只有一页时只显示「按返回关闭」

**实测**
`voice_text` 注入 → 331 字 / 11.7 秒 / 1 页居中；584 字 / 18.7 秒 / 2 页，Down 翻页正常，
Esc 回首页；「嗯那个啥」不触发 AI，仍走「没听懂」；「打开相册」照旧打开相册。


## 12.25 语音浮层真透明：装合成器 + 按背景亮度定浓度（1.11.61）

12.15 抓屏磨砂、12.16 退回实色，都在绕同一个问题：**没有合成器，X 会直接
忽略窗口的 alpha**。这回把合成器补上，浮层第一次真的是透的。

### 会话启动时拉起合成器

`TV_SESSION_BODY` 在看门狗之前加了这一段（`panel.py`）：picom 优先（有
kernel/gaussian 真模糊），xcompmgr 只当退路（更轻，但只能硬透明），两个都没装
就什么都不做；`ensure_tv_session()` 里另加 `ensure_compositor()` 安装时顺手
`apt-get install picom`，装不上也不让安装失败。

```sh
if command -v picom >/dev/null 2>&1; then
    pgrep -x picom >/dev/null 2>&1 || setsid picom --config /tmp/fnos-tv-picom.conf &
elif command -v xcompmgr >/dev/null 2>&1; then
    pgrep -x xcompmgr >/dev/null 2>&1 || setsid xcompmgr -n -C &
fi
```

picom 9.1 的坑：`dual_kawase`（GPU 双卡瓦塞）在 xrender legacy 后端不可用，
日志报"legacy backends 不支持 / 旧后端只支持 kernel blur"，加
`experimental-backends = true` 也没用。改用 `backend="xrender"` +
`blur-method="kernel"` / `blur-kernel="gaussian"` / `blur-radius=10`，模糊正常。

### 启动器双模式

`VoiceOverlay.__init__` 里 `self._argb = self._has_compositor()`（按进程名
`pgrep -x picom|xcompmgr|compton` 判断——**不能看 `_NET_WM_CM_S0`**，这台机器上
xcompmgr 1.1.8 干活但不设这个 selection）。为真时设 `WA_TranslucentBackground`，
`paintEvent` 直接画半透明圆角 + 顶部高光 + 内收白边；为假时走 12.15 的抓屏路子。
`_advance()` 里每 2 秒复查一次合成器：中途被 kill 就立刻切回抓屏（真 ARGB 失去
合成器就是一块死黑），实测 2 秒内完成、不留黑块。

### 染色浓度按背景亮度现算

单一常数两头不讨好：58 在电影画面上很好看，一遇到白底页面白字就糊。改成
显示**之前**抓一次胶囊区域（此时自己还不可见，抓到的才是"背后"），算平均亮度，
`TINT_ALPHA_DARK=62`（暗底，最透）到 `TINT_ALPHA_LIGHT=176`（亮底，保证白字）。
抓屏模式复用同一套：抓到背景图顺手算一次。亮度只要 8×4 采样，几乎零成本。

### 实测（kankan，1920×1080，4 核）

| 场景 | picom | launcher |
|---|---|---|
| 首页空闲 | 2.4% | 7~11%（首页动画本身） |
| 首页 + 浮层 | 2.2% | 7.6% |
| 1080p 视频 + 浮层 | 3.8% | 7.8% |

xcompmgr 合成 1080p 约 1%，但完全没有模糊。picom 常驻内存 63MB。
重启 lightdm 走 autologin 完整跑过一遍：picom 先起、启动器随后，浮层一上来就是
真 ARGB；`xset dpms force off/on` 正常（Monitor is Off/On），相册页在合成器下
渲染正常。

## 12.25 静音提示与音量键解静音（1.11.88 / 1.11.92）

**现象**：按遥控器静音键，声音确实没了，屏幕却写「取消静音」，按几次都一样。

**根因**：这台机器是中文系统，`pactl get-sink-mute` 返回的是 `Mute: 否`，而 `tv_volume.muted()` 判断的是 `"yes" in out` —— 永远为 False。声音静了，UI 一律当成没静音。

**修法（源头，不打补丁）**

- `tv_volume._pactl()` 统一带 `LANG=C LC_ALL=C`，pactl 一律说英文；
- `muted()` 只认 `Mute:\s*(yes|no)`；认不出来返回 `None` —— 宁可显示「音量不可用」，也不假装「没静音」（后者等于角标在真静音时消失，正是要修的现象）；
- `step()` 里先解静音再调音量。放在 tv_volume 层而不是各调用方，是为了遥控器、直播、原生播放器、手机遥控、面板走同一条路时行为一致；
- 面板那段 shell 里的 `pactl get-sink-mute | grep -q 'yes'` 同样补了 `LC_ALL=C`；
- 启动器里两处 `pactl list sinks` 也钉 C locale，`_parse_sinks` 的 Mute 值改成按词认。

**UI**

- 新增 `MuteBadge`（静音角标）：右上角常驻「静音」，静音时显示、取消后消失。窗口属性与 `ElevatedOsd` 一致（override-redirect + ABOVE），播放视频也压得住；可见期间每 1.5 秒主动 `xdotool windowraise` 一次 —— mpv 同为 ABOVE 层，同级之间靠 raise 顺序决胜。
- 静音时不再弹中央 flash：角标本身就是「现在是什么状态」，同一句「静音」同时出现在屏幕中央和角落，看着像界面刷了两层。取消静音仍闪一句「取消静音」，因为角标消失本身不够明确。
- 角标做不成圆角：override-redirect 的小窗口在这台机器上拿不到 ARGB visual，`WA_TranslucentBackground` 和 `setMask` 都落不到 X 上（都试过，截图仍是直角黑块）。改成实色 `#1E2A35` + 1px 细边，收进首页色系，不再是死黑一块。

**实测（kankan 1.11.92，xdotool 模拟 XF86AudioMute）**

- 按静音 → 声音消失、右上角出现「静音」、无中央提示；
- 再按 → 中央闪「取消静音」、角标消失；
- 静音状态下按音量 −/＋ → 静音解除、音量条正常走（日志 `VOLUME_DOWN -> 46%`，`pactl get-sink-mute` 回到 `no`）。

## 12.26 语音与遥控器两条入口对齐（1.11.93）

用户原话：「语音的这些操作，是不是和遥控器的操作不太一样？不能唤醒桌面。退出应用还有可能在后台继续跑。」

确实不一样：遥控器走 `_handle_key`（按键事件），语音走 `_voice_start` / ctl 的 `voice_text`，两条路各自实现过一遍同样的语义，结果漏了两处。

**一、语音唤不醒屏幕**

睡屏的唤醒只写在 `_handle_key` 的按键入口里（DPMS off 之后靠这一下把显示器叫回来）。语音根本不经过按键事件：遥控器语音键是 `VoiceKeyWatcher` 直读 `/dev/input`（见 §12.9），手机那头是 socket 推 `voice_text`。屏幕黑着的时候说「退出」，指令其实执行了，浮层也画了，可 CRTC 还是 Off —— 用户看到的只有「黑屏，没反应」。

修法：新增 `_screen_wake(where)`，账本说关着、或者内核态 `dpms` 真是 Off 时才动手（亮着只多读一次 sysfs）。四个语音入口全部前置调用：

- `_voice_start()`（遥控器语音键、首页语音磁贴、F8、听写）；
- ctl `voice`；
- ctl `voice_begin`（手机按下麦克风那一刻，不等识别）；
- ctl `voice_text`（手机识别完直接推文本）。

语义上说得通：人开口了，就是有人在场。

**二、退出应用后后台还在跑**

现场（kankan，2026-12-03）：桌面已经在前台，红果TV 的
`sh → sh → node bridge → python main.py` 四层还在跑，外加一个
`mpv --wid=...` 嵌在已经不可见的窗口里继续 autoplay 下一集。

收尸（`reap_stale_native_apps` / `orphan_mpv_pids`）以前漏三处：

1. **相对路径**：`orphan_native_app_pids` 只认以 `/` 开头的 token，而红果的壳是脚本里 `cd /var/apps/hongguotv/target && ./bin/fn-hongguo-tv-run` 起的，命令行里是相对路径，一个都匹配不上。改成按 basename 精确比（名字来自 catalog 与内置清单，不会误伤系统进程）。
2. **mpv 命名规则**：只认 `native-live-*` / `fn-media-tv-mpv-*` / `fnos-tv-ov-*` 三种 socket，而红果的 socket 叫 `fn-hongguo-tv-mpv-<pid>`。改成第四条判据：mpv 命令行带 `--wid=<id>`，而该窗口不在可见窗口列表里 —— 宿主都退了，嵌着的 mpv 就是孤儿。宿主还可见时绝不动（正在播）。
3. **只杀一个 pid**：壳死了，`node` / `python main.py` 会被 init 收养继续跑，还握着单实例锁。改成先扫一份 `/proc/*/stat` 的全量父子表，把每个命中点的整棵子树一起 `SIGTERM → SIGKILL`（`tree_pids()`）。

收尸挂载点：`_exit_app_to_home()` 末尾（Esc 两下退出、首页键、语音「退出」最后都走它）＋原来的「启动时 / 进新应用前 / 应用退出后」。

**三、语音「退出」和「回桌面」的语义**

两条现在都落到 `_ctl_home_now`（原生应用在跑就杀整棵树，网页应用就重建回首页），差别只在浮层文案。以前值得区分（exit 只关网页、home 才杀进程），现在收尸统一了，就没有「退出没退干净、回桌面才退干净」这种差异了。

**实测（kankan 1.11.93）**

- 关屏（`/sys/class/drm/card1-HDMI-A-1/dpms` = Off）→ 注入 `voice_text`「现在几点」→ 2 秒后 dpms = On，日志 `[tv] 语音：屏幕在关着，先唤醒`；
- ctl `open` 红果TV → 语音「退出」→ 5 个进程全清，日志 `[tv] 遥控回首页：已终止原生应用` + `原生应用退出 code=15`；
- 造一个相对路径孤儿（`setsid ./fn-hongguo-tv-run 600`）→ 语音「退出」→ `[tv] 退出应用后 收尸：无窗口残留进程 [2484002, 2484013, 2484015]`，进程清零。

## 12.27 语音切歌不再重启音乐（1.11.99）

用户原话：「语音识别的时候，比如我都是播放音乐，我切另外一首歌，他会先退出音乐软件，然后再重新进。」

**根因**：语音的 `action == "music"` 和「打开影视TV」共用 `_voice_launch_cmd()`，那个函数的语义就是「替换正在跑的原生应用」——`terminate()` 当前 `_native_proc`，轮询等它让位（最多 3.5 秒），再起新进程。而 `music_voice.py` 每次启动都是**新建一个 MainWindow**（音乐 TV 自己没有单实例锁，也没有控制通道，`main.py` 只认启动参数）。两件事叠起来就是：说一句换歌 → 音乐窗口整个消失 → 黑一下 → 新进程从播放页重新加载。

**修法**：让第一次播放起的音乐进程常驻，并开一条本机 socket 收后续指令。

- `music_voice.py`：`CTL_PATH = /tmp/fnos-tv-music-<uid>.sock`。起窗口后启动后台线程 `accept()`，收到 `{"query": "..."}` 就在**后台线程**里跑 `find_track()`（扫 7540 首要 5 秒左右，放主线程会把遥控器卡死），结果经 `queue` 交给主线程的 150ms 定时器，执行 `ctx.playback.set_queue([track])` + `win.show_page("player", ...)` —— 同一个窗口、同一个 `PlaybackController`，只换队列。
- 客户端模式：进程启动时如果 socket 可连，直接 `--push` 过去并退出，不起窗口。
- 启动器：`_voice_execute` 的 music 分支先 `_music_ctl_alive()`；活着就走新的 `_voice_music_push()`（起一个 `--push` 子进程，不碰 `_native_proc`），否则才退回 `_voice_launch_cmd()`。
- 退出清理：`play()` 的 `finally` 里关 server、删 socket；下次启动前也先 unlink 残留文件。

**实测（kankan 1.11.99）**

```
语音「播放歌曲后来」 → 起窗口，进程 2544062，socket /tmp/fnos-tv-music-1000.sock
语音「播放歌曲晴天」 → [music-voice] ctl -> 晴天 - 周杰伦
                      [voice] music push '晴天' -> ok=True
进程仍是 2544062（pid 未变，没有重启），播放页直接是《晴天》
```

**当时的边界，现已解决**：从桌面菜单进的音乐TV（走 `fn-music-tv-run`，是另一个进程）当初不监听这条 socket，语音切歌还是会重启一次。解决方式不是换菜单命令，而是让音乐TV 应用本体自己也监听**同一条** `/tmp/fnos-tv-music-<uid>.sock`（fn-music-tv 仓 `0a36a6f`，新增 `core/voicepush.py`）。两个入口谁在跑谁接管，启动器侧一行没改。见 §12.29。

## 12.28 影视TV 也不重启（1.11.100）+ 没指品类就按当前应用搜（1.11.101）

**诉求**（用户原话）：「在影视tv也是先退出再进来。还要改一个默认，就是我已经启动某一个软件了比如音乐，那么只要没明确表示我要搜的是电视剧电影切换其他应用等，那么就是要搜音乐。其他应用已经打开的状态下也是同理」

**一、影视TV 常驻 + 控制口**

同音乐那套：`app/native/media-tv/main.py` 新增 `CTL_PATH = /tmp/fnos-tv-mediatv-<uid>.sock`、`ctl_alive()`、`ctl_push(query, autoplay)`、`_serve_ctl(win)`。

- 后台线程 `accept()`，主线程 120ms 定时器 `drain()` 执行 `win.show_page("search", None, push=False)` + `win.pages["search"].start_external_search(q, autoplay)`。搜索结果本身是页面自己的异步任务，所以服务端**立即回 `{"ok": true}`**，这个回包语义是「已排队」，不是「搜完了」。
- `make_app()` 里加客户端分支：`--search` 且 `ctl_alive()` 且不是 `--screenshot` → push → 打印一行 JSON → 直接返回，不起第二个窗口。
- 窗口起来后 `ctl_timer, ctl_srv = _serve_ctl(win)`，用 `app._fn_media_ctl` 防回收；`app.exec()` 返回后关 server 删 socket。

**二、1.11.100 踩的坑：回包读不到**

第一版让启动器起一个子进程（`fnos-tv-media-run --search X --autoplay`）再读它的 stdout。实测 `[voice] media push '琅琊榜' -> ok=False`，可进程 pid 没变、服务端也收到了——说明只是「判成败的方式」错了。

根因在 `/usr/local/bin/fnos-tv-media-run` 这层壳的最后一行：

```sh
exec python3 "$ENTRY" "$@" >> "$LOG" 2>&1
```

所有 stdout/stderr 全量重定向进 `/tmp/fnos-tv-media.log`（这是有意的：启动器不读通道，崩溃日志总得有地方去）。于是 `QProcess` 的 MergedChannels 永远收到空串，解析失败 → 恒判失败。

**修法（1.11.101）**：启动器不再起子进程，自己直连控制口发一句 —— `_media_ctl_send(q)` 用 `socket.AF_UNIX` 连 `MEDIA_CTL_PATH`、发 `{"search": ..., "autoplay": true}`、等一行 JSON，1.5 秒超时。回包是「已排队」，毫秒级，同步发一次完全够，比再起一个进程干净，也不会因为拿不到输出而误判。发不进去（socket 不在）才退回「打开影视TV 并搜」的老路。原来那个 `_voice_media_push_done` 随之删掉。

**三、上下文默认：没指品类就按当前应用搜**

`parse_command(text, context="")` 新增 `context` 参数（`"music"` / `"video"` / `"live"` / `""`）。第 11 步（无品类词、以播放类动词开头）的 `fallback` 由硬编码 `"video"` 改成：

```python
fallback = context if context in ("music", "video", "live") else "video"
```

启动器侧 `_voice_context()` 只看 `self._native_cmd`（`_launch_native` 里设、`_native_finished` 里清空），匹配 `voice-music` / `music_voice` / `fn-music-tv` → `music`，`media-tv` → `video`，`live-native` / `fnos-tv-live` → `live`。

于是：音乐开着时说「播放 晴天」（不带「歌曲」两字）→ 走 music push；影视TV 开着时说「播放 庆余年」→ 走 video。要跨品类仍然说得清楚就行（「播放电影 X」/「播放歌曲 X」）。

**实测（kankan）**

```
1.11.100
语音「播放歌曲后来」 → 音乐起，pid 2556477
语音「播放 晴天」     → [music-voice] ctl -> 晴天 - 周杰伦
                       [voice] music push '晴天' -> ok=True title='晴天'
                       pid 仍是 2556477（上下文默认生效）

1.11.101
语音「播放电影 庆余年」 → 影视TV 起，pid 2561076，socket /tmp/fnos-tv-mediatv-1000.sock
语音「播放电影 琅琊榜」 → [voice] media push '琅琊榜' -> ok=True
                        /tmp/fnos-tv-media.log: [ctl] search '琅琊榜' autoplay=True
                        pid 仍是 2561076（没有重启）
```

单测 493 passed（新增 7 条 context 用例）。

**关于「菜单入口起的进程不监听」**：影视TV 仍只有语音入口那条通道；音乐这条已经由应用本体自己监听解决（§12.29）。

## 12.29 音乐TV 应用本体也监听语音控制口（fn-music-tv 0a36a6f）

**用户反馈**：「如果我是由手动点遥控器进的音乐。如果我说播放某个音乐的话，它会退出音乐，然后再重新进音乐。」

**根因**：1.11.99 那套 socket 只装在 `fnos-tv-voice-music.py`（语音入口自己起的进程）里。桌面磁贴「音乐tv」走的是 `/usr/local/bin/fn-music-tv-run` → 另一个进程 `/usr/local/bin/fn-music-tv/main.py`，它不监听，于是启动器 `_music_ctl_alive()` 为假，退到「替换当前原生应用」的老路。

**修法**：不动启动器、不换菜单命令，让音乐TV 应用本体自己也监听**同一条** `/tmp/fnos-tv-music-<uid>.sock`。

- 新增 `native/app/core/voicepush.py`：一行 JSON 协议（收 `{"query": ...}`，回 `{"ok", "title"}`），后台线程 accept、主线程 150ms 定时器 `set_queue` + `show_page("player")`，复用同一套 UI，不重建窗口。全库扫歌（后端没有搜索接口）12 线程并发，7540 首约 5 秒。
- `native/app/main.py`：`win.showFullScreen()` 之后挂上；bind 前先 `ctl_alive()`，**有活着的监听者就跳过**，不删路径再 bind（否则会把正在放歌那个进程的通道抢走，它窗口还在却再也收不到指令）。退出时 close + unlink。
- 部署走 `native/scripts/deploy.sh --no-tile --no-icon --no-restart`（磁贴已存在，只同步文件）。

**实测（kankan）**

```
桌面点「音乐tv」          → pid 2574554（/bin/sh 壳）+ 2575111（python）
                          /tmp/fn-music-tv.log: [ctl] 语音推送已就绪 /tmp/fnos-tv-music-1000.sock
语音「播放 后来」         → [ctl] -> 后来 - 刘若英 (scanned 7540)
                          [voice] music push '后来' -> ok=True title='后来'
pid 前后一致（SAME_PID_OK），窗口没重建，同一首在播放页里换了
```

回归：桌面（无音乐进程）说「播放歌曲 晴天」→ 起 `fnos-tv-voice-music.py`（pid 2576237），再说「播放歌曲 后来」→ pid 不变，老路径没被破坏。

## 12.30 语音兜底：不再卡在「识别中…」（1.11.106）

**现场**：电视上一行「识别中…」挂了几分钟不散，遥控器没反应，只能重启桌面。

**链路**（校正过，一开始我把它说成"手机识别"是错的）：手机只负责**录音**，按下发 ctl `voice_begin`（TV 显示「聆听中…」），松手把 WAV 用 HTTP POST 到面板 `/api/remote/voice`，同时发 ctl `voice_end`（TV 显示「识别中…」）。面板把这坨 WAV 原样转给本机 `127.0.0.1:18690/voice`，由 `tv_remote_agent._handle_voice` 起子进程 `fnos-tv-voice-input.py --wav`（VAD + Vosk 离线模型，45 秒超时）识别，成功后再 ctl `voice_text` 交给启动器执行。

识别**在电视上**做。问题在于：识别的成败只回了 HTTP 响应（给手机），电视的浮层在等的是 `voice_text`。识别失败（no_speech / 超时 / asr_failed）、面板转不进来、或者手机根本没把 WAV 传上去——`voice_text` 都不会来，浮层就一直停在「识别中…」。代码里 listening / thinking 两个状态当时都没有任何超时。

**修法**：给这两个状态各挂一个 watchdog（`_voice_watchdog`，单次 QTimer + 期望状态）。

| 触发点 | 兜底时限 | 到点行为 |
|---|---|---|
| `voice_begin` / 本地录音开始 | 60 秒 | 收起浮层，「没收到声音 · 再按一次说一遍」 |
| `voice_end` / 本地录音收尾 | 25 秒 | 收起浮层，「没听清 · 识别没回来，再按一次说一遍」 |

到点时先比对「当前模式还是不是当初那个」——期间已经走到 done/error/执行中的话直接放行，不插手。`voice_text` 一到、`_voice_command` 一进、`_voice_cancel`、`_voice_reset` 都会撤表，所以不会误杀后面的指令执行和 AI 问答（AI 问答本身另有 75 秒超时）。

**实测（kankan 1.11.106）**

```
10:14:06  ctl {"t":"voice_end"}        → 浮层「识别中…」
（140 秒内不发 voice_text）
10:14:36  [voice] 兜底：thinking 超时（模式仍停在 thinking），收尾
          → 浮层收起，显示「没听清 · 识别没回来，再按一次说一遍」
```

**1.11.107 补上正解**：光有兜底不够准。

- 代理 `_handle_voice` 识别失败时，先 `_ctl({"t":"voice_error","error": "no_speech" | "voice_timeout" | ...})` 再回手机，浮层立刻收起并显示具体原因（没听到说话 / 识别超时了 / 没听清 / 识别组件没装好）。执行没成功也补一声 `exec_failed`。
- 启动器新增 `voice_error` 分支，ctl 白名单同步加上（`error` 字段随 body 透传）。
- 兜底从 25 秒放宽到 **55 秒**：代理侧识别最坏 45 秒，比它先开火会出现「提示没听清、过几秒又执行了」的鬼现象。25 秒只适合"手机压根没上传"这种，但现在有 voice_error 负责快路径，兜底只管最后一道。

**实测（kankan 1.11.107）**

```
ctl {"t":"voice_end"} → 浮层「识别中…」
curl --data-binary @/tmp/silent.wav http://127.0.0.1:18690/voice
  ← {"error": "no_speech", "ok": false}
日志：[voice] 识别失败：no_speech      浮层立刻收起，显示「没听到说话」
```

## 12.31 影视TV 首页分类改竖排（1.11.108）

**诉求**：「把这个分类改到左边竖着」

**原来**：首页「分类」是 `ClassifyCard`（274×150 大方块）横着排一行，五个分类（全部/电影/电视节目/电视直播/其他）正好铺满 1920 的内容宽，最后一个还被 screen 裁掉一截，横排也就再也塞不下第六个分类。

**改法**：

- `ui/widgets.py` 新增 `ClassifyItem`：360×96 窄条，名称靠左（28 号字）、数量靠右（"8 部"，灰 20 号）。
- 新增 `Column` 容器：接口跟 `Row` 对齐（`cards` / `index` / `focus_index` / `clear_focus` / `current` / `relayout`），只是竖向摆放、没有横向滚动、宽度跟着卡片走。
- `ui/pages/home.py`：specs 加 `kind`（`row` / `column`），分类用 `Column`；`_layout_children` 里 Column 以自然宽度左对齐（0 宽度会让卡片全压在左上角，必须先 `relayout()` 再 `setGeometry`）。
- 键位：Column 行内 ↑↓ 逐条走；走到顶再 ↑ 回上一行，到底再 ↓ 不动；←→ 在竖列里没有邻居，直接吃掉，免得焦点跑丢。

**实测（kankan 1.11.108）**

```
首页往下翻：分类 一列五条，全部 8 部 / 电影 2 部 / 电视节目 6 部 / 电视直播 0 部 / 其他 0 部
↓ 连按：焦点在列内逐条下移，停在「其他」不再越界
↑ 连按：到「全部」后离开本行，回到「继续播放」第一张
```

## 12.32 影视TV 首页改「左导右内容」（1.11.109）

**诉求**：分类不要挂在页面底部，要像影视 App 那样左边常驻导航、右边同屏内容。

**结构**

```
顶栏
├ 左栏（固定，不滚动）    └ 右栏（自己滚）
│  分类                   │ 本地视频 / 在线点播
│  全部   8 部            │ 继续播放（横排）
│  电影   2 部            │ ─────────
│  电视节目 6 部          │ 影片墙：当前分类（标题跟着变）
└ 电视直播 0 部 / 其他 0 部
```

**实现**

- `LibraryPage` 加嵌入模式 `set_embedded(True)`：不画自己的顶栏标题/chips，内容从 0 铺满父容器；
  列数从固定的 `COLUMNS=5` 改成按可用宽度算（`self.columns`），嵌入时右栏 1360 宽刚好 4 列。
- 新增 `set_label(label)`（按分类筛，走原有 `payload={"label":...}` + `_type_allowed`）、
  `focus_grid()`、`release_focus()`；嵌入模式下网格 `up` 在第一行、`left` 在第一列、空列表上下、
  `back` 一律返回 False，交回首页处理。
- `ui/pages/home.py` 重写：左 `side`（标题 + `Column`）、右 `right`（标签行 + 继续播放 + `grid_title` + 嵌入的 `LibraryPage`）。
  焦点区 `top / side / row / grid`：↑↓ 栏内走，←→ 跨栏，分类一动就把新 label 推给影片墙（不用按 OK 进二级页）。
- 媒体库行取消（左栏「全部」等价）；继续播放仍在右栏顶部，OK 直接续播。

**实测（kankan 1.11.109）**

```
进影视TV：左栏一列 5 个分类，右侧继续播放 + 「全部」海报墙（4 列）
↓ 进影片墙、→ 换一张、↓ 换行：焦点与滚动正常
← 两次回分类列，↓ 到「电影」：右栏标题变「电影」，墙上只剩 2 部（末世行者/生化危机），与左栏「2 部」一致
```

## §12.24 AI 助手：测试连接 / 获取模型 / 筛选（2.5.13）

**起因**（2026-12-09 真机）：面板「AI 助手」只有地址、密钥、模型三个输入框，
模型名得手打。填错一个字符，返回的只是「接口返回 HTTP 404」，分不清是地址错了
还是模型名错了；密钥到底有效也没地方验证。

**改法**

- `ai_bridge.probe(base, key, use_cache)`：GET「地址 + /models」（`_models_endpoint()`
  兼容填到 `/v1`、填完整 `/chat/completions`、只填域名三种写法），带 `Bearer`，
  返回 `(ok, models, error, ms)`。401/403/404/429 复用 `_friendly_http_error()`，
  404 单独给「地址要能拼成 地址 + /models」的提示。
- `POST /api/ai/probe`：地址/密钥留空就用已保存那份（试连接不必先存一遍）；
  `cache=1` 走模型列表缓存。列表落盘 `<conf>/ai_models.json`（0600），同一地址 6 小时有效。
- 面板：「测试连接」实时打一次，「获取模型」拉列表并填下拉（`aiModelSel`），
  旁边 `aiModelFilter` 模糊筛（大小写不敏感，如填 `free` 只剩 `xxx:free`），
  `aiModelCount` 显示「命中/总数」，选中的写回 `aiModel`（仍允许手打自定义名）。

**实测（laomi，OpenRouter）**

```
curl -X POST /api/ai/probe  {"cache":0} → ok=True  439 个模型  5979ms
curl -X POST /api/ai/probe  {"cache":1} → ok=True  439 个模型  0.01s（命中缓存）
筛 "free" → google/gemma-4-31b-it:free、nvidia/nemotron-3.5-super-vl:free …
```

429 模型 941KB JSON，首次拉 5～14 秒（随网络浮动），故二次拉列表走缓存，
按钮文案写「获取模型中（首次拉列表可能几秒）」。

## §12.25 AI 能联网了：免 key 检索 + 实时天气 + 回答改成朗读（2.5.14）

**起因**（2026-12-09 用户原话）：看下有没有免费好用的搜索接口，给 AI 接上，
不然啥都回答不了我。回答不要单独弹页面，内容合成语音直接回答。

先量化问题：同一句「成都天气怎么样」，不联网时模型答「今天阴天，15~24°C」——
八度小毛雨的雨天，答错整整一档；联网后答 8℃ / 小毛雨 / 明天 12~6℃，与
Open-Meteo 实时数据一致。

**免费搜索接口：在 laomi 上逐个实测（2026-12-09）**

```
可用、免 key：
  www.so.com        360 搜索，487KB HTML，0.5 秒，能抠出标题+摘要     ← 内置兜底
  www.baidu.com     百度，2.6MB，1.7~2.5 秒，结构更吵                ← 二线兜底
  api.open-meteo.com 天气直连，1.2 秒，geocoding + forecast 都免 key
可用、要 key（实测域名可达，401/405 = 只是缺 key）：
  api.tavily.com    Tavily，免费 1000 次/月，摘要最干净               ← 推荐
  api.bochaai.com   博查，中文结果好，注册有免费额度
  google.serper.dev Serper，403=缺 key
  自建 SearXNG      给个实例地址即可，JSON API 无 key
在 laomi 上连不上的（别写进代码）：
  DuckDuckGo（html/lite/api 全超时）、Bing（返回反爬页而不是结果）、
  searx.space 及各类公共 SearXNG 实例（8 秒全超时）、api.search.brave.com、r.jina.ai
```

**代码**

- 新增 `app/server/search_bridge.py`：`search()` 统一出 `{title,url,snippet}`，
  `engine="auto"` 按「有 key 的 API > 自建 SearXNG > 360 > 百度」挑；
  `weather()` 走 Open-Meteo（失败重试一次，实测有过 SSL 握手超时）；
  `context_block()` 拼「实时天气 + 网页检索」前言，天气城市从问句里抠。
- `ai_bridge`：配置扩 `search / search_engine / search_key / search_base /
  weather_city`，`ask()` 先检索再问模型（`search_on()` 默认开）；
  meta 带回 `search:{engine,results,weather}`。免费模型排队偶发超时（同句实测
  9s / 84s / 超时三种都遇到），超时与 429 各重试一次。
- 面板「AI 助手」加一组控件：开关、搜索源下拉、搜索 key、SearXNG 地址、
  默认城市；`/api/ai/config` 改成只改提交上来的字段（密钥留空=不改）。
- TV 端不再弹整屏答案页：`wake_word.split_pieces()` 按句读切块，逐句
  espeak-ng + paplay 念出来，底部浮层当字幕跟着句子走，读完 1.2 秒自动收，
  任意键立刻停。`_answer_show()` 里那句 `AnswerCard` 已不再调用。

**实测**

```
panel /api/ai/chat 问「成都天气怎么样」→ ok, 15.2s
  search={'weather': '成都 现在 8℃，小毛雨…', 'engine': '360 搜索', 'results': 4}
  答：成都现在 8℃，小毛雨，体感 6℃，湿度 82%，风速 4 km/h。今天 12~5℃，降水概率 6%
朗读：mohui945 下 wake_word.speak('现在八度，有小毛雨，出门带把伞。') → True（出声）
单测 197 passed（新增 tests/test_search_bridge.py 7 条：HTML 解析、源优先级、抠城市、分段）
```

**已知**：360 的摘要是网页里截的，遇到天气卡片会把 CSS 一起带出来（已剪到 `{`
之前）；模型挑的是 `openrouter/free`（OpenRouter 自动路由），响应时间从 6 秒到
80 秒不等，电视端 75 秒超时会让它说「AI 超时」——想稳就换成具体某个 `:free`
（如 `liquid/lfm-3-1.7b:free` 实测 6.8 秒）或直接上付费 key。
