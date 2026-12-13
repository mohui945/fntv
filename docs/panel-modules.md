# 面板模块拆分（2.7.92 之后的维护改造）

`app/server/panel.py` 原来是 1.36 万行的单文件：HTTP 路由、安装流程、音频、显示/会话、
语音模型、前端页面全挤在一起。本次改造把面板按职责拆成 7 个文件，`panel.py` 只保留配置、
状态、通用 helper、CLI 和装配逻辑。

| 文件 | 职责 | 主要内容 |
| --- | --- | --- |
| `panel.py` | 粘合层 | 路径/配置读写、默认值、状态文件、通用 `run/log/atomic_write`、CLI、装配 |
| `panel_routes.py` | 路由 | `Handler`、接口权限/路径常量、首页布局、插件管理 API、TLS/Unix HTTP server |
| `panel_install.py` | 安装 | apt/dpkg、离线包、会话依赖、旧组件清理、`install_now`、升级/卸载收尾 |
| `panel_audio.py` | 音频 | 麦克风增益、声卡/用户组检查、音频状态、电视音量、息屏计时 |
| `panel_display.py` | 显示 | GPU/Xorg、xrandr、lightdm/自动登录、plymouth 启动画面、桌面启停、硬件驱动 |
| `panel_voice.py` | 语音 | 语音配置、Vosk/SenseVoice 模型下载/校验/切换、语音补丁 |
| `panel_static.py` | 前端静态 | 面板 `PAGE`、登录页、强制改密页、页面前缀注入与渲染 |

## 装配方式

`panel.py` 末尾按顺序加载这 6 个部分，并给每个模块注入 `_P`：

```python
_mod._P = _PANEL_PROXY          # 读 panel.py 当前 globals 的代理
globals()[name] = getattr(_part, name)
```

- 拆出去的函数里，跨文件引用写成 `_P.name`；`_P` 在调用时读 `panel.py` 的 globals，
  所以测试对 `panel.name` 的 monkeypatch 仍然生效，不需要改测试的注入方式。
- 每个部分用独立的模块名加载（带 pid/对象 id），测试用 `importlib` 多次加载
  `panel.py` 时各实例互不串台。
- 移动函数时不要新增模块级依赖；需要的常量/函数继续经 `_P` 取，避免形成循环导入。
- 新增模块必须同时加进 `panel.py` 的装配元组、`tools/build_fpk.sh` 的
  `py_compile` 与 `app.tgz` 关键文件清单。

## CI

`.github/workflows/tests.yml` 在 `python:3.11-bookworm` 容器里以 root 跑：

```bash
bash tests/ci/run_unit_tests.sh
```

脚本会现铺 `/tmp/fntv-ci` 下的假 `TRIM_PKGETC/PKGVAR/APPDEST`、假 `/var/apps`，
并创建 `/vol1`、`/vol2`，不读写真实 NAS 配置。
