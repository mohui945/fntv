---
name: 飞牛TV桌面插件
description: 给飞牛TV桌面（fnos-desktop / fnos-tv-desktop）写、改、调试首页插件磁贴时使用。一个插件就是一个 .py 文件，靠顶层 PLUGIN 字典声明自己、靠 payload blocks 描述磁贴长什么样。触发场景：用户要做一个首页磁贴或插件（天气、仪表盘、时钟、倒计时、股票、快递、桌面宠物、相册轮播等）、要求改现有插件的排版或取数、插件装上不显示或停在「加载中…」、要给磁贴加新块类型或新图标、要装到真机上看效果。
---
# 飞牛TV桌面插件开发

桌面不认识任何具体插件，只认声明：**一个 `.py` 文件 = 一个插件**，顶层一个
`PLUGIN = {...}`（字面量），其余是代码，只用 Python 3 标准库。桌面按声明渲染磁贴、
转发按键；磁贴长什么样由插件返回的 `payload`（一串 block）描述。

源码仓库在 laomi 的 `/vol2/1000/fnos-tv-desktop`。可靠性最高的三份参考：
`plugins/examples/sysmon.py`（读本机 `/proc`，2 秒 `p.push` 实时刷新）、
`plugins/examples/weather.py`（联网取数 + 内置图标）、`docs/plugin-api.md`（接口全文）。

内置插件（天气 `weather`、仪表盘 `sysmon`、桌面豆芽 `pet_douya`）源码在
`plugins/examples/`，打包时拷进 `app/server/builtin-plugins/`；安装后写进注册表但
默认 `enabled=false`，面板里点「启用」才上桌面；内置插件只能停用、不能卸载。
升级时包里的内置插件源码会刷新，但用户选择的启用状态和首页位置保持不变。

**当前是包用户运行模式（2.7.144 起 `run-as=package`，用户 `fnos-desktop`，uid 999）**：
应用装在 `/vol1/@appcenter/fnos-desktop`，应用数据在
`/vol1/@appdata/fnos-desktop/runtime`。面板和桌面都跑在一个 bwrap 运行时命名空间里：
命名空间内 `/var/lib/fnos-tv` 对应宿主机
`/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv`；命名空间内 `/usr/local/bin`
对应宿主机 `/vol1/@appdata/fnos-desktop/runtime/bin`。用户上传的插件最终落在
运行时数据目录的 `plugins/<id>/<version>/main.py`。旧文档里的 root、`/usr/local/apps`、
lightdm / Xorg 流程已经不再适用。

## 流程

1. **先读例子，别凭记忆写 SDK**：`Read plugins/examples/sysmon.py`。
   `p.every(秒, fn)` 是普通调用，不是装饰器工厂；写成 `@p.every(30)` 会在 import 阶段
   `TypeError`，磁贴直接变黄点（真机踩过）。`fn(ctx)` 的返回值是 dict 时 SDK 会自动 `push`。
2. **定尺寸和画布**：首页 = 5 列 × 4 排共 20 格，普通应用 1×1，插件用
   `tile.size = [列, 行]` 自己声明（1–5 × 1–4）；`tile.canvas` 的格子数决定这块怎么切。
   规则见 `references/blocks.md` 的「画布怎么定」，别用一个 10×10 套所有尺寸。
3. **写插件文件**：放 `plugins/examples/<id>.py`。
   - `PLUGIN` 只能是字面量（面板用 `ast` 静态读它，绝不执行代码）；
   - 网络/磁盘取数放后台线程或 `p.every`，**`tile.render` 只有 0.8 秒**；
   - 拿不到数据就写 `—`（或 `fallback_text`），别把读失败画成 0——用户会以为机器真空着。
4. **离屏预览，再装**：
   ```bash
   cd /vol2/1000/fnos-tv-desktop
   QT_QPA_PLATFORM=offscreen /usr/bin/python3 \
       skills/飞牛tv桌面插件/scripts/preview_tile.py \
       plugins/examples/sysmon.py --size 1x2 --out /tmp/tile.png
   ```
   脚本按真机几何算单元格与圆角（和启动器 `home_metrics` 同一套比例；默认按 4K 屏逻辑尺寸
   2560×1440 算，1080 屏加 `--screen 1280x720`），调宿主同一个渲染器
   `fnos_tv_tile.paint_blocks`，出的图和真机一致，靠它调排版不用反复重启桌面。
   联网插件在预览里通常是「正在获取…」那一帧，正常。
   脚本要 PyQt6 + 仓库本体，只在 laomi 上跑得起来；云主机 / Windows 上只读文档，写代码、
   预览、装插件、打包装机都回 laomi 做。
