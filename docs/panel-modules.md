# 面板模块拆分（2.7.92 之后的维护改造）

`app/server/panel.py` 原来是 1.36 万行的单文件：HTTP 路由、安装流程、音频、显示/会话、
语音模型、前端页面全挤在一起。面板按职责拆成 13 个文件（2.7.114 又把路由按业务域拆成
4 个 mixin），`panel.py` 只保留配置、状态、通用 helper、CLI 和装配逻辑。

| 文件 | 职责 | 主要内容 |
| --- | --- | --- |
| `panel.py` | 粘合层 | 路径/配置读写、默认值、状态文件、包用户状态采集、通用 `run/log/atomic_write`、CLI、装配 |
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

## 装配方式

`panel.py` 末尾按顺序加载这些部分（路由 mixin 必须在 `panel_routes` 之前加载），并给每个模块注入 `_P`：

```python
_mod._P = _PANEL_PROXY          # 读 panel.py 当前 globals 的代理
globals()[name] = getattr(_part, name)
```

- 拆出去的函数里，跨文件引用写成 `_P.name`；`_P` 在调用时读 `panel.py` 的 globals，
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
