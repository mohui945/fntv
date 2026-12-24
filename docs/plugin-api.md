# 电视桌面插件接口（PLUGIN_API = 1）

桌面不认识任何具体插件，只认声明。**一个插件就是一个 `.py` 文件**（2026-12-10
改的，之前是 zip 包）：顶层一个 `PLUGIN = {...}` 说明自己，其余就是代码。
桌面按声明渲染磁贴、转发按键、拉起页面，全程只用 Python 标准库。

## 1. 最小插件：一个文件

```python
PLUGIN = {
    "id": "clock", "name": "时钟", "version": "1.0.0",
    "tile": {"layout": "hero", "size": [1, 1], "canvas": [10, 10]},
}

from fntv_plugin import Plugin

p = Plugin(PLUGIN["id"])

@p.tile
def tile(ctx):
    return {"canvas": [10, 10], "blocks": [
        {"type": "value", "value": "20:31", "pos": [0, 2, 10, 5]},
    ]}

p.run()
```

面板 →「桌面插件」→ 上传这个 `.py` 就装好了，3 秒内出现在首页空格里。

内置插件（天气、仪表盘、桌面豆芽）随包部署在 `app/server/builtin-plugins/`，安装时写进注册表但
默认 `enabled=false`，面板里点「启用」才上桌面；内置插件只能停用，不能卸载。升级时会用包内
新版源码刷新已登记的内置插件，但保留用户的启用状态和首页位置。用户上传的 `.py` 安装到运行时
命名空间里的 `/var/lib/fnos-tv/plugins/<id>/<version>/main.py`；2.7.144 起的包用户模式下，对应
宿主机路径是 `/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv/plugins/<id>/<version>/main.py`。

三条规矩：

1. `PLUGIN` 必须是**字面量**（字符串/数字/列表/字典）。面板以 `fnos-desktop` 用户运行，
   仍只用 `ast` 静态读它，**不执行**上传的代码（上传文件来自不可信来源，面板不可顺手 import）。
2. `id` 决定目录：装成 `/var/lib/fnos-tv/plugins/<id>/<version>/main.py`。
   升级只改 `version`，别改 `id`（改了就是另一个插件，位置和数据都重来）。
3. `api` 可以省略，默认就是当前契约版本 1。

升级：面板里再传一次同名新版本即可，注册表里的位置（首页格子）会保留。

老的 zip 包（`plugin.json` + `main.py`）仍然能装，面板上传入口识别 zip 后会交给运行时
`fnos-tv-plugin install x.fntvp`，已经发出去的包不作废。

## 1.1 首页怎么摆（面板里拖）

首页 = 屏幕等分成 20 格，横 4 排、竖 5 列。普通应用 1×1，插件按自己
`tile.size` 占几格。面板「桌面插件」页有一块同比例的格子，按住卡片拖到想放的
位置，松手就存，**不能重叠、不能越界**；电视端 3 秒内跟随。

没拖过的条目按顺序自动排：先找第一块完整空矩形，放不下就先减行再减列，
1×1 都放不下就这轮不上首页（面板里仍显示已装）。

## 1.2 文件里的清单字段

跟以前 `plugin.json` 里的完全一样，只是搬进了 `PLUGIN` 字典：

```python
PLUGIN = {
    "id": "weather", "name": "天气", "version": "1.2.0", "author": "老米",
    "desc": "按城市显示实时天气，OK 键刷新",
    "tile": {"layout": "custom", "size": [2, 2], "refresh": 600, "canvas": [10, 10]},
    "permissions": ["net.internet"],
    "on_ok": {"type": "event", "name": "ok"},
    "config": [{"key": "city", "label": "城市", "type": "text", "default": "成都"}],
}
```

## 2. 硬约束

| 项 | 规则 | 原因 |
|---|---|---|
| 依赖 | 只用 Python 3 标准库 | 电视盒子没有 pip，装依赖等于装不上 |
| 尺寸 | 一律写「格子」，不写像素 | 4K 与 1080 同一份版面等比放大 |
| 来源 | 用户插件只接受面板上传；内置插件随包且默认关闭、不可卸载 | 避免任意来源代码进桌面 |
| 位置 | 只在首页，不进「全部应用」 | 首页是 20 格版面，全部应用只放应用入口 |
| 单文件 | 一个 `.py`，≤ 512KB；老 zip 包 ≤ 20MB 仍兼容 | 一个插件就是一个文件，好传好读 |
| 契约 | `api` 为 1（可省略，默认就是 1） | 桌面拒绝比自己新的契约 |

