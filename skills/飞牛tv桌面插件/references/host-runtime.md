# 清单字段与宿主运行时

## 包用户运行方式（先看这段）

2.7.144 起桌面按应用中心包用户（`run-as=package`）运行：用户 `fnos-desktop`（uid 999），
应用目录 `/vol1/@appcenter/fnos-desktop`，运行时根目录
`/vol1/@appdata/fnos-desktop/runtime`。面板和桌面进程都套在 bwrap 运行时命名空间里，
所以文档里的“逻辑路径”和宿主机上的“真实路径”是两套：

| 命名空间内（面板/桌面/插件进程看到） | 宿主机真实路径（SSH 查文件用） |
|---|---|
| `/var/lib/fnos-tv` | `/vol1/@appdata/fnos-desktop/runtime/var/lib/fnos-tv` |
| `/usr/local/bin` | `/vol1/@appdata/fnos-desktop/runtime/bin` |
| `/tmp` | `/vol1/@appdata/fnos-desktop/runtime/tmp` |
| `/run/user/999` | `/vol1/@appdata/fnos-desktop/runtime/run/user/999` |
| `/usr/local/share/fnos-tv` | `/vol1/@appdata/fnos-desktop/runtime/share/fnos-tv` |
| `/var/apps/fnos-desktop/target`（指向应用目录） | `/vol1/@appcenter/fnos-desktop` |

桌面用户家目录保持为 `/vol1/@apphome/fnos-desktop`（内含 `.cache/fnos-tv/plugins`）。
**因此不要在宿主机直接执行 `sudo fnos-tv-plugin install`**：宿主机根文件系统下的
`/var/lib/fnos-tv` 并不是桌面看到的运行时目录，写进去桌面不会加载。插件安装只走面板上传，
CLI 由面板在运行时命名空间内调用。

## PLUGIN 清单（宿主 `app/server/fnos_tv_plugin.py::normalize_manifest()` 校验）

| 字段 | 规则 | 备注 |
|---|---|---|
| `api` | 只能是 1，可省略（单文件插件自动补） | 比桌面新的契约会被拒 |
| `id` | 2–32 位 `[a-z0-9_-]` | 决定安装目录，装上后不可改 |
| `name` | ≤16 字 | 首页卡片下面的名字 |
| `version` | `x.y.z` | 升级只改它，位置/数据保留 |
| `author` | ≤32 字 | |
| `desc` | ≤120 字 | 面板里显示 |
| `kind` | `tile`（默认）/ `pet` | `pet` 不能带 `tile`，见 SKILL.md 桌面宠物一节 |
| `tile.layout` | `custom`/`hero`/`gauge`/`list`/`media`/`spark` | 非 custom 走内置模板，缺省 `hero` |
| `tile.size` | `[列, 行]`，1–5 × 1–4 | 首页 5 列 × 4 排；旧写法 `span` 1/2 仍兼容 |
| `tile.canvas` | `[宽, 高]`，各 2–24，缺省 10×10 | 见 blocks.md |
| `tile.refresh` | 30–3600 秒，缺省 600 | 桌面按点请一次 `tile.render` |
| `tile.fallback_text` | ≤24 字 | 拿不到数据时的占位 |
| `pages` | ≤4 个，id `[a-z0-9_-]{1,24}`；`kind=web` 给 `port`(1024–65535，只许回环)+`path`(≤120)+`title`(≤24)；`kind=native` 给包内相对 `cmd`+`args`(≤8 个、每个 ≤64) | 插件自带全屏页面时用 |
| `on_ok` | `page`(要指向 pages 里的 id) / `cmd` / `event`(转给 `@p.on("ok")`) | 不写就是「没有页面」提示 |
| `config` | 面板可改的键值项，进 `ctx.config`，≤12 项：`{key,label,type,default}`，key `[a-zA-Z0-9_.-]{1,24}`，type `text/number/select/bool`，label ≤24，select options ≤12 | |
| `permissions` | ≤12 项，前缀 `net.` / `exec:` / `read:` / `notify.` | 只是声明，按需写 |
| `voice` | 语音关键词声明（可选） | 让「打开仪表盘」这类说法能路由到插件 |
| `icon` | 面板里显示的图标名（可选） | |
| `pet` | 仅 `kind="pet"`：`size` 48–720（缺省 200）、`fps` 帧版 2–24（`engine="rig"` 时 2–60）、`speed` 40–900、`say` `bubble`/`subtitle`（缺省 subtitle）、`engine` `frames`/`rig`（`rig` 需 `assets` 贴图目录名，缺省 `pet_douya`） | |

