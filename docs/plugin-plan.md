# 飞牛 TV 桌面 · 插件模块（Plugin）接口契约与实现方案

> **历史设计稿（已过时）**：本文是 2026-12-10 的 v0.3 方案，仅保留设计推演与决策记录。
> 现行插件契约请看 `docs/plugin-api.md`。文中的 zip `.fntvp` 包格式、`/usr/local/share/fnos-tv/plugins`
> 安装路径、面板以 root 运行、“fpk 不自带插件”等描述均已被后续实现取代（现为单文件 `.py`、
> `/var/lib/fnos-tv/plugins`、面板降权 `fnos-desktop`、内置插件随包默认关闭）。

> 目标：把现在写死的「首页 5 格应用磁贴」升级成可扩展的插件体系——插件自己带磁贴、
> 自己带整屏页面、也能在桌面上叠一层会走动的动画（桌面宠物）。
>
> 版本：v0.3（2026-12-10）· 四条关键取舍已定稿，见第 15 节
>
> **v0.3 变更（用户追加规格）**：首页改成 **4 排 × 5 列 = 20 格**——屏幕等分，
> 普通应用 1 格，插件用 `tile.size: [列, 行]` 自己定占几格（1–5 × 1–4），只能落进
> 一块完整的连续空格，放不下就往下退，退到 1×1 还塞不下这轮不上首页。
> **插件只住首页**：「全部应用」页只放应用入口，插件磁贴和宠物都不进去。

---

## 1. 先说结论

**接口只定三条，定死了再写代码：**

1. **`plugin.json`** —— 插件清单：我是谁、我占几格、我要什么权限、我怎么被打开。
2. **`tile payload v1`** —— 磁贴上画什么：一段纯 JSON。**磁贴不是"一个图标 + 一行字"，
   而是插件自己用格子坐标排出来的版面**，可以什么都没有、只有一块数据。
3. **`stdio JSON-RPC`** —— 宿主和插件进程怎么说话：一行一条 JSON，不用端口、不用鉴权。

最关键的取舍是第 2 条：**插件不自己画像素，只用「格子」描述版面，宿主用 Qt 画。**

理由很硬：首页是 `QToolButton` + `QIcon` 用 Qt 画的，不是网页；如果让每个磁贴塞一个
`QWebEngineView`，这台 J3455 上一个磁贴就是一个 Chromium 渲染进程，4K 下光合成就吃掉
整机一半 CPU，翻页直接卡成幻灯片。而如果只给版面描述（不给像素），插件想怎么排就怎么排，
桌面侧永远是那一套字体、圆角、间距——顺带把「换块屏图标大小就走样」这类历史坑一次性堵住
（所有尺寸只从 `home_metrics()` 的 `unit` 派生）。

插件想要整屏页面（天气详情、仪表盘大图）也照样能做：那条路复用现有的
`QWebEngineView` + `open_app()`，一个字都不用新写。

---

## 2. 现状与硬约束（为什么这么设计）

| 事实 | 位置 | 对设计的影响 |
| --- | --- | --- |
| 首页是 5 个 `QToolButton`，`setIcon/setText` + 样式表 | `fnos-tv-launcher.py` `_build_home()` / `_paint_home_slot()` | 插件磁贴必须是**自绘 QWidget**，不能借用 QToolButton 的 icon+text 模型 |
| 尺寸唯一来源 `home_metrics()`：`unit = 屏宽/9.3`，卡片 `1.5u×1.45u`，间距 `0.35u` | 同文件 4115 行 | 插件磁贴的所有尺寸必须从 `unit` 派生，禁止写死 px |
| 4K = 3840×2160，卡片 619×599，行宽 3675（屏宽 95.7%） | 同上 | 宽卡只能是 `2u+gap`（1383），刚好 3 窄 1 宽塞满一行 |
| 清单 `tv_apps.json` 已有 `name/url/icon` 与 `type=native/cmd` 两型 | `load_conf()` | 插件磁贴做成**第三种记录类型** `type=plugin`，复用面板添加流程 |
| 清单 3 秒轮询 mtime 热更新 | `_watch_conf()` / `_apply_conf_live()` | 插件装/卸/改也走这条路，不重启桌面 |
| 语音能力已有声明式注册（`voice` 字段 + 注册 CLI + `/api/tv-voice`） | `fnos_tv_voice_registry.py` | **插件直接复用这套 schema**，不另造意图语言 |
| 面板是 root，桌面是会话用户；已有 `/api/tv-apps`、`/api/app-start` | `panel.py` | 装包/启停/日志归面板；插件进程跑会话用户 |
| 2.3.0 的教训：扫描不能自动往首页加磁贴 | changelog | 插件装完只进「全部应用」，进首页要用户勾 |