## 3. PLUGIN 字典字段

- `id`：2–32 位小写字母/数字/`_`/`-`，装上后不可改（改了就是另一个插件）。
- `name` ≤16 字；`version` 必须 `x.y.z`；`author` ≤32；`desc` ≤120。
- `tile`：
  - `layout`：`custom`（自己排版）/ `hero`（大数字）/ `gauge`（圆环）/ `list`（列表）/ `media`（封面+信息）/ `spark`（折线）。
    非 `custom` 时可以用 `preset` 字段给值，宿主套内置模板，省得自己算坐标。
  - `size`：占几格，`[列, 行]`，1–5 列 × 1–4 行。首页是 4 排 × 5 列 = 20 格；
    普通应用固定 1×1，插件由自己声明。装不下的格子不硬塞：宿主会先减行、
    再减列，退到能放下的最大矩形；连 1×1 都没空位，这轮就不上首页
    （面板里仍显示已装）。
  - `span`：旧字段，`span: 2` 等价于 `size: [2, 1]`，新插件别再用。
  - `refresh`：30–3600 秒，宿主按这个间隔请求一次渲染。
  - `canvas`：`[宽, 高]`，单位是格子，2–24。
  - `fallback_text`：拿不到数据时显示的一行字。
- `pages`：最多 4 个页面。`kind=web` 给 `port`（1024–65535，只允许回环）+
  `path`；`kind=native` 给包内相对 `cmd` + `args`。
- `on_ok`：按 OK 干什么。`page`（打开页面）/ `cmd`（跑包内程序）/
  `event`（转给插件的 `@p.on("ok")`）。不写就是「没有页面」的提示。
- `config`：面板里可改的配置项，键值对存进 `ctx.config`。
- `permissions`：逐条声明，缺省为空。目前认 `net.internet`、`exec:`、
  `read:`、`notify.`。没声明的能力不该用。

## 3.1 升级与热更新

面板里上传新版本（`version` 变了、`id` 没变）后，桌面 3 秒内会发现运行时注册表
`/var/lib/fnos-tv/plugins.json` 变了（包用户下宿主机路径
`/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv/plugins.json`），按新版本目录重起插件进程，
磁贴跟着重画，不用重启桌面、不用重装 FPK。所以升级时**只改 `version`**，别顺手改 `id`。

同理，`@p.every(秒, 函数)` 是普通调用、不是装饰器——写成 `@p.every(30)` 会让插件
在 import 阶段就 `TypeError`，磁贴右上角直接变黄点。真机踩过一次。

## 4. payload（磁贴长什么样）

```json
{"canvas": [10, 10], "blocks": [ ...最多 16 块... ]}
```

每块都有 `pos: [x, y, w, h]`（格子坐标，超出画布会被裁掉），可选
`style`（`title/hero/body/caption/dim/accent/warn`）和 `align`
（`left/center/right`）。

| type | 字段 | 说明 |
|---|---|---|
| `text` | `text`（字符串或数组，数组按行） | 一行或多行文字 |
| `value` | `value` `unit` `prefix` | 大数字，自动放大 |
| `image` | `src`（包内相对路径，`img/…`）`fit` | 封面/图标 |
| `bar` | `value`(0–1) `label` `text` | 进度条 |
| `ring` | `value`(0–1) `value_text` | 圆环 |
| `spark` | `points`（≥2 个数值） | 折线 |
| `list` | `items`（≤4 行，`{label,value}` 或 `[label,value]`） | 列表 |
| `panel` | `alpha`(0–1) | 半透明底板，用来分组 |
| `icon` | `name`（见下表） | 内置矢量图标，等比居中 |

坏块会被单独丢掉，不会让整张卡变空。

### 4.1 内置图标（`icon` 块）

图标是宿主自己画的矢量图形，插件只说名字。为什么不给 emoji：磁贴由 Qt 绘制，
emoji 要系统装彩色字体；为什么不收 SVG：一个插件只有一个 `.py`，没法带素材。