`PLUGIN` 必须是字面量：面板用 `ast.literal_eval` 静态读，**不 import**（面板不执行插件代码，
只做静态校验）。写成 `PLUGIN = dict(id=...)` 或引用变量会被判成「PLUGIN 只能是字面量」。
单文件插件源码上限 512KB（`MAX_SOURCE_BYTES`）；兼容老 `.fntvp` zip 包（解压上限 20MB）。

## SDK 用法（`app/server/fntv_plugin.py`，部署为 `fntv_plugin`）

```python
from fntv_plugin import Plugin
p = Plugin(PLUGIN["id"])

@p.tile                                  # 磁贴渲染：返回 payload，宿主超时 0.8s
def tile(ctx):
    return {"canvas": [5, 15], "blocks": [...]}

@p.on("ok")                              # 遥控器 OK（清单 on_ok 要写 event/ok）
def on_ok(ctx):
    p.toast("刷新了")                     # 16 字内浮层
    return None                          # 返回 dict 也会被当成新 payload

p.every(2, _sample)                      # 周期任务：普通调用，不是装饰器！
p.run()                                  # 阻塞读 stdin，必须最后一行
```

| 方法 | 作用 |
|---|---|
| `p.push(payload)` | 主动更新磁贴。桌面侧有合并窗口：1 秒内多次 push 只留最后一份并触发一次重绘；单条超 256KB 本地拦下并回 error `payload_too_large` |
| `p.toast(text, ms=1600)` | 屏幕浮层提示，60 字截断 |
| `p.speak(text)` | 走助手朗读通道（没装语音资源时静默跳过） |
| `p.open(page_id)` | 让桌面跳到本插件的某个页面 |
| `p.log(msg, level="info")` | 写插件日志（位于运行时 `plugin-logs` 或桌面用户 cache/logs） |
| `p.pet_def(frames)` | 宠物：交贴图/帧表规格（`kind="pet"` 用） |
| `p.pet_state(state, to=None, flip=None)` | 宠物：报状态（走/坐/睡）、目标与朝向 |
| `p.ctx.get(key, default)` | 读面板里配的 `config` |
| `p.ctx.unit` | 当前 unit（卡片短边 × 0.78） |
| `p.ctx.data_dir` / `p.ctx.path(...)` | 可写数据目录（宿主把插件进程 `HOME` 也指到这里；当前是 `/vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins`，**所有插件共用**，存自己的东西请带插件名前缀） |

`ctx` 还带 `screen`（屏幕逻辑尺寸/unit）、`tile`（本卡尺寸）、`theme`、`locale`、`host`。

## 消息与超时（宿主 `app/server/fnos_tv_plugin_host.py`）

- 每个插件一个子进程，一行一条 JSON（单行上限 1MB，超长行整条丢并记日志）。
- 宿主发：`hello`(2s) / `tile.render`(0.8s) / `tile.action`(0.4s) / `config.set` /
  `suspend` / `resume` / `shutdown`。
- 插件发不带 `id` 的通知：`tile.update` / `toast` / `speak` / `open` / `log` /
  `pet.def` / `pet.state`（宠物专用）。
- 宿主维护的等待回包表 `_inbox` 上限 `MAX_INBOX=256`（正常只有一个在途请求），满或超时会
  清掉对应 id；payload 上限 `MAX_PAYLOAD_BYTES=256KB`（整条丢）；push 合并窗口
  `PAYLOAD_MIN_INTERVAL=1.0s`，落盘合并 `CACHE_MIN_INTERVAL=1.0s`。
