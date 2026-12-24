# 面板模块拆分（2.7.92 之后的维护改造）

`app/server/panel.py` 原来是 1.36 万行的单文件：HTTP 路由、安装流程、音频、显示/会话、
语音模型、前端页面全挤在一起。面板按职责拆成 13 个文件（2.7.114 又把路由按业务域拆成
4 个 mixin），`panel.py` 只保留配置、状态、通用 helper、CLI 和装配逻辑。

| 文件 | 职责 | 主要内容 |
| --- | --- | --- |
| `panel.py` | 粘合层 / composition root | 路径/配置读写、默认值、状态文件、包用户状态采集、通用 `run/log/atomic_write`、CLI、装配 `PanelServices` |
| `panel_services.py` | 显式服务接口 | `ConfigStore` / `AuthService` / `TaskManager` / `Installer` / `NasClient` 协议及默认适配器 `PanelConfigStore` / `PanelAuthService` / `PanelTaskManager` / `PanelInstaller` / `PanelNasClient` |
| `panel_routes.py` | 路由入口 | `Handler`（鉴权/CSRF/解析/路由分发）、登录与改密、TLS/Unix HTTP server、路由相关 helper |
| `panel_routes_system.py` | 系统路由 | `SystemRoutesMixin`：状态、配置、显示、直播源、硬件驱动、桌面启停/自启、安装 |
| `panel_routes_media.py` | 媒体路由 | `MediaRoutesMixin`：影视TV、音乐TV、遥控、音频输出 |
| `panel_routes_ai.py` | AI/语音路由 | `AiVoiceRoutesMixin`：AI 助手、TTS、语音配置与模型下载 |
| `panel_routes_tv.py` | TV 路由 | `TVRoutesMixin`：TV 应用清单、插件安装/开关、首页布局、语音能力登记 |
| `panel_install.py` | 安装 | 包用户运行时部署、旧配置迁移、依赖自检、`install_now`、升级/卸载收尾（不再执行 apt/dpkg） |
| `panel_audio.py` | 音频 | 麦克风增益、声卡/用户组检查、音频状态、电视音量、息屏计时 |
| `panel_display.py` | 显示 | cage/XWayland 桌面启停、显示模式（xrandr 兼容层）、包用户运行时映射、硬件驱动 |
| `panel_voice.py` | 语音 | 语音配置、Vosk/SenseVoice 模型下载/校验/切换、语音补丁 |
| `panel_static.py` | 前端静态 | 面板 `PAGE`、登录页、强制改密页、页面前缀注入与渲染 |
| `panel_musicweb.py` | 音乐TV 设置 | 加载随包的 `app/native/music-tv/webconfig.py` 逻辑层，提供 `/api/music/*` 六条接口与设置卡片所需状态（2.7.107 起） |
| `panel_deps.py` | 依赖自检 | 运行时依赖台账、基线版本漂移报告与 `panel.py deps` 子命令 |

## 显式依赖注入

固定下来的约定：**面板的配置存储、认证、后台任务入口、安装状态机与 NAS 客户端只通过
`panel_services` 注入，路由不再直接调用 `_P` 的对应全局函数。**

- `panel.py` 是唯一的 composition root：`build_services()` 组装 `PanelServices`，
  `get_services()` 提供进程级默认实例；`cmd_serve` 把同一个实例同时挂到 TCP
  `_PanelHTTPServer.services` 和 Unix `_UnixHTTPServer.services` 上。
- `Handler.services` 取值顺序：`self._panel_services`（单测显式注入）→
  `self.server.services`（生产/测试 server）→ `_P.get_services()`（直接用 stdlib
  server 起 Handler 的既有测试兼容路径）。
- 已迁移到 `services.config` / `services.auth` 的接口：登录、退出、改密、
  `_auth_ok` / `_issue_token` / `_password` / `_panel_user` / `_must_change_pwd`，
  以及系统路由的 `_get_config`、`_get_login_diag`、`_post_autostart`、`_post_config`。
- 第二阶段补齐三个业务服务：
  - `services.tasks`（`PanelTaskManager`）：按业务名登记任务启动器与状态查询，
    系统路由的 `_post_desktop` / `_post_hw_drivers` 与状态采集通过
    `submit("desktop"|"hw")`、`status("desktop"|"hw")` 访问；
  - `services.installer`（`PanelInstaller`）：封装安装状态机，`_post_install`
    与 `collect_status` 分别调用 `install()` / `state()`；
  - `services.nas`（`PanelNasClient`）：封装 NAS 账号凭据写入、影视TV 账号同步和
    媒体登录，`_post_config`、`_post_mediatv_login` 与 TV 应用的登录提示均改走它。
- 兼容性约束：默认 `PanelConfigStore` 每次调用时解析 `panel.read_conf/write_conf/
  redact_conf`，默认 `PanelAuthService` 与 `panel.TOKENS` 共用同一个 dict，默认
  `PanelTaskManager` / `PanelInstaller` / `PanelNasClient` 同样持有可调用函数引用，
  因此既有测试对 `panel.read_conf`、`panel.start_install_async`、`panel.get_state`
  等的 monkeypatch 仍然生效；新增单测优先用 fake 服务注入 `_panel_services`。
