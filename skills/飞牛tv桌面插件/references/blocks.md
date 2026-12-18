# 磁贴块（payload / blocks）速查

真机实现的校验在 `app/server/fnos_tv_plugin.py::payload_blocks`，画法在
`app/server/fnos_tv_tile.py::paint_blocks`（唯一渲染器，预设版式也走它）。两者不一致时
以代码为准。

## payload 外形

```python
{"canvas": [5, 15], "blocks": [ {...}, {...} ]}     # blocks ≤ 16，canvas 每边 2–24
```

- 每块必须有 `pos: [x, y, w, h]`（格子坐标）。`w/h ≤ 0` 或起点越界整块丢掉；
  超出画布的宽高会被裁到画布内，不会画到卡片外面。
- 可选 `style`：`title / hero / body / caption / dim / accent / warn`（不在表里忽略）。
- 可选 `align`：`left / center / right`。
- 任一字段不合法只丢这一块，其余照画——插件坏数据不能把整张卡变空白。

## 每种块

| type | 字段（长度/取值上限） | 画出来是什么 |
|---|---|---|
| `text` | `text`：字符串 或 数组（数组按行拼，≤4 行），截 200 字 | 多行文字，`\n` 换行 |
| `value` | `value` ≤16 字、`unit` ≤8 字、`prefix` ≤8 字 | 大数字，`prefix` 在左、`unit` 在右下小字 |
| `image` | `src`（相对包内路径，只允许 `png/jpg/jpeg/webp/svg/gif`），`fit`：`cover`(默认)/`contain` | 封面/图标，从插件目录读 |
| `bar` | `value` 0–1（自动夹住），`label` ≤24、`text` ≤16 | 进度条；有 label/text 时标签占上 45% |
| `ring` | `value` 0–1，`value_text` ≤12 | 圆环进度，中间写数 |
| `spark` | `points`：≥2 个数、≤32 个 | 折线趋势 |
| `list` | `items`：≤4 行，`{label,value}` 或 `[label, value]`，各 ≤24 字 | 键值列表 |
| `panel` | `alpha` 0–1，默认 0.12 | 半透明底板，用来给一组块打底 |
| `icon` | `name`：见下表 | 内置矢量图标，按短边等比居中 |

`image` 的路径必须是插件目录内的相对路径（拒绝绝对路径和 `..`）；单文件插件没有素材
目录，所以实际能用图片的只有带目录的老 zip 包插件，新插件请用 `icon`。

## 内置图标（`icon` 块）

宿主自己画的矢量图，插件只说名字——emoji 要系统装彩色字体，SVG 又没法随单文件插件走。

| 名字 | 长什么样 | 常见对应 |
|---|---|---|
| `sun` | 黄太阳 + 八道光芒 | 晴 |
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

名字不在表里这块会被丢掉（不是画空白）。加新图标要动宿主：`ICONS` 白名单 +
`fnos_tv_tile._draw_icon` 里加画法，两处都改还得各加一条测试
（`tests/test_plugin_blocks.py::test_every_icon_name_has_a_draw_branch`）。

## 字号与几何系数

渲染时 `unit` 由卡片尺寸算：`unit = min(卡片宽, 卡片高) × 0.78`；卡片内边距
`pad = max(2, unit × 0.10)`；圆角取列宽 `cell_w / 9`（不是 unit/9）。

卡片像素由启动器 `home_metrics(窗口宽, 窗口高)` 算，**用的是 Qt 逻辑像素**（4K 屏
`Xft.dpi=144` 时 dpr=1.5，逻辑 2560×1440；1080p 是 1280×720）：

```
mx = w×0.018, my = h×0.03, gap = (w-2mx)×0.018
cell_w = (可用宽 - 4×gap)/5, cell_h = (可用高 - 3×gap)/4
卡片 = [列×cell_w + (列-1)×gap, 行×cell_h + (行-1)×gap]
```

| style | 字号 | 字重 | 颜色 |
|---|---|---|---|
| `hero` | 0.300 × unit | 粗 | `#ffffff` |
| `title` | 0.130 × unit | 粗 | `#ffffff` |
| `body` | 0.108 × unit | 常规 | `#eef2f6` |
| `caption` | 0.092 × unit | 常规 | `#9aa4ad` |
| `dim` | 0.108 × unit | 常规 | `#9aa4ad` |
| `accent` | 0.108 × unit | 常规 | `#4aa3ff` |
| `warn` | 0.108 × unit | 常规 | `#ffb020` |

4K 屏（逻辑 2560×1440）：gap≈44.4、单元格≈458×305、圆角≈50.9：

| size | 卡片（逻辑像素） | unit | hero ≈ |
|---|---|---|---|
| 1×1 | 458 × 305 | 238 | 71px |
| 2×1 | 960 × 305 | 238 | 71px |
| 1×2 | 458 × 655 | 357 | 107px |
| 2×2 | 960 × 655 | 511 | 153px |

（如果窗口真按 3840×2160 物理像素算，数值 ×1.5：单元格 687×458、unit 357/536/766；
1080p 逻辑 1280×720 则 ×0.5：单元格 229×152、unit 119/179/255。）
不管屏幕多大，1×1 与 1×2 的 unit 比约 1:1.5，2×2 再大一圈——同一份 block 套在 2×2 上
字大约翻一倍；排版密度要按卡片实际格子数设计，不能只按像素想象。

## 画布怎么定

画布只是把卡片切成 `canvas_w × canvas_h` 个格子，`pos` 用这些格子。选它的目的只有一个：
让行高和字号匹配。经验值：

- **行高 ≈ 卡片高 / canvas_h，要不小于你要放的最大字号**。一个 `hero` 数字给 3 行，
  `title` 给 1–2 行，`caption` 1 行。
- 横向按 5 格切最省事（首页本来就是 5 列）：1 格宽的卡 `canvas_w = 5`，
  2 格宽用 10，3 格宽用 15。
- 纵向别用 10 行分 3 组指标——行高会偏大、组间距只能靠留空行挤出来。实测 1×2 竖卡
  用 `[5, 15]`（每组 5 行：label 1 + 数字 3 + 条 1）最匀；2×2 用 `[10, 10]` 舒服。
- 同尺寸卡片之间尽量统一画布，改版时好对比。

参考：`plugins/examples/sysmon.py` = `[5, 15]`（1×2），`weather.py` = `[10, 10]`（2×2）。

## 版式预设（不想自己算坐标时）

`tile.layout` 写 `hero` / `gauge` / `list` / `media` / `spark`，然后在 payload 里给
`title/subtitle/value/unit/text/items/points/image/value_text`，宿主套内置模板
（`preset_blocks()`）。要精细控制就写 `layout: "custom"` 自己给 blocks——仪表盘、
天气这类都是 custom。