- 连续 3 次失败 → 状态 `error`，磁贴右上角黄点；进程退出后按 5/15/60 秒退避重起。
- 首页不可见满 60 秒发 `suspend`，10 分钟杀进程；回到前台重起，先画磁盘缓存的旧 payload。
- `status`：`idle` / `starting` / `ready` / `error` / `asleep`。磁贴「加载中…」= 还没拿到 payload。
- **沙箱**：2.7.35 起子进程套 `bwrap`；2.7.83 起找不到 bwrap 直接拒跑（fail-closed，
  `SANDBOX_UNAVAILABLE_MSG`），面板 `/api/tv-plugins/upload`、启用接口此时都拒绝。
  `_sandbox_bin()` 优先用 `$FNOS_TV_VENDOR/bin/bwrap`（实机即
  `/vol1/@appcenter/fnos-desktop/vendor/bin/bwrap`），没有才退回 `/usr/bin/bwrap`。
  沙箱内 `/home`、`/root`、`/tmp`、`/run`、`/var`、`/vol1`–`/vol4`、`/media`、`/mnt`、`/opt`、
  `/srv`、`/boot` 是空 tmpfs；`/proc` 单独挂载；`/etc` 等系统目录只读（还挂回 DNS
  `/etc/resolv.conf` / `/run/resolvconf` / `/run/systemd/resolve`）；插件目录只读、
  `data_dir` 可写；`--unshare-pid/ipc/uts/cgroup`。

## 文件系统布局

下表同时给出命名空间内逻辑路径与宿主机真实路径（`R=/vol1/@appdata/fnos-desktop/runtime`）：

| 逻辑路径 | 宿主机路径 | 内容 |
|---|---|---|
| `/var/lib/fnos-tv/plugins/<id>/<ver>/main.py` | `$R/var/lib/fnos-tv/plugins/<id>/<ver>/main.py` | 插件本体（面板安装时写入，属主 `fnos-desktop`） |
| `/var/lib/fnos-tv/plugins.json` | `$R/var/lib/fnos-tv/plugins.json` | 注册表（`v:1`）：启用状态、首页 `pos`、manifest 摘要；旧位置 `/usr/local/share/fnos-tv/plugins.json` 仅在存在时自动迁移 |
| `/var/lib/fnos-tv/plugin-logs/<id>.log` | `$R/var/lib/fnos-tv/plugin-logs/<id>.log` | 插件日志（目录存在且可写时优先） |
| `~/.cache/fnos-tv/plugins/logs/<id>.log` | `/vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins/logs/<id>.log` | 回退日志路径；momo 当前实际在这里 |
| `~/.cache/fnos-tv/plugins/` | `/vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins/` | 插件进程 `HOME` 与 `ctx.data_dir`（所有插件共用）；宿主也把 payload 快照 `<id>.json` 放这里 |
| `/tmp/fnos-tv-ctl-<uid>` | `$R/tmp/fnos-tv-ctl-<uid>` | 桌面控制口（unix socket；包用户默认 uid=999，即 `...-999`） |
| `/usr/local/bin/fnos-tv-plugin` | `$R/bin/fnos-tv-plugin`（指向应用目录 `bin/fnos-tv-plugin`） | 面板/运行时命名空间内使用的 CLI；宿主机 `/usr/local/bin/fnos-tv-plugin` 属 root，别拿它直接 install |
| `/var/apps/fnos-desktop/target/server/builtin-plugins/` | `/vol1/@appcenter/fnos-desktop/server/builtin-plugins/` | 内置插件（weather/sysmon/pet_douya，打包时从 `plugins/examples/` 拷入），随安装登记、默认停用、不可卸载 |

插件源码不在 fpk 插件目录里：`plugins/examples/*.py` 只是仓库里的源码；单文件插件安装只走
面板「桌面插件」上传，旧 `.fntvp` zip 包也由面板上传入口交给运行时 CLI 安装。