---

## 3. 三种插件形态

| 形态 | 干什么 | 例子 | 阶段 |
| --- | --- | --- | --- |
| `tile` | 往磁贴里吐版面，宿主按格子画 | 天气、NAS 仪表盘、股票、快递、日历 | M1 |
| `page` | 一整屏自己的页面（网页或原生进程），OK 键打开 | 天气详情、仪表盘大图 | M2 |
| `overlay` | 叠在桌面上会走动的透明动画层 | 桌面宠物 | M3 |

一个插件可以同时声明这三种（天气 = tile + page）。

**磁贴不必是应用入口。** 它可以没有图标、没有名字、没有页面，OK 键什么都不做——
就是一个纯数据挂件（比如「下载速度」小卡）。这一点在 manifest 里就是
`icon` / `on_ok` / `pages` 全部可选。

---

## 4. 插件包格式

一个插件就是一个 zip，后缀 `.fntvp`，解到
`/usr/local/share/fnos-tv/plugins/<id>/<version>/`，`current` 软链指向在用版本：

```
weather.fntvp
├── plugin.json          # 必需：清单
├── main.py              # 必需：provider 进程入口（宿主 exec，stdio 说话）
├── icon.png             # 可选：磁贴图标；不给就是纯版面
├── img/                 # 可选：版面里 image 块引用的图
├── frames/              # 可选：overlay 用 PNG 序列（带 alpha）
└── web/                 # 可选：自带网页（插件自己起端口，只绑 127.0.0.1）
```

约束：解压后 ≤ 20 MB；`main.py` **只用 Python 3 标准库**（机器上没有 pip 环境，也不允许
插件往系统里装包）；不带 `setuid`、不带 `.so`；要调外部命令必须逐个声明 `exec:`。

---

## 5. `plugin.json` 清单

```json
{
  "api": 1,
  "id": "weather",
  "name": "天气",
  "version": "1.0.0",
  "author": "老米",
  "desc": "成都实时天气，说「今天天气」也能打开",

  "tile": {
    "layout": "custom",
    "span": 1,
    "refresh": 600,
    "canvas": [10, 10]
  },

  "pages": [
    { "id": "main", "title": "天气", "kind": "web", "port": 18710, "path": "/" }
  ],

  "on_ok": { "type": "page", "page": "main" },

  "config": [
    { "key": "city", "label": "城市", "type": "text", "default": "成都" },
    { "key": "unit", "label": "温度单位", "type": "select",
      "options": ["c", "f"], "default": "c" }
  ],

  "permissions": ["net.internet"],

  "voice": {
    "keywords": ["天气", "气温", "下雨"],
    "pages": { "main": { "words": ["天气", "气温"] } }
  }
}
```

| 字段 | 必需 | 说明 |
| --- | --- | --- |
| `api` | ✓ | 契约版本，目前只认 `1`；大于 1 提示「插件需要更新版桌面」 |
| `id` | ✓ | `^[a-z0-9][a-z0-9_-]{1,31}$`，全局唯一，卸载按它清 |
| `name` | ✓ | 中文显示名（磁贴里不一定画它，纯数据挂件可以不画） |
| `version` | ✓ | 语义化版本，升级按它比大小 |
| `tile.layout` | ✓ | `custom`（自定义版面）或预设 `hero/gauge/list/media/spark`（见 7.1） |
| `tile.span` | 可选 | `1` 或 `2`；2 = 宽卡（占一行里的两格），默认 1 |
| `tile.refresh` | 可选 | 秒，夹在 30–3600，默认 600 |
| `tile.canvas` | custom 时建议 | 格子坐标系，默认 `[10,10]`，上限 `[24,24]` |
| `icon` | 可选 | 包内相对路径；不给就用版面里的内容当图标，版面里也没图就是纯文字卡 |
| `pages[]` | 可选 | `kind=web` 给 `port`（1024–65535，只绑回环）+ `path`；`kind=native` 给 `cmd`（包内相对路径） |
| `on_ok` | 可选 | `page` / `cmd` / `event`（只给插件发一次 `tile.action`）；不给 = OK 无动作 |
| `config[]` | 可选 | 声明式设置表单，面板直接渲染：`text/number/select/bool` |
| `permissions` | 可选 | 见第 10 节；缺省 = 什么都不许 |
| `voice` | 可选 | 复用 `fnos_tv_voice_registry` 的 schema，一字不改 |

