# fnos TV 桌面测试套件（统一测试树）

被测单元：`app/server/fnos-tv-launcher.py`（电视桌面的全部按键/键盘/页面切换逻辑）。
入口：`./tests/run.sh [l0|unit|e2e|fuzz|all]`。

## 统一后的目录结构

所有测试、夹具和运行脚本都只保留在 `tests/` 一个根下，不再有第二个 `test/`：

| 路径 | 内容 |
| --- | --- |
| `tests/test_*.py` | 面板、契约、安全、依赖治理、插件等单元测试 |
| `tests/tv/unit/` | 启动器/电视端/原生应用单元测试（离屏 + pytest） |
| `tests/tv/e2e/` | 启动器端到端测试（Xvfb + openbox + 真实 X 按键） |
| `tests/tv/l0/` | 启动器 L0 静态检查（含一方模块架构门控） |
| `tests/fixtures/fpk-fixture/` | 从文件管理器直装 FPK 的联调测试包夹具 |
| `tests/run.sh` | 统一测试入口（l0 / unit / e2e / fuzz / all） |
| `tests/ci/run_unit_tests.sh` | CI/干净容器单元测试入口（默认跳过 e2e） |

默认的 `unit` 集合会跑 `tests/` 根目录和 `tests/tv/unit/`，但**不会**收集 `tests/tv/e2e/`；e2e 必须显式跑 `./tests/run.sh e2e`。

## 为什么这样分层

| 层 | 目录 | 跑法 | 时间 | 能证明什么 |
| --- | --- | --- | --- | --- |
| L0 静态 | `tests/tv/l0/check_static.sh` | grep/编译 + AST 架构检查 | <30s | 路由/版本/URL 白名单未退化；新模块显式依赖，旧隐式耦合只减不增 |
| L1 单元 | `tests/tv/unit/` | 离屏 + pytest | ~2s | 按键路由表逐格正确、键盘状态机边界、配置解析与网关探测 |
| L2 端到端 | `tests/tv/e2e/` | Xvfb + openbox + xdotool | ~3min | 真实 X 按键 → Qt → Chromium 全链路：崩溃、焦点、键盘、滚动 |
| L3 真机 | 人工 | 切 tv 会话 | ~10min | Windows/驱动/电视 HDMI 层：开机首帧、遥控器实际键值 |

L0/L1 每次改代码都跑；L2 提交前跑；L3 发版前跑。

架构门控单独运行：`python3 tools/check_architecture.py`。它扫描一方 Python AST，不导入业务模块、
不需要 Qt 或 NAS。新模块必须在根目录 `architecture.json` 登记公共职责、显式依赖和隔离测试；
`tests/tv/unit/test_architecture_gates.py` 用临时仓库验证未登记模块、组合根反向依赖、`_P`、
私有接口、动态加载、依赖环及存量增长都会失败。完整规则见 `docs/architecture-gates-report.md`。

## 为什么 e2e 必须用 Xvfb + openbox + xdotool

| 省事的做法 | 为什么不行 |
| --- | --- |
| 直接调 `keyPressEvent()` | 绕过 QShortcut 与 Chromium 抢键。1.5.31 的递归、1.5.40 的 NameError 都是这么漏掉的 |
| 用 `QTest.keyClick()` | 同样是应用内合成事件，测不到 X → Qt 的键值映射（真机遥控器走的是这条） |
| 只截图比对 | 截图证明"画面变了"，证明不了"键盘还开着但已回主页"这类不可用状态。所以启动器在 `FNOS_TV_TEST=1` 时开 `127.0.0.1:9334/state`（默认关闭、只回环），把 page/kbd/focus/url/滚动位置变成可断言的事实 |
| 不加窗口管理器 | 没有 WM 时 `showFullScreen()` 只发 `_NET_WM_STATE_FULLSCREEN` 给 WM，没人处理，窗口停在 sizeHint（实测 302x315），和真机形态完全不同 |

## 用例与用户四类问题的对应

| 用户问题 | 用例 |
| --- | --- |
| 上下左右在主页/列表页/应用内能不能随意按 | `test_smoke.py::A02/A04`、`test_home_list.py` 全部、`test_fuzz.py::test_random_200_steps_keeps_invariants` |
| 按出去了能不能按回来 | `test_home_list.py::test_list_up_at_top_returns_home`、`test_smoke.py::A05/A07/A09`、`test_fuzz.py` 收敛性断言（连按 Esc 必须回主页且收键盘） |
| 会不会把桌面按崩 | 每条用例后 `assert_alive()` + `assert_no_traceback()`；`test_app.py::test_enter_exit_loop_no_leak` 查内存与进程；`test_fuzz.py::test_key_mash_while_keyboard_open` 80 步乱按 |
| 虚拟键盘能否唤出/输入/收起/崩溃 | `test_kbd.py` 全套（弹出、字符、退格、模式、密码框焦点、边界、收起后值保留） |
| 全局键与应用内键竞争 | `test_route_contract.py`（一次按键只被处理一次、F11/Esc 必须进事件过滤器、应用页方向键动作必须是 `PASS`） |
| 常规遥控器按键是否都有映射 | `unit/test_route_table.py`（路由表逐格）+ `test_app.py::test_direction_keys_reach_page/scroll_natively`（键真的到达 DOM 且能滚动） |
| （补充）配置写坏/条目过多/为空 | `unit/test_conf.py`、`e2e/test_conf_edge.py`（0 项、20 项、危险 scheme） |

## 关键判据（不是"看起来对"）

- **焦点存在**：`/state` 的 `focus` 非空，且截图里能数到 `#4aa3ff` 描边像素（`assert_focus_visible`）。
- **不黑屏**：截图平均亮度阈值（`assert_not_black`）。
- **原生滚动**：`window.scrollY > 0` —— 伪造 `KeyboardEvent` 不会产生默认动作，滚不动。
- **按键到达 DOM**：测试页把自己的 `e.key` 写进 `document.title`，从 `/state` 的 `web.title` 读。
- **一次按键一次处理**：`/state` 的 `counters` 增量必须等于 1（>1 = 事件重复投递，=0 = 被 QShortcut 之类提前吃掉）。
- **收敛性**：任意随机序列后，连按 Esc ≤12 次必须回到主页且 `kbd=false`。

## 隔离与安全

- 独立 X 显示（`/tmp/.X<n>-lock` 探测空闲号）+ 独立 `HOME` + 独立随机端口，绝不碰 `:0` 上的真实桌面会话。
- 应用清单通过 `FNOS_TV_CONF` 指向临时文件，不改 `/var/apps/fnos-desktop/etc/tv_apps.json`。
- 状态口只在 `FNOS_TV_TEST=1` 时监听，且只绑 `127.0.0.1`。

## 已知未覆盖（如实列出）

1. 真机 HDMI 首帧时序、电视 EDID 导致的模式切换、不同遥控器的键值差异 —— 只能 L3 人工验收。
2. 飞牛影视/相册的深度遥控器适配（列表焦点、播放器控件）—— 应用内部是鼠标导向 UI，当前只做到原生滚动 + 登录表单方向键导航。
3. Widevine DRM 片源 —— Debian QtWebEngine 无该组件，属已知限制。
4. 音频输出设备热插拔（`tv_apps.json` 之外的声音修正）—— 由 `fnos-desktop-audio-fix.sh` 负责，另行验证。