## 调试方式（包用户模式）

**安装/升级/启停/卸载**：在面板「桌面插件」页操作（或网页调
`POST /api/tv-plugins/upload` 与 `POST /api/tv-plugins`）。不要从宿主机 SSH 直接跑
`sudo fnos-tv-plugin install/enable/uninstall`，原因见上面“包用户运行方式”。

**只读校验源码**（不写注册表，宿主机可跑）：

```bash
cd /vol2/1000/fnos-tv-desktop
python3 app/server/tv_plugin_register.py validate plugins/examples/<id>.py
```

**看注册表/插件文件/日志**（宿主机直接读运行时目录，不需要进命名空间）：

```bash
R=/vol1/@appdata/fnos-desktop/runtime
python3 -m json.tool "$R/var/lib/fnos-tv/plugins.json" | head -80
tail -n 60 /vol1/@apphome/fnos-desktop/.cache/fnos-tv/plugins/logs/<id>.log
```

**控制口自检**（宿主机 socket 路径；`<uid>` 默认 999）：

```bash
python3 - <<'PY'
import json, socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(4)
s.connect("/vol1/@appdata/fnos-desktop/runtime/tmp/fnos-tv-ctl-999")
s.sendall(b'{"t":"plugin_state"}\n')
print(s.recv(65536).decode())
PY
# {"ok": true, "t": "plugin_state", "workers": ["sysmon", "weather"],
#  "tiles": [{"pid": "sysmon", ... "status": "ready", "blocks": 9}, ...]}
```

`version` 每变一次说明桌面重画过一帧——数字一直涨而屏幕不动，问题在渲染不在数据。
CLI 的 `list/info/logs/enable/disable/uninstall` 仍存在于 `app/server/tv_plugin_register.py`，
但只在运行时命名空间内（面板正是这么调它）指向正确数据目录；日常排障直接读上面的运行时文件
和控制口即可。

## 首页落位

- 装好后 `enabled=true` 的磁贴插件进首页空格：宿主按 `size` 找第一块放得下的空矩形，
  放不下先减行再减列；完全放不下就**不上首页**（面板「桌面插件」页仍显示已装/可调），
  不会进「全部应用」。
- 内置插件首次安装都在停用状态（`enabled=false`），面板点开启才上桌面；升级时
  `ensure_builtin_plugins()` 会用包内新版源码刷新已存在的内置插件，但保留用户的启用状态和位置。
- 面板「桌面插件」页有一块 5×4 的格子，拖动能改 `pos`（不能重叠/越界），存进注册表，
  电视端 3 秒内跟随。
- 想强制某个位置：在面板里拖（或只读检查注册表 `pos`），别在插件里做。

## 与宿主代码的分工

| 只改插件文件 | 改宿主（要重新打包装机） |
|---|---|
| 数据怎么取、排版怎么写、`p.every` 节奏 | 新增块类型、新增内置图标、新权限前缀、新的 `on_ok` 类型、新清单字段 |
| 面板重新上传 `.py` 即可，~3 秒热重载 | `tools/build_fpk.sh` → momo Web UI 应用中心安装 → 再验证 |

宿主相关文件：`app/server/fnos_tv_plugin.py`（清单/块校验）、`fnos_tv_tile.py`（渲染）、
`fnos_tv_plugin_host.py`（进程/超时/沙箱）、`fnos-tv-launcher.py`（首页落位与 1 秒 tick）、
`fnos_tv_pet.py` / `fnos_tv_pet_rig.py`（宠物引擎）、`fntv_plugin.py`（SDK 本体）、
`tv_plugin_register.py`（CLI）。改宿主模块还要核对
`app/server/panel_display.py` 的 `voice_files` 部署表、`panel.py` 的 `SHIP_PATHS`、
`tools/build_fpk.sh` 的 py_compile 清单和 `tests/test_plugin_modules_deployed.py`。
接口全文另见仓库 `docs/plugin-api.md`。