安装校验走 `normalize_manifest()`：逐条查，任何一条不合格整包拒绝，绝不半装。

---

## 6. 运行时契约：stdio JSON-RPC

宿主 exec `python3 main.py`（cwd = 插件目录，`HOME` 指到插件私有目录），双方按
**一行一条 JSON** 收发。没有端口、没有鉴权、没有 CSRF 面。

### 6.1 宿主 → 插件（请求，带 `id`，必须回）

```json
{"id":1,"method":"hello","params":{
  "api":1,
  "host":"2.6.0",
  "screen":{"w":3840,"h":2160,"unit":412.9},
  "tile":{"w":619,"h":599,"span":1},
  "theme":{"fg":"#ffffff","dim":"#9aa4ad","panel":"rgba(255,255,255,0.10)",
           "accent":"#4aa3ff","radius":45},
  "locale":"zh-CN",
  "data_dir":"/home/tvuser/.local/share/fnos-tv/plugins/weather",
  "config":{"city":"成都","unit":"c"}
}}
```

```json
{"id":2,"method":"tile.render","params":{"reason":"first"}}
{"id":3,"method":"tile.action","params":{"action":"ok"}}
{"id":4,"method":"config.set","params":{"config":{"city":"绵阳"}}}
{"id":5,"method":"suspend"}
{"id":6,"method":"resume"}
{"id":7,"method":"shutdown"}
```

回包：`{"id":2,"result":{...}}` 或 `{"id":2,"error":{"code":"bad_config","message":"..."}}`。

### 6.2 插件 → 宿主（通知，不带 `id`，不等回）

```json
{"method":"tile.update","params":{"payload":{ ... }}}
{"method":"toast","params":{"text":"天气已更新","ms":1600}}
{"method":"speak","params":{"text":"今天成都 24 度，阴"}}
{"method":"log","params":{"level":"info","msg":"open-meteo ok 1.2s"}}
{"method":"open","params":{"page":"main"}}
```

### 6.3 时序与超时（这就是体验的全部）

```
宿主启动插件 ── hello ──▶ 2s 超时
   │  成功：立刻 tile.render（800ms 超时）
   │  ├─ 有 payload → 画磁贴
   │  └─ 超时/失败 → 先画缓存 payload（带「上次 14:05」小字），后台重试
   └─ 失败：磁贴上写「插件未响应」，不挡桌面启动
```

- **不阻塞首帧**：`_build_home()` 只画占位，payload 到了原地重绘。开机第一屏绝不等插件。
- **退避**：连续 3 次 `tile.render` 超时 → 5s/15s/60s 退避，磁贴右上角一个黄点，恢复回绿。
- **空闲回收**：首页不可见（进应用 / 全部应用页）60s → `suspend`；10 分钟 → 杀进程；
  回首页 200ms 内重启，用缓存 payload 先画，不闪。
- **刷新节奏**：按 `tile.refresh` 定时问；插件也可 `tile.update` 主动推（下载进度这类）。
  同一时刻只允许一个在途 `tile.render`，不排队堆积。

---

## 7. `tile payload v1`：磁贴上画什么

### 7.1 两种写法，一个渲染器

| 写法 | 用法 | 谁生成 |
| --- | --- | --- |
| 预设 `hero/gauge/list/media/spark` | 只要几个固定字段，最省事 | 插件给平铺字段，宿主编译成 blocks |
| `custom` | 自己用格子排，想要什么版式都行 | 插件直接给 blocks |