| `name` | 长什么样 | 常见对应 |
|---|---|---|
| `sun` | 黄色太阳 + 八道光芒 | 晴 |
| `moon` | 月牙 | 晴（夜里） |
| `partly` | 太阳 + 云 | 晴间多云 |
| `cloudy` | 一朵白云 | 多云 |
| `overcast` | 两层云（后层偏灰） | 阴 |
| `fog` | 云 + 两道横线 | 雾 |
| `drizzle` | 云 + 两道短雨线 | 毛毛雨 |
| `rain` | 云 + 三道雨线 | 小雨 / 中雨 / 阵雨 |
| `heavy-rain` | 云 + 四道长雨线 | 大雨 / 强阵雨 |
| `snow` | 云 + 三片雪花 | 小雪 / 中雪 / 大雪 |
| `thunder` | 云 + 黄色闪电 | 雷阵雨 |
| `wind` | 三道风线 | 大风 |

```python
{"type": "icon", "name": "partly", "pos": [7, 0, 3, 3]}
```

名字不在表里这块会被丢掉（不会画成空白）；尺寸只吃 `pos` 给的那块矩形，
按短边等比居中，2×2 的磁贴上一样清楚。

## 5. 运行时约定

- 桌面每个插件开一个子进程，一行一条 JSON：桌面发 `hello` / `tile.render` /
  `tile.action` / `config.set` / `suspend` / `resume` / `shutdown`，插件回同 `id`
  的结果；插件可随时发不带 `id` 的通知：`tile.update` / `toast` / `speak` /
  `open` / `log`。
- 超时：`hello` 2 秒、`tile.render` 0.8 秒、`tile.action` 0.4 秒。超时不算崩，
  连续 3 次失败才摘掉（磁贴右上角黄点表示「未响应」）。
- 桌面不在前台时，可挂起插件（60 秒无交互）省 CPU；回来会 `resume`。
- 插件私有可写目录通过 `ctx.data_dir` / `ctx.path()` 拿，HOME 也指在那儿。
- 插件进程必须套进 `bwrap` 沙箱，拿不到 bwrap 时**拒绝运行**（fail-closed，面板也会拒绝
  安装/启用，不再退回直跑）：家目录、`/root`、`/tmp`、`/var`、`/run` 与 `/vol1`、`/vol2`
  等数据卷换成空 tmpfs，`/proc` 单独挂载，只留系统目录/插件代码（只读）与数据目录（可写），
  DNS 单独挂回。包用户模式下优先使用随包的 `$FNOS_TV_VENDOR/bin/bwrap`，没有才退回
  `/usr/bin/bwrap`。沙箱不换 uid，边界是“挡文件与内网口子”，只装可信来源。
- 不要在主线程里做网络请求：用 `threading.Thread` 或 `@p.every(秒, fn)`，
  拿到数据后 `p.push(payload)`。

## 6. 读本机数据的例子：仪表盘（`plugins/examples/sysmon.py`）

1×2 的竖卡，三行 CPU / GPU / 内存，数据全从本机读，不联网：

| 指标 | 来源 | 说明 |
|---|---|---|
| CPU | `/proc/stat` 两次采样求差 | 单看一次只能得开机以来的平均值，永远是平线；两拍之间比出来的才是「这两秒忙了多少」 |
| GPU | `/sys/class/drm/card*/device/gpu_busy_percent` | amdgpu 提供；没有这块卡就读不到，磁贴显示 `—`，不写 0 |
| 内存 | `/proc/meminfo` 的 `MemTotal` / `MemAvailable` | 顺手把「已用/总」写进标签（`内存 7.3/21G`） |

```python
PLUGIN = {"id": "sysmon", "name": "仪表盘", "version": "1.0.0",
          "tile": {"layout": "custom", "size": [1, 2], "refresh": 30,
                   "canvas": [5, 15]},
          "permissions": ["read:/proc", "read:/sys"], ...}

p.every(2, _sample)      # 每 2 秒采一次，p.push 给桌面；refresh 管的是「桌面定时重画」，不是刷新率
```

两点值得抄走：

- **实时数靠 `p.push`，不靠 `refresh`。** `refresh` 最小 30 秒（防止插件把桌面画到卡），
  但 `p.push` 每推一次磁贴就重画一次，想 2 秒一变更新的就自己推。
- **画布比例要贴合卡片。** 1×2 的卡片在 4K 屏逻辑尺寸（2560×1440）下约 458×655，画布 5×15：横向 5 格＝一行，纵向 15 行正好把三行指标摆匀；
  画布写成 10×10 的话内容会被横向拉扁。

拿不到数据就写 `—`：把「读失败」画成「占用 0%」比不画更糟——用户会以为机器真空着。

## 7. 调试