- 下一阶段按域迁移：TV/媒体/语音路由中剩余的 `_P` 访问，以及启动器按进程监督、
  输入/遥控、显示/音频、应用生命周期拆分。
- 启动器第一刀（进程监督）：`app/server/fnos_tv_launcher_processes.py` 承接用户单元
  查询、原生应用窗口/进程收尸、孤儿 mpv 清理、`unclutter` 光标控制与 `/proc` 工具；
  模块只依赖标准库，不读取启动器全局变量。`side_unit_name(port, local_backends)` 的
  后端表由 `fnos-tv-launcher.py` 显式传入，启动器保留同名包装函数兼容现有调用。
  部署时与启动器一起复制到 `/usr/local/bin/fnos_tv_launcher_processes.py`，并登记到
  `SHIP_PATHS` 卸载清单；`tools/build_fpk.sh` 的 `py_compile` 与关键文件清单同步。
- 启动器第二刀（显示辅助）：`app/server/fnos_tv_launcher_display.py` 承接息屏配置
  读取、X 空闲探测（XScreensaver）、DRM dpms/输出状态、xrandr 输出解析与点亮、
  cage 息屏控制以及 `tv_display` 显示模式封装；启动器顶部显式导入并保留原函数名
  供 Mixin 与既有测试 monkeypatch。该模块与进程监督模块同样随启动器部署、登记
  `SHIP_PATHS` 并进入打包必检清单。
- 启动器第三刀（音频辅助）：`app/server/fnos_tv_launcher_audio.py` 承接 PulseAudio
  健康检查与重启、`pactl list cards/sinks` 解析、ELD/插孔判定、声卡 profile 选择、
  sink 重建、手动输出配置读取及默认输出自动选择；依赖 `fntv_contracts.state`
  与进程模块 `_tool`，不读取启动器全局变量。启动器显式导入原函数名供 Mixin 与
  既有测试使用，模块随启动器部署、登记 `SHIP_PATHS` 并进入打包必检清单。
- 启动器第四刀（输入/遥控）：`app/server/fnos_tv_launcher_input.py` 承接按键语义
  `Action`、首页/列表/网页三态路由表 `route_key`、返回/OK 页面探针脚本、
  `same_app_origin` 与表单字段切换脚本；只依赖 PyQt6.QtCore 键值常量和标准库，
  不读取启动器全局。启动器显式导入原符号，Mixin 只保留 Qt 事件生命周期与执行。
  模块随启动器部署、登记 `SHIP_PATHS` 并进入打包必检清单。
- 启动器第五刀（应用可用性与启动校验）：`app/server/fnos_tv_launcher_apps.py`
  承接磁贴可用性判断（NAS 应用安装目录、第三方入口端口归属缓存、本地代理上游
  依赖）、清单过滤与去重，以及原生入口 argv 白名单校验。检查函数、端口归属缓存
  和路径规则都通过显式参数接收，默认值服务生产、测试直接注入；模块只依赖标准库
  与 `fntv_contracts`，不读取启动器全局。启动器显式导入 `filter_available` 与
  `_native_argv`。模块随启动器部署、登记 `SHIP_PATHS` 并进入打包必检清单。

## 装配方式

`panel.py` 末尾按顺序加载这些部分（路由 mixin 必须在 `panel_routes` 之前加载），并给每个模块注入 `_P`：

```python
_mod._P = _PANEL_PROXY          # 读 panel.py 当前 globals 的代理
globals()[name] = getattr(_part, name)
```

- 尚未迁移的拆出函数里，跨文件引用写成 `_P.name`；`_P` 在调用时读 `panel.py` 的 globals，
  所以测试对 `panel.name` 的 monkeypatch 仍然生效，不需要改测试的注入方式。
- 每个部分用独立的模块名加载（带 pid/对象 id），测试用 `importlib` 多次加载
  `panel.py` 时各实例互不串台。
- 移动函数时不要新增模块级依赖；需要的常量/函数继续经 `_P` 取，避免形成循环导入。
- `panel_routes.py` 的 `Handler` 继承四个路由 mixin，`GET_ROUTES` / `POST_ROUTES` /
  `POST_RAW_ROUTES` 显式列路径到处理函数的映射；二进制接口（语音、插件包）仍先于
  `self._body()` 分发。新增接口要在 `fntv_contracts/api.py` 登记并进对应路由表。
- 新增模块必须同时加进 `panel.py` 的装配元组（`_PARTS`）；`tools/build_fpk.sh` 以
  `app/server/panel_*.py` 通配做 `py_compile`，若在 `app.tgz` 关键文件清单里单独点名，也要同步。

## CI

`.github/workflows/tests.yml` 在 `python:3.11-bookworm` 容器里以 root 跑：

```bash
bash tests/ci/run_unit_tests.sh
```

脚本会现铺 `/tmp/fntv-ci` 下的假 `TRIM_PKGETC/PKGVAR/APPDEST`、假 `/var/apps`，
并创建 `/vol1`、`/vol2`，不读写真实 NAS 配置。