**宿主只有一套 block 渲染器**；预设只是宿主内置的 block 模板（比如 `hero` = 标题块 +
大数值块 + 图标块 + 底部一行）。这样「自定义」不会带来第二套绘制代码，也就不会有两套
比例算法——这是音乐 TV 那次 4K 走样的根因，不能重演。

### 7.2 `custom` 的 block 契约

```json
{
  "v": 1,
  "canvas": [10, 10],
  "blocks": [
    {"type":"text",  "text":"成都 · 阴",     "pos":[0,0,7,2], "style":"title"},
    {"type":"value", "value":"24", "unit":"°C","pos":[0,2,5,4], "style":"hero"},
    {"type":"image", "src":"img/cloud.png",  "pos":[6,2,4,4]},
    {"type":"text",  "text":"明天 21~28° 小雨","pos":[0,6,10,2],"style":"caption"},
    {"type":"bar",   "value":0.62, "label":"湿度","pos":[0,8,10,2]}
  ]
}
```

- `pos` = `[列, 行, 占列, 占行]`，单位是**格子**，不是像素。`canvas` 默认 10×10。
- 宿主换算：格子宽 = 卡片内宽 / canvas 列数，格子高同理。4K 上一切按比例放大，
  1080 上等比缩小，插件一行像素都不用算。
- 块类型只有 8 个，够用且可控：
  `text`（标题/正文/说明/caption）、`value`（大数字 + 单位 + 可选前缀）、
  `image`（包内 png/svg，缺失画占位不发散）、`bar`（横条进度 + 标签）、
  `ring`（圆环进度，中间可嵌 value）、`spark`（迷你折线，最多 32 点）、
  `list`（最多 4 行 `[{label,value}]`）、`panel`（半透明底块，给内容分组）。
- 样式只给 token，不给 px：`style` ∈ `title / hero / body / caption / dim / accent / warn`；
  对齐 `align` ∈ `left/center/right`；字号、行高、圆角全部由主题推导。
- 上限：≤ 16 个块、单块 ≤ 4 行文字、`spark` ≤ 32 点、`list` ≤ 4 行。超了截断，不报错。

### 7.3 验收用的两组实测尺寸

| | unit | 卡片 | title | hero 字号 | 内边距 |
| --- | --- | --- | --- | --- | --- |
| 1080p | 206.5 | 309×299 | 27 px | 62 px | 24 px |
| 4K | 412.9 | 619×599 | 53 px | 124 px | 48 px |

两者占屏比完全一致——插件磁贴唯一的「像素纪律」：**插件给格子，尺寸由宿主算**。

---

## 8. `overlay` 与桌面宠物（M3，满屏溜达）

宠物不能塞在磁贴里（磁贴是固定格子），单开一层：
一个 `WA_TranslucentBackground` 的全屏无边框子窗口，叠在首页之上、黑幕（切应用时的幕布）
之下、音量/提示浮层之下。

```json
{
  "v": 1,
  "size": 220,
  "fps": 12,
  "states": {
    "idle":  {"dir":"frames/idle","count":8,"fps":6,"loop":true},
    "walk":  {"dir":"frames/walk","count":12,"fps":12,"loop":true,"flip":true},
    "click": {"dir":"frames/click","count":6,"fps":14,"loop":false,"next":"idle"},
    "sleep": {"dir":"frames/sleep","count":4,"fps":3,"loop":true}
  },
  "default": "idle",
  "wander": {
    "area": "home-floor",
    "speed": 180,
    "pause": [4, 14],
    "avoid": ["tiles"]
  },
  "bubble": {"max_chars": 40, "ms": 4000},
  "hit": {"pad": 0.15}
}
```

满屏溜达的具体规则（都是能跑在 J3455 上的硬约束）：

- **活动区**：默认 `home-floor` = 屏幕减去顶部 60 px、底部 120 px、减去首页磁贴行矩形
  （从 `home_metrics()` 拿，磁贴永远不被挡住）。插件也可以给 `[x1,y1,x2,y2]` 固定区域。
- **寻路**：只做「直线 + 矩形避让」，不做 A*。落点随机采样，落在磁贴矩形内就重采；
  连续 5 次采不到就原地待机。走动时线速度恒定（`speed` 是 1080p 下的 px/s，按 `unit/206.5` 缩放）。
