# 启动器结构（fnos-tv-launcher.py）

启动器仍按**单文件**部署：`panel_display.py` 把 `app/server/fnos-tv-launcher.py` 拷到
`/usr/local/bin/fnos-tv-launcher`，会话运行期不依赖应用目录。因此业务拆分先在同文件内
做，不改部署清单，也不新增伴随模块。

## MainWindow 的 Mixin 划分

`MainWindow` 继承 8 个纯 Python Mixin 后再继承 `QMainWindow`；Mixin 不定义 `__init__`、
不继承 QObject，信号 `_boot_login_failed` / `_plugin_evt` 留在 `MainWindow` 上。

| Mixin | 职责 |
| --- | --- |
| `HomeMixin` | 首页/列表页布局、磁贴与占位、插件宿主事件、桌宠、首页焦点移动 |
| `InputMixin` | `eventFilter`/`_handle_key` 按键入口、直播/相册/网页分支、长按与导航 |
| `NativeAppMixin` | 原生应用启动/退出、幕布、后端探测与返回栈 |
| `ScreenVolumeMixin` | 屏幕休眠判定与唤醒、音量 OSD 与热键 |
| `WebRuntimeMixin` | 页面创建/重建、cookie 镜像、缩放/焦点/虚拟键盘、配置热更新 |
| `VoiceControlMixin` | 语音识别/唤醒/朗读、AI 问答、音乐联动、控制口 `_ctl_apply` |
| `SessionLoginMixin` | 启动 splash、服务器登录、相册 cookie 预登录 |
| `RepaintConfMixin` | 配置文件监听、整窗重绘与首页重建 |

## 入口方法

- `__init__` 只保留基础属性，按顺序调用 `_init_shell` → `_init_web_engine` →
  `_init_overlays` → `_init_voice_and_ctl` → `_init_input_state` →
  `_init_app_hooks_and_timers`。
- `_handle_key` 只做按键入口、唤醒、防重入、自动重复与通用路由；KeyRelease、
  直播页、相册页、网页输入框字段导航、OK 探针、方向键探针拆成
  `_handle_*` 辅助方法（屏幕唤醒判断必须留在 `_handle_key` 本体）。
- `_ctl_apply` 用 `_CTL_ACTION_GROUPS` 动作表分发到
  `_ctl_actions_{state,voice,media,ui}`；重复且不可达的旧 `voice_text` / `speak`
  分支已删除。

结构约束由 `tests/test_launcher_mixins.py` 钉住。