5. **装到真机（只走面板上传，不用 root）**：
   打开 `http://<TV>:5666/` 的「桌面插件」页，上传单个 `.py`（接口是
   `POST /api/tv-plugins/upload`）。**不要**在宿主机执行旧文档里的
   `sudo fnos-tv-plugin install`：包用户模式下 `/var/lib/fnos-tv` 只存在于桌面/面板的
   bwrap 运行时命名空间里，宿主机直接跑 CLI 会写到宿主机根文件系统的 `/var/lib/fnos-tv`，
   桌面根本看不到。单文件先校验可以用仓库里的只读命令：
   ```bash
   python3 app/server/tv_plugin_register.py validate plugins/examples/<id>.py
   ```
   面板上传成功后，桌面约 3 秒内发现注册表变化并重载：已启用插件自动进首页空格；放不下
   就不上首页（面板里仍显示已装）。也可以只读查看宿主机上的运行时注册表：
   `/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv/plugins.json`。
   日志优先在 `.../runtime/var/lib/fnos-tv/plugin-logs/<id>.log`，目录不存在时 launcher
   会回退到 `/vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins/logs/<id>.log`
   （momo 当前就是后一个路径）。
6. **截图验证**：
   当前包用户模式是 cage + Xwayland，没有 lightdm，也没有
   `/var/run/lightdm/root/:0`。Wayland socket 在宿主机
   `/vol1/@appdata/fnos-desktop/runtime/run/user/999/wayland-0`（命名空间内
   `/run/user/999/wayland-0`）；Xwayland 的 `DISPLAY=:0`，X11 socket 经
   `/vol1/@appdata/fnos-desktop/runtime/tmp/.X11-unix/X0` 中继。用这台机器已有的
   Wayland screencopy 或 X11 抓屏工具截图，不要再 `export XAUTHORITY=/var/run/lightdm/root/:0`，
   电视上也不一定有 ImageMagick。
   交付给用户前必须 `FileBatchUpload` 换成 `https://aka.doubaocdn.com/...`——
   本地路径放到 `<RichMediaCard>` 里用户看到的只是「暂不支持查看」。
7. **补测试 + 记一笔**：插件行为用 `tests/test_plugin_sysmon.py` 那套写法（stub 掉
   `fntv_plugin` 再 exec，否则 import 期 `p.run()` 会卡住）。全量跑：
   `PATH=/usr/bin:$PATH /usr/bin/python3 -m pytest -q tests`（仓库目录只读时，临时文件
   相关的用例可能假失败，换可写的临时目录/工作副本重跑）。动了示例插件就升清单里的
   `version` 并在项目维护日志记一条。

## 硬约束

插件跑在**独立子进程**里（每个插件一条 stdio 一行 JSON，互不拖死）；2.7.35 起套进 `bwrap`
沙箱，2.7.83 起拿不到 bwrap 就**拒绝运行**插件（fail-closed，面板也会拒绝启用，不再退回直跑）。
包用户模式下 `_sandbox_bin()` 优先用 `$FNOS_TV_VENDOR/bin/bwrap`（实机即
`/vol1/@appcenter/fnos-desktop/vendor/bin/bwrap`），没有才退回 `/usr/bin/bwrap`。
沙箱把 `/home`、`/root`、`/tmp`、`/var`、`/run` 与 `/vol1`–`/vol4`、`/media`、`/mnt`、`/opt`、
`/srv`、`/boot` 换成空 tmpfs，`/proc` 单独挂载，只留系统目录（只读）、插件代码（只读）和
`ctx.data_dir`（可写）。所以插件读不到桌面用户的家目录、WebEngine profile 和桌面进程的 environ。