- **状态机**：`idle → walk → idle`，每段停留 4–14 秒；点中（手机遥控的鼠标点击）→ `click` →
  说一句 `bubble`（同时可选 `notify.speak`）；30 分钟无交互 → `sleep`，任何按键唤醒。
- **按键永不抢焦点**：整层 `WA_TransparentForMouseEvents`，只有精灵矩形（`hit.pad` 外扩）吃点击；
  Qt 里用一个 1×1 的覆盖窗口做命中测试，不注册任何快捷键。
- **只在首页活着**：进应用 / 幕布升起 / 关屏 → 立刻 `suspend` + 隐藏窗口，回来再 `resume`。
  实测目标：宠物动作在 4K 下 12fps 稳定，CPU 增量 ≤ 5%；进应用后增量归零。

落地现状（2.7.38）与上面这版设计稿的三处差别，记在这里免得后来者按稿子找代码：

- 不是全屏 ARGB 子窗口，而是**宠物大小的子控件**（`PetLayer`）：这台机器没合成器，
  全屏 ARGB 窗口会整块发黑（见 2.7.11 实测）。代价是每帧重绘整个首页，好处是跟首页一起显隐、
  不吃合成器。位移由宿主插值，插件 1~2 秒推一次目标点。
- 没做寻路/避让/点击命中：插件只说「去哪、什么姿势」（`pet.state`），走直线。
- **宠物 × AI 联动**（2.7.36 起，2.7.37/38 定稿）：AI 回答开始 → `PetLayer.hold()`（收步、切 sit、按站位
  翻面朝屏幕中间，说话期间插件的走动指令一律忽略）；首页上的 `PetBubble` 在猫头顶流式吐字（120ms 两字、
  只留最近三行、框宽屏宽 34% 上限 520、字号 26，尾巴指着猫，贴顶时翻到猫下方）；朗读结束挂 2.2 秒再收、
  按键打断当场收、换宠物一起收，之后 `unhold()`，插件下一拍重发目标点，猫自己接着溜达。
  **回答只在一处出现**，由插件清单 `pet.say` 定死：`"bubble"` = 宠物气泡，桌面底部那排逐段字幕整块让出来，
  请求阶段的「正在问 AI…」也在回答到达时收掉；`"subtitle"`（默认）= 桌面字幕，宠物不参与。写错或写成
  别的值一律回落字幕，插件选不了「两边都要」。

---

## 9. 语音接入（直接复用，不新造）

现有 `voice` schema 已经能表达「说这些词 → 找这个应用」，插件只是把声明带在清单里：

- 「成都天气怎么样」→ 命中 `keywords:["天气"]` → 走 `pages.main` 打开插件页，而不是去搜片名；
- 「打开天气插件」→ 按 `name` 打开；
- 插件页开着时说「刷新」这类词，若 `on_ok.type=event`，宿主转成一次 `tile.action`；
- 宠物说了什么，走 `notify.speak`，和助手朗读是同一条通道（也就自动继承了「换回答语就缓存」那套）。

注册仍走同一个入口：安装时面板替它调 `fnos-tv-voice-register`，卸载时摘掉——
和红果短剧、音乐 TV 同一条路，桌面代码里依旧不出现插件名。

---

## 10. 权限与安全（bwrap 沙箱，2026-12-11 起）

2.7.35 之前插件是**会话用户权限的普通进程**，同 uid 能读 WebEngine 的 profile（里面的面板
登录 cookie 等于面板管理员）、`~/.ssh`、`~/.git-credentials`，也能免密打回环 `/api`。现在改成
四层：

1. **bwrap 沙箱**（`fnos_tv_plugin_host.sandbox_argv`）：家目录、`/root`、`/tmp`、`/var`、
   `/run`、`/vol1`、`/vol2` 全部换成空 tmpfs；`/proc` 单独一套（看不见桌面进程，也就没有
   `/proc/<pid>/root` 这条绕路）；只留系统目录（只读）、插件代码（只读）和自己那份数据目录
   （可写）。DNS 单独把 `/run/resolvconf` 挂回来。拿不到 bwrap 的机器退回直跑，启动日志写
   `sandbox=off`。**注意它不换 uid**：挡的是「文件看得见」和「内网口子随手能用」，不是进程身份。