**安装/升级/启停/卸载只走面板「桌面插件」页**（`POST /api/tv-plugins/upload` /
`POST /api/tv-plugins`）。包用户模式下桌面和面板跑在 bwrap 运行时命名空间里，`/var/lib/fnos-tv`
只在该命名空间内存在；**不要在宿主机直接执行 `sudo fnos-tv-plugin install`**，否则会写到宿主机
根文件系统而不是运行时目录。只读校验源码可以在仓库里跑：

```bash
cd /vol2/1000/fnos-tv-desktop
python3 app/server/tv_plugin_register.py validate /tmp/weather.py
```

宿主机只读查看运行时数据：

```bash
R=/vol1/@appdata/fnos-desktop/runtime
python3 -m json.tool "$R/var/lib/fnos-tv/plugins.json" | head -80
tail -n 60 /vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins/logs/weather.log
```

桌面侧的旁路自检（本机控制口，不接受远程；包用户默认 uid=999）：

```bash
python3 - <<'PY'
import socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(4)
s.connect("/vol1/@appdata/fnos-desktop/runtime/tmp/fnos-tv-ctl-999")
s.sendall(b'{"t":"plugin_state"}\n')
print(s.recv(65536).decode())
PY
# {"ok": true, "t": "plugin_state", "workers": ["weather"],
#  "tiles": [{"pid": "weather", "version": 3, "status": "ready", "blocks": 4}]}
```

`status` 是 `ready/starting/error/idle`，`blocks` 是这块磁贴当前拿到的块数——
磁贴停在「加载中…」时先看这一行。

## 8. 宠物：不占格子的插件（`kind="pet"`）

磁贴插件画在自己那一格里，宠物不是：它要满屏溜达，所以做成**首页上的一层**。
同一份清单，只是 `kind` 换成 `pet`、不写 `tile`、写 `pet` 段：

```python
PLUGIN = {
    "id": "pet_cat", "name": "桌面猫", "version": "1.0.0",
    "kind": "pet",
    "pet": {"size": 200, "fps": 8, "speed": 210},   # 2160p 基准，换分辨率等比缩放
    "permissions": [],
}
FRAMES = {"idle": ["<base64 png>", ...], "walk": [...], "sleep": [...]}

from fntv_plugin import Plugin
p = Plugin("pet_cat")
p.pet_def(FRAMES)                      # 只发一次：桌面缓存在内存，不落盘
p.pet_state("walk", to=[0.7, 0.8])     # 首页内的 0..1 比例（宠物中心点）
p.run()
```

**谁动谁**：插件只决定「去哪、什么心情」，一秒说一句就够；位置插值、翻面、播帧、
到了自动切回 `idle` 都是桌面干的（走动 15fps、静止最多 8fps）。别每帧推坐标——那是每帧走一次 socket
加全量重绘，J4 这种机器上必掉帧。

**帧怎么带**：宠物插件必须单文件（只能从面板上传），所以帧版宠物把帧 base64 内联进 `.py`。
用 PNG（Qt 原生支持；这台机器上 `PyQt6.QtSvg` 是没装的，SVG 直接用不了）。
尺寸建议 256px 见方、每帧几 KB：`plugins/examples/pet_cat.py` 全部 10 帧才 60KB，
离 512KB 源码上限很远。参考 `tools/make_pet_cat.py` —— 用它那套「同一副骨架换姿态」
的画法，帧间不会漂。

**骨骼版宠物（`pet.engine = "rig"`）**：不内联帧，`pet.assets` 指向随包部署的贴图目录
（如 `pet_douya` → 运行时命名空间内 `/usr/local/share/fnos-tv/pet/pet_douya/`，包用户宿主机路径
`/vol1/@appdata/fnos-desktop/runtime/share/fnos-tv/pet/pet_douya/`），由 `pet_rig.py` 按 60fps 实时绘制。
示例见 `plugins/examples/pet_douya.py`；`pet.size` 可到 720。

**限制**（都是硬性的，越界只丢那一帧/那一条，不会带崩桌面）：

| 项 | 上限 |
|---|---|
| 状态数 | 8 个 |
| 每状态帧数 | 16 |
| 单帧 | 160KB（解码后），单边 512px |
| 全部帧 | 2MB |
| `pet.size` | 48–720（2160p 基准像素） |
| `pet.fps` | 帧版 2–24；骨骼版（`engine=rig`）最高 60 |
| `pet.speed` | 40–900（2160p 基准 px/s） |

**同时只能放一只**：注册表里第一只启用的宠物插件。它不占首页格子、不进「全部应用」
（那里是应用入口清单），也不会盖在影视/直播上面——它是首页的子控件，翻页就跟着消失。