| 项 | 规则 |
|---|---|
| 依赖 | 只用标准库；电视上没有 pip，也不要在单文件里自带依赖 |
| 安装 | 只支持面板「桌面插件」上传 `.py`；不要用宿主机 `sudo fnos-tv-plugin install` |
| 单文件 | ≤ 512KB，`PLUGIN` 必须字面量 |
| 尺寸 | 写格子不写像素；4K/1080 共用一份版面等比放大 |
| `id` | 2–32 位小写字母数字 `_` `-`；装上后不能改，改了就是另一个插件，位置和数据都丢 |
| 升级 | 只改 `version`（`x.y.z`），注册表里的首页位置会保留 |
| `refresh` | 30–3600 秒，管「桌面按点重画」，**不是**你要的刷新率 |
| `p.push` | 桌面侧有 1 秒合并窗口（窗口内多次 push 只留最新一份，落盘同样 1 秒合并）；单条 payload 上限 256KB（超限整条丢，日志有记录）。数据没变就别推 |
| 消息/回包 | 单行 ≤ 1MB；宿主 `_inbox` 上限 256、超时会清掉对应 id。别自己拼 id，别发没人等的请求 |
| 块数 | payload 最多 16 块，坏块单独丢弃，不会整卡空白 |
| 权限 | `permissions`（`net.internet` / `read:` / `exec:` / `notify.`）只是声明，只声明、不越权 |
| 位置 | 插件只在首页，不进「全部应用」；宠物（`kind="pet"`）不占格，同一时刻只放一只 |

## 排版要点（真机调出来的）

- 几何尺度 `unit = min(卡片宽, 卡片高) × 0.78`，字号 = 样式系数 × unit：
  `hero 0.30`、`title 0.13`、`body 0.108`、`caption 0.092`。屏幕的逻辑尺寸决定卡片大小
  （4K 屏在 `Xft.dpi=144` 下是 2560×1440 逻辑）：逻辑 2560×1440 下 1×1 卡约 458×305、
  unit≈238；1×2 ≈458×654、unit≈357；2×2 ≈960×654、unit≈510——同一份 block 在 2×2 上字大一倍多，
  别拿 1×1 的观感套 2×2。
- 行高要够：`hero` 数字给 3 行（至少 2.5 行），`caption` 1 行，`bar`/`ring` 1 行。
  行高小于字号时字会顶出块外。
- `bar` 不带 `label`/`text` 时进度条在块内垂直居中；带标签时标签占上 45%、条在下 55%。
- 1×2 竖卡别横排三列（每列太窄），三行竖着摞更清楚，见 sysmon。

字段全表、每种 block 的字段、内置图标清单、字号系数见 `references/blocks.md`。

## 桌面宠物（`kind="pet"`）

磁贴之外只有这一种形态：`PLUGIN` 里写 `kind = "pet"`（不能带 `tile`），桌面把它挂成首页的
一层子控件，不占格、不进「全部应用」、不参与遥控器焦点，进影视/直播跟着首页一起消失。
同一时刻只放一只（注册表里第一只启用的那只）。

分工一句话：**动画在桌面，判断在插件。**

- 插件只答两件事：`p.pet_def()` 交帧和规格（帧表、帧率、朝向），`p.pet_state()` 说去哪、
  什么心情（走/坐/睡）。1~2 秒答一句就够。`pet.say` 选 `bubble`（头顶气泡）或 `subtitle`（底部字幕）。
- 位置插值、翻面、按帧播放在桌面做。插件每帧推坐标 = 每帧一次 socket 通信 + 整卡重绘，别这么写。
- 两种引擎：帧版（`engine` 缺省，base64 内联 PNG，单文件 ≤512KB，`pet.fps` 2–24，
  出图用 `ARGB32_Premultiplied`，合成要预乘 alpha，直给 ARGB32 边缘会有黑边）；
  骨骼版（`pet.engine = "rig"`，`pet.assets` 指贴图目录名，如 `pet_douya`，贴图由桌面部署在
  `/usr/local/share/fnos-tv/pet/<id>/`，`pet_rig.py` 按 60fps 实时绘制，`pet.fps` 最高 60，
  `pet.size` 可到 720）。示例见 `plugins/examples/pet_douya.py`。

节拍就是代价：`pet.fps` 由插件给（帧版 2–24，骨骼版 2–60）；静止帧率给走动的一半，
且不快于 8。真机 4K 实测（帧版）：

| 走动帧率 | GPU | 单核 CPU |
|---|---|---|
| 12fps | 0.4% | 0.4% |
| 20fps | 5.6~7.2% | 8.5% |

12fps 是甜点，20fps 代价翻倍、看起来也不更顺。

别做独立窗口或置顶浮层：多一个窗口，合成器 `unredir-if-possible` 就不成立，每帧整屏
4K 重新合成，同样 20fps 走动 GPU 均值 24%，比子控件贵五倍；Qt 的 `WA_NativeWindow`
子窗口被重定向后是黑的，还拖影。