2. **入口只有一处**：只能从面板网页上传（需面板登录）。电视上点链接、插件之间互相装，一律不认。
3. **环境隔离**：不把 NAS 账号密码、面板令牌、`tv_apps.json` 塞进插件环境；`HOME` 指向它
   自己的数据目录；插件包目录只读（root:root 755，插件改不了自己、也装不了新插件）。
4. **回环口令**（`local_auth.py`）：`/api/ai/*`、`/api/app-start`、`/api/tv-voice` 原来
   「来自 127.0.0.1 就免认证」，现在还要带 `X-FNTV-Local`（`/var/lib/fnos-tv/local.token`，
   桌面用户家目录一份镜像，0600）。沙箱里两处都看不见。AI 问答另有配额：每分钟 6 次、
   每天 200 次（日计数落盘）。

`permissions` 声明（`net.internet` / `net.loopback` / `exec:*` / `read:*` / `notify.speak`）
仍然只是**给安装页看的自述**，运行时并不按它拦——真正的边界是上面那四层。

---

## 11. 安装 / 上传 / 启用

面板新增一栏「插件」（挨着「应用 / 直播 / 语音」）：

1. 上传 `.fntvp` → 解到临时目录 → 校验 `plugin.json`、算 sha256、列权限 →
   页面显示「天气 v1.0.0 / 占 1 格 / 需要：出网」→ 点安装。
2. 装完写 registry `/usr/local/share/fnos-tv/plugins.json`（root 持有），并调
   `fnos-tv-voice-register`。
3. 桌面 3 秒内热更新：插件出现在**「全部应用」**页，首页不自动占位（沿用 2.3.0 口径）；
   用户在面板首页 5 格里勾它，才进首页。
4. 停用 / 卸载：先 `shutdown` 插件进程，再移 registry 条目，删包目录（私有数据可选保留），
   摘掉语音声明。桌面同样 3 秒内消失，不留死磁贴。
5. 升级：按 `version` 比大小，先装新目录再切 `current` 软链，失败回滚。

---

## 12. 代码落点

新增：

| 文件 | 内容 |
| --- | --- |
| `app/server/fnos_tv_plugin.py` | 清单 schema 校验 + registry 读写，零依赖、任何输入不抛异常（照 `fnos_tv_voice_registry.py` 的写法） |
| `app/server/fnos_tv_plugin_host.py` | 子进程 RPC：spawn/hello/render/action/退避/空闲回收/缓存；非阻塞读，绝不在 UI 线程等 |
| `app/server/fntv_plugin.py` | 给作者用的 SDK（单文件）：`Plugin("weather").tile(fn).run()` |
| `app/server/fnos-tv-plugin` | CLI：`list / install / enable / disable / uninstall / logs / validate` |
| `plugins/examples/{weather,dashboard,pet}/` | 三个可跑示例，同时当契约测试 |
| `docs/plugin-api.md` | 给第三方看的执行版文档 |
| `tests/test_plugin_manifest.py`、`tests/test_plugin_blocks.py`、`tests/tv/unit/test_tile_span.py` | 清单校验、block 渲染坐标、宽卡布局 |

修改：

| 文件 / 函数 | 改动 |
| --- | --- |
| `fnos-tv-launcher.py` `load_conf()` | 认 `type=plugin` 记录（`plugin` 字段 + `icon`） |
| `_paint_home_slot()` | 分 `AppTile(QToolButton)` 与 `PluginTile(QWidget)` 两条分支，尺寸都取自 `unit` |
| 新 `TvTilePainter` | 唯一 block 渲染器 + 5 个预设编译函数 |
| `_build_home()` / `_build_listpage()` / `plan_home_slots()` | 支持 `span=2`；一行按 5 单位排，放不下换行 |
| `_move_focus()` / `_activate_home_slot()` | 焦点序列按「格」算，宽卡算两格 |
| `_watch_conf()` / `_apply_conf_live()` | 顺带重载 registry，装卸热生效 |
| 新 `_plugin_tick()`（1s） | 只驱动可见页的刷新与 overlay 帧，不可见什么都不做 |
| 新 `PetLayer(QWidget)` | overlay 窗口、帧缓存、矩形避让、命中测试 |
| `panel.py` | `/api/tv-plugins`（GET/上传/启停/配置/日志）+ 面板「插件」页 |
| `scripts/build_fpk.sh` | 部署 `plugins/`（只放 examples）与 CLI |

---

## 13. 里程碑

**M1 · 插件核心（2.6.0，约 4 天）**

- 清单校验 + registry + stdio RPC + `PluginTile` + block 渲染器（含 5 个预设）+ 面板「插件」页
  + CLI + 天气示例（custom 版面：图标 + 大温度 + 湿度条 + 明天一行）
- 验收：1080/4K 截图 block 相对位置一致（灰度量化比对）；天气 10 分钟刷新；手动 `kill`
  插件桌面不崩、磁贴显示「未响应」；卸载后磁贴 3 秒消失、registry/语音声明/数据目录全清；
  `pytest tests/test_plugin_*.py` 全绿

**M2 · 页面、动作与设置（2.6.x，约 3 天）**

- `pages`（web/native）+ `on_ok` 三种动作 + 声明式设置表单 + `config.set` + 仪表盘示例
  （CPU/内存/磁盘/温度，`read:/proc` + `read:/sys/class/thermal`，宽卡 2 格版面）
- 验收：OK 打开仪表盘页、返回后首页焦点不丢；面板改城市后电视 15 秒内变；页面走现有
  `open_app()` 全屏，不新开窗

**M3 · overlay 与桌面宠物（2.7.0，约 6–7 天）**

- `PetLayer` + 帧序列 + 满屏溜达（矩形避让、状态机、点击说话）+ 自定义首页屏
  （插件可注册「右一屏」，左右键从默认首页切过去）
- 验收：4K 下 12fps 稳定、CPU 增量 ≤ 5%；进应用后增量归零；宠物不抢焦点、不吃方向键、
  不压磁贴；连开 12 小时不累积内存（RSS 曲线平）

---

## 14. 风险与明确不做

| 风险 | 处理 |
| --- | --- |
| 4K 比例再次走样 | 插件只给格子，像素全由宿主算；截图 + 灰度量化对比 1080/4K（音乐 TV 就是这么验的） |
| 自定义版面画得太乱 | 只有 8 种块、只给样式 token、不给 px 和字体；16 块上限 |
| 插件拖慢首屏 | 首帧不等插件，缓存优先；800ms 渲染超时；退避 |
| 进程数膨胀 | 每插件一进程，空闲 10 分钟必杀；基线 RSS 30–40 MB，同屏建议 ≤ 4 个 |
| 契约冻结后被推翻 | `api` 版本号 + 只增字段不改语义；`plugins/examples` 当契约测试 |
| 被当沙箱用 | 2.7.35 起插件跑在 bwrap 里（家目录/数据卷/`/var`/`/proc` 隔离），但仍**不换 uid**：
文档与安装页要写明「沙箱挡文件与内网口子，不挡进程身份」，只装信任来源 |

不做：JS/HTML 磁贴（一个磁贴一个 WebEngine，J3455 直接跪）；root 插件；插件直接读写
`tv_apps.json`；插件改桌面外观（背景、字体、焦点环）；插件里塞任意字体文件。

---

## 15. 决策记录

已定稿（2026-12-10）：

1. **运行时**：Python 3 标准库，`main.py` 自带入口，不允许第三方依赖。
2. **版式**：允许自定义——磁贴用格子坐标排块，可以完全没有图标、没有入口，纯数据挂件；
   预设 5 种只是宿主内置的块模板，不构成上限。
3. **来源**：只允许面板上传（`/api/tv-plugins`），托管在应用中心的 fpk 也不自带插件。
4. **宠物**：满屏溜达，会避让磁贴、点击能说话；代价是 M3 从 4–5 天涨到 6–7 天。

仍待定（实现前定即可）：

1. 首页宽卡是否开放给普通应用，还是只有插件能 `span=2`？
2. 插件磁贴最多同时跑几个（建议 4，超出的按最近使用挂起）？
3. 宠物在「全部应用」页要不要跟过去，还是只在首页出现（建议只在首页）？