该停就停：DPMS Off 时停定时器；`pet_state` 报「坐着/睡觉」桌面会立刻停步——一直报
「走」就是让桌面一直重绘。

回调里不许直接碰 UI：`toast` / `speak` / `open` 都走宿主的跨线程队列回主线程。2.7.9
修过 `QTimer.singleShot(0, …)` 在插件线程永不派发的问题，别退回去。

## 运行时与调试

宿主消息协议、超时阈值、权限串（`net.internet` / `read:` / `exec:` / `notify.`）、
注册表与数据目录、控制口自检、`status` 各状态含义见 `references/host-runtime.md`。
磁贴停在「加载中…」：先看控制口那一行，再看插件日志，最后才怀疑渲染。

包用户模式下优先在宿主机只读查这些运行时文件：
```text
/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv/plugins.json
/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv/plugins/<id>/<ver>/main.py
/vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins/logs/<id>.log
/vol1/@appdata/fnos-desktop/runtime/logs/desktop.log   # 启动器 stderr/stdout
/vol1/@appdata/fnos-desktop/panel.log                  # 面板日志
/vol1/@appdata/fnos-desktop/runtime/tmp/fnos-tv-ctl-999 # 控制口（uid 动态）
```

## 常见坑

- 只给 `refresh` 不给 `p.push`，以为「实时」，实际 30 秒才动一次。
- 在 `p.every(1, ...)` 里无条件 `p.push`：虽然桌面侧有 1 秒合并窗口，但每次仍会
  version++ 触发整卡重绘。先和上一次的 payload 比一遍，变了才推。
- 超长回包：单行 1MB、payload/回包 256KB 上限，超了整条丢（SDK 会在 stderr 记一行），
  磁贴就停在旧数据上。
- 在主线程 `urllib` 取数 → `tile.render` 0.8 秒超时，磁贴停在旧数据或空白。
- 画布比例和卡片不搭（1×2 的卡用 10×10）→ 内容被横向拉扁。
- 想给磁贴带图片素材：单文件插件没有素材目录，图片只能走内置 `icon` 块（老 zip 包插件
  才从插件目录读 `image`）。
- 改了宿主（`fnos_tv_plugin.py` / `fnos_tv_tile.py` / launcher）却只上传插件文件
  → 不生效。改插件文件走面板上传；改宿主必须改源码、重新打包 fpk、走应用中心装机。
- **宿主模块漏部署一个，整组插件磁贴一起消失，而面板照旧是满的**：启动器里
  `fnos_tv_plugin` / `fnos_tv_plugin_host` / `fnos_tv_tile` / `fnos_tv_pet`（以及
  `fnos_tv_pet_rig`）是**同一条 try 里连导**的，少一个，整组全置 `None`，天气、仪表盘、
  宠物一起不渲染；而运行时注册表里的 `pos` / `size` 一个没动——面板直接读注册表，
  画得出来，电视上却是空首页，看着像「升级把布局打乱了」。
  2.7.20 就栽在这：`fnos_tv_pet.py` 没进部署表。改宿主模块必须同步三处：
  `app/server/panel_display.py` 的 `voice_files` 部署表（部署到运行时命名空间
  `/usr/local/bin`，宿主机路径 `/vol1/@appdata/fnos-desktop/runtime/bin`）、
  `panel.py` 的 `SHIP_PATHS`（卸载照单删，不然留残骸）、`tools/build_fpk.sh` 的
  py_compile 列表；`tests/test_plugin_modules_deployed.py` 拿「启动器 import 了什么」跟
  「部署表发了什么」逐个对，缺一个就红。
- 排障顺序别搞反：插件磁贴不显示，先看包用户模式启动器日志
  `/vol1/@appdata/fnos-desktop/runtime/logs/desktop.log` 里有没有
  `插件模块未加载：ModuleNotFoundError(...)`（旧文档里的
  `/home/mohui945/.xsession-errors` 已不存在）。有就是模块没部署全，跟插件代码、
  注册表、焦点逻辑都无关——别去重启桌面、重装插件、拖布局，那些都不解决。
  日志里出现 `refuse: sandbox unavailable` / 面板报「这台机器不支持插件隔离」＝ 缺 bwrap，
  插件被 fail-closed 拒跑，不是插件本身坏了。