# 灰度、回滚、监控、告警现状与落地方案

> **历史评估记录（2.7.115–2.7.118）**：本文是 2026-12-17 对旧 root/systemd/lightdm 架构的评估与 P0/P1/P2 落地记录。
> 2.7.144 起已改为包用户模式（`run-as=package`，cage + XWayland），不再安装 `fnos-tv-monitor.timer`、`fntv-privd`，
> 也不再以 `systemd_ok` / `lightdm_active` 判断桌面。文中相关字段、脚本与 systemd 单元均为历史记录；
> 当前路径、回滚与验收以 `docs/maintenance-log.md`、`docs/rollback-runbook.md` 和源码为准。

- 评估对象：`fnos-desktop`（源码 `/vol2/1000/fnos-tv-desktop`，分支 `slim`，HEAD `e1ba14d`，版本 **2.7.115**）
- 评估日期：2026-12-17
- 范围：fpk 发布与升级、运行态监控、故障告警与回滚；不包含硬件驱动回滚本身的实现细节（仓库已有独立机制）。

## 一、结论摘要

当前项目已经具备“**手工分阶段验证 + 配置备份 + 进程级自愈 + 面板被动状态页**”的雏形，但还没有形成完整的灰度、回滚、监控、告警闭环：

| 维度 | 已有能力 | 主要缺口 | 当前成熟度 |
|---|---|---|---|
| 灰度发布 | 单测、`tools/build_fpk.sh`、`manifest` 版本号、kankan 测试机 Web UI 应用中心手工安装验证 | 无发布环/灰度分组、无自动晋级与暂停门禁、无功能开关、无发布后自动冒烟；CI 只监听 `main`，当前开发分支 `slim` 依赖本地测试 | 手工灰度 |
| 回滚 | 升级前备份 `desktop.conf`、旧版 `tv_apps.json` 兼容备份、卸载保留配置、驱动子系统独立回滚 | 无整包快照/一键回滚旧 fpk、无自动回滚触发条件、无升级前完整状态采集、回滚后校验未脚本化 | 局部可回滚 |
| 监控 | `/api/status` 综合状态、启动器控制口 `state`、systemd 服务状态与自愈、安装状态与日志、依赖自检 | 状态只在面板打开时被动刷新，无历史留存、无本地主动探活、无统一指标与趋势 | 被动可观测 |
| 告警 | 面板顶部提示、安装/启动日志、systemd 重启、语音服务熔断 | 无主动通知通道、无告警分级/去重/恢复通知、无升级维护窗口抑制 | 仅本地提示 |

**总体判断**：现阶段最值得先做的是“**升级前可回滚快照 + 本地主动探活 + 分级告警**”，投入小、收益直接；自动灰度分组和自动回滚依赖 fnOS 应用中心的发布能力，短期内更适合做成明确的发布环和人工门禁，而不是引入复杂外部平台。

---

## 二、灰度发布

### 2.1 现状事实

1. **构建与版本**
   - `tools/build_fpk.sh` 负责校验 manifest/cmd/JSON、`bash -n`、Python 语法、离线 deb 清单，再打包 `fnos-desktop.fpk`。
   - `manifest` 维护 `version` 与简洁的用户向 `changelog`；当前版本与维护记录见 `docs/maintenance-log.md`。README 区分对外发布线 `v0.0.x` 与内部版本 `2.x`。
   - 打包优先使用 fnOS 开发证书签名；无证书时才 `--nosign`，并提示“仅限本机安装验证，不要发布”。
2. **测试与验证**
   - `.github/workflows/tests.yml` 在 push/PR 到 `main` 时运行 `tests/ci/run_unit_tests.sh`，在干净 Python 3.11 容器里跑全量 pytest。
   - 当前开发分支是 `slim`，默认 push 不触发该 workflow；2.7.114/2.7.115 的验证依靠本地 `pytest`（675 passed）→ `build_fpk.sh` → kankan Web UI 应用中心手工安装 → 真机回归。
   - 过去形成了事实上的两阶段：**laomi 开发/构建 → kankan（100.66.1.13）安装验证**，但步骤靠人工执行，没有脚本化门禁。
3. **应用中心升级机制**
   - `cmd/upgrade_callback` 是升级后的唯一统一入口：幂等执行 `privileged_setup.sh`、`db_setup.sh`、同步 `ensure_tv_session()` / `ensure_tv_apps_conf()`、排队后台安装、`gateway_fix.sh`、udev 规则，以及按 `desktop.conf` 的 `autostart` 恢复开机自启和桌面。
   - 安装/升级不覆盖已有用户配置（`install_callback` 保留既有配置；缺失时才按默认值重建）。
   - fnOS 应用中心没有暴露给本项目的灰度比例、分流或远程开关接口；本项目也没有特征开关/远程配置机制。

### 2.2 缺口

- **发布环未定义**：没有明确的 Ring 0/1/2/3、每环停留时间、观察指标、晋级/打回条件。
- **自动化门禁不足**：`slim` 分支没有自动跑 CI；没有打包后自动安装冒烟脚本；kankan 回归项靠人工记忆。
- **功能级灰度缺失**：所有逻辑随 fpk 一起切换，遇到高风险改动（启动器 Mixin、语音、显示、升级脚本）无法只对部分机器开启或关闭。
- **坏版本止损慢**：升级完成即全量生效；只有在人工打开面板或用户反馈后才发现异常。
- **发布证据分散**：版本、md5、安装日志、验证截图、回滚包没有形成一份可追溯的发布记录。

### 2.3 建议方案

#### 发布环（成本低，先落地）

| 阶段 | 范围 | 停留/准入 | 晋级条件 | 失败动作 |
|---|---|---|---|---|
| R0 本地/CI | 开发机 + 干净容器 | 每次提交 | `pytest tests` 全绿；`build_fpk.sh` 成功并记录 md5 | 阻断打包 |
| R1 测试机 | kankan（100.66.1.13） | 至少一次完整回归；涉及升级脚本时保留至少 1 个升级场景 | 应用中心安装成功；`/api/status` 正常；`fnos-tv-launcher` 与 `panel.py` 进程正常；首页/遥控/语音/音频/播放关键项通过；无新增错误日志 | 停止晋级，执行回滚 |
| R2 小范围 | laomi 或 1–2 台志愿者设备 | 24 小时或至少一轮重启 + 升级 | 无 P0/P1 告警；重启、待机、唤醒、升级回环正常 | 回退版本并记录问题 |
| R3 公开 | GitHub Release / 外部用户 | R2 稳定后 | 发布说明、校验值、已知问题、回滚方式齐全 | 撤回 Release / 标记已知问题并给出回滚包 |

#### 功能开关（只对高风险项）

- 不引入通用远程配置服务，优先复用 `${TRIM_PKGETC}/desktop.conf` 增加少量布尔项，例如：
  - 新启动器结构/新首页行为默认开启，可在面板高级设置临时关闭；
  - 语音唤醒、AI、插件宿主分别保留独立开关；
  - 升级回调中的非关键步骤失败不阻断主流程，但必须写状态供告警。
- 开关默认值必须向后兼容，读取失败按“关闭新行为/保持旧行为”处理，避免配置损坏导致桌面不可用。

#### 发布前检查清单（建议脚本化）

新增 `tools/release_check.sh` 或在 `build_fpk.sh` 末尾输出：
1. `manifest` 版本、changelog、git commit、构建时间；
2. `fnos-desktop.fpk` 大小与 md5；
3. 全量 `pytest` 结果；
4. 关键文件清单与 md5（`panel.py`、`fnos-tv-launcher.py`、`cmd/*`）；
5. 保留上一版 fpk 到发布归档目录，供回滚使用；
6. 生成一份 `release-<version>.txt` 发布记录。

#### 建议门禁（R1/R2 退出标准）

- 安装/升级：应用中心显示安装成功，`manifest` 版本匹配，`/api/status` 返回 `systemd_ok=true`、`lightdm_active=true`、`de_layout` 相关字段正常、`sessions` 至少 1 条。
- 启动器：控制口 `/tmp/fnos-tv-ctl-<uid>` 的 `{"t":"state"}` 可返回，`page` 可读，无持续 `busy_voice` 卡死；`fnos-tv-launcher` 无反复重启。
- 依赖：`python3 panel.py deps --json --strict` 退出码 0。
- 业务：首页 3 个默认应用磁贴存在；遥控方向/OK/返回可用；打开相册/直播/影视TV 不黑屏；遥控语音和唤醒词至少各验证一次；音频输出有设备。
- 配置：`tv_apps.json` 的 `home`/`apps` 未被意外改写，用户新增应用仍保留。
- 日志：`install.log` 无升级错误；无新的 X/session 致命报错。

---

## 三、回滚

### 3.1 现状事实

1. **已有备份/恢复点**
   - `cmd/upgrade_init`：升级前把 `${TRIM_PKGETC}/desktop.conf` 备份到 `${TRIM_PKGVAR}/desktop.conf.bak`（幂等）。
   - `panel.py`：旧版 `tv_apps.json` 迁移时备份为 `tv_apps.json.v1.bak`；`install_callback` 保留此前配置，不向导覆盖。
   - `cmd/uninstall_init`：保留桌面模式只关闭开机自启并后台还原 Plymouth；彻底卸载模式固化包列表生成 purge runner，同时还原启动画面。它们提供“配置/启动画面备份与恢复”的参考做法。
2. **硬件驱动子系统的回滚**
   - `panel_install.py` 与 `panel_routes_system.py` 的 `/api/hw` 支持 `check`、`install`、`rollback`；回滚要求 `confirm`，使用本地备份的上一份正常驱动覆盖 `/usr/lib/.../dri` 下文件；`panel_static.py` 有“回滚到上一个正常驱动”按钮。
   - 该能力仅覆盖视频/音频驱动，不覆盖 fpk 整包。
3. **升级过程本身**
   - `cmd/upgrade_callback` 是幂等的，但失败只写 `${TRIM_PKGVAR}/install.log`，不会自动恢复旧 fpk、旧 `/usr/local/bin` 文件、旧 systemd 单元或旧数据；依赖应用中心或人工重装旧包。
   - 若应用中心升级到新版本后后台安装线程失败/面板被重启，部分新集成步骤可能没跑完，需要靠日志和人工补装定位。
4. **无全局自动回滚**
   - 仓库没有“升级前保存整包与全量状态”“升级后健康检查失败自动装回旧包”的实现，也没有针对 fpk 回滚的自动化测试。

### 3.2 升级影响面与回滚风险

| 影响面 | 是否已自动备份 | 回滚方式 | 风险 |
|---|---|---|---|
| 用户配置 `desktop.conf` | 是（`desktop.conf.bak`） | 覆盖恢复后重跑 `apply` | 低 |
| 应用清单 `tv_apps.json` | 部分（`.v1.bak`） | 从备份恢复 | 低 |
| fpk 程序文件与 `/usr/local/bin/*` | 否 | 重装旧版 fpk 或从旧包提取 | 中；旧版可能与新配置不兼容 |
| systemd 单元 / `/etc/udev` / gateway 入口 | 否 | 旧版 `upgrade_callback` 幂等重跑 | 中；降级后旧单元文件可能残留 |
| 系统依赖包 / 驱动文件 | 否（驱动有独立备份） | 驱动用 `/api/hw rollback`；系统包需人工 | 高；apt 升级/卸载通常不可自动逆 |
| 运行数据 `/var/lib/fnos-tv`、插件数据、日志 | 否 | 不回滚或按文件恢复 | 中；数据格式需向后兼容 |
| 桌面会话与轻量后端 | 否（脚本可重建） | 重跑 `ensure_tv_session` / `panel.py desktop start` | 低 |

**结论**：最危险的不是配置文件，而是“**升级失败后没有旧 fpk 可用、或旧版本读不懂新版本写下的配置/数据库/插件数据**”。因此回滚方案必须同时覆盖“包回滚 + 配置兼容 + 验证恢复”。

### 3.3 建议方案

#### 升级前快照（P0）

在 `cmd/upgrade_init` 末尾调用面板/独立脚本，保存到 `${TRIM_PKGVAR}/rollback/<from_version>/`：

- 当前 fpk 版本、manifest 内容、旧包路径或旧包归档位置（若应用中心未保留则从发布归档取）；
- `desktop.conf`、`tv_apps.json`、gateway/entry 数据库行、`/etc/systemd/user` 下本应用单元文件；
- 关键 `/usr/local/bin/fnos-*` 文件清单与 md5；
- 已安装系统包基线（至少本应用声明依赖）；
- 生成 `snapshot.json`（时间戳、版本、文件清单、校验值）。

约束：只保留最近 2 个版本；快照写入失败必须在 `install.log` 留下明确错误，并让面板状态暴露“缺少回滚快照”。

#### 回滚入口与步骤

优先做成面板按钮 + 命令行共用同一实现（需二次确认，遵循应用中心安装规则）：

1. 判定回滚：R1/R2 出现 P0 故障，或关键路径 >15 分钟未恢复；先停止桌面/语音等会话服务，避免写入新数据。
2. 选包：使用快照对应的旧签名 fpk；在 Web UI 应用中心手动安装旧版（与现有测试安装流程一致，避免绕过应用中心），确认版本号下降。
3. 恢复配置：默认只恢复 `desktop.conf` 与必要入口配置，保留用户清单中的新增应用；若新版本变更过配置结构，用旧版本兼容字段集覆盖并记录差异。
4. 修复系统集成：执行旧版 `upgrade_callback` 或调用 `panel.py apply`、`ensure_tv_session`、`ensure_tv_apps_conf`、`gateway_fix`、`panel.py desktop start`。
5. 校验：版本、进程、`/api/status`、控制口 `state`、首页磁贴、关键应用、语音/音频、日志。
6. 若回滚失败：保留现场（日志、状态快照、数据库行），按“最终人工回退”清单处理，不在原机器上反复试装。

#### 兼容性与不可逆变更控制

- 数据/配置只做**向后兼容的增量字段**；新版本写出的字段旧版本读到时忽略而不是报错。
- 涉及不可逆步骤（purge、系统包大版本升级、数据库破坏性迁移、插件存储格式变化）必须在升级日志中标注，并单独提供前置备份。
- 为 `upgrade_callback` 的每一步输出结构化结果（步骤名、ok/fail、耗时），失败不吞掉；这样回滚时可以知道停在哪一步。
- 设定目标：本地回滚验证时间 ≤10 分钟；用户配置丢失为 0；旧 fpk 至少可追溯最近 2 个版本。

---

## 四、监控

### 4.1 现状事实

1. **面板状态接口**
   - `GET /api/status` → `collect_status()` 返回丰富状态：`systemd_ok`、`lightdm_active/enabled/state`、`sessions`、`running_de`、`de_mismatch`、`de_ready`、`tv_launcher_ready`、`audio_ready/audio_sinks`、`deps` 摘要、`install` 状态、`ops`、`hw/hw_last`、`log` 最近 30 行、`login_diag` 等。
   - 面板页面轮询 `/api/status`，断线时提示“面板正在重启”，恢复后自动更新；但它只在浏览器页面打开时工作。
   - 另有 `/api/entry-diag`（两库入口行 + 最近 8 条含“入口”的日志）与 `/api/login-diag`（图形登录诊断）。
2. **启动器控制口**
   - 本机 socket `/tmp/fnos-tv-ctl-<uid>`（当前桌面用户为 `/tmp/fnos-tv-ctl-1000`，权限 0600），支持 JSON 查询 `{"t":"state"}`，返回 `page`、`native`、`busy_voice`、`wake`、`asr` 等状态；另有 voice/home/speak/volume/audio_apply/open/pet_state/plugin_state 等动作。
   - 控制口目前主要用于手机遥控与排障，没有接入集中监控。
3. **日志与轮转**
   - 安装/面板日志：`${TRIM_PKGVAR}/install.log`（`_rotate_if_big` 默认 2MB、保留 2 份）、`install.stdout`（16MB、保留 1 份）。
   - 特权服务：`/var/lib/fnos-tv/logs/privileged.log`（root）；插件日志 `/var/lib/fnos-tv/plugin-logs/`。
   - 语音：`/tmp/fnos-tv-wake.out`、`/tmp/fnos-tv-asr.out`，同时写 journal。
   - 会话日志：`~/.xsession-errors`、journal；`libmpv`/会话 watchdog 的退出原因会写入其中。
4. **进程自愈**
   - `fnos-desktop-panel.service`：`Restart=on-failure RestartSec=3`。
   - `fntv-privd.service`：root 常驻，`Restart=on-failure RestartSec=3`。
   - `fntv-remote.service`：`Restart=always RestartSec=3`。
   - `fntv-side@.service`（live/album/guangya/files）：`Restart=on-failure RestartSec=2`。
   - `fntv-voice@.service`（wake/asr）：`StartLimitIntervalSec=120`、`StartLimitBurst=5` 熔断，`Restart=on-failure RestartSec=5`。
   - 会话脚本 `TV_SESSION_BODY`：`fnos-tv-launcher` 退出后 3 秒重启；仅当 `xset q` 失败（X 不可用）才停止；openbox 退出时清理启动器并停止 `fntv-session.target`；picom 按 glx→xrender→xcompmgr 降级。
5. **依赖自检**
   - `panel.py deps [--json] [--strict]` 检查硬/软依赖，缺硬依赖返回退出码 1；`/api/status` 的 `deps` 摘要只做 `which/exists/find_spec` 级快检。
   - 面板“环境状态/驱动状态”展示运行时依赖与驱动体检缓存。

### 4.2 缺口

- **主动探活缺失**：面板不打开时没人持续检查；launcher 进程在重启循环中、X 会话丢失、语音服务熔断等只能等用户发现。
- **无指标留存**：`/api/status` 是瞬时快照，重启后不保留；无法回答“凌晨是否重启过”“语音失败率是否上升”。
- **关键业务事件未计数**：launcher 重启次数、安装失败次数、语音识别失败/超时、播放器崩溃、音频设备切换失败、插件宿主异常等没有累计指标。
- **日志分散**：install.log、journal、xsession-errors、privileged.log、/tmp 语音日志分别查看；日志轮转覆盖不全（例如 `/var/lib/fnos-tv` 下的部分日志与 `/tmp` 文件需确认上限）。
- **无外部可观测出口**：没有 `/metrics`、状态 JSONL、健康检查接口给宿主/外部监控使用。

### 4.3 建议方案

#### 三层监控

1. **L1 本地黑盒探活（P0，先做）**
   - 由 systemd timer 或轻量守护脚本每 30–60 秒执行：
     - 面板 HTTP 探活：`GET http://127.0.0.1:18620/api/status`（或按登录态/本机接口方式），超时 3–5 秒；
     - 会话/进程：lightdm 活跃、`fnos-tv-launcher` 进程数 ≥1、`panel.py serve` 存活；
     - 控制口：socket 存在且 `state` 请求 2 秒内返回；
     - 依赖：`panel.py deps --strict`（可降频到 5–10 分钟一次）；
     - 同步更新一份本机状态文件，供面板或告警读取。
   - 探活本身必须无副作用、超时短、不能因为 X 未启动而刷屏。

2. **L2 状态快照与轻量指标（P1）**
   - 每隔 30–60 秒把 `collect_status()` 的关键字段写入 `/var/lib/fnos-tv/monitor/status.jsonl`（滚动保留 7 天或 20–50MB），字段建议：
     - `ts`、`version`、`systemd_ok`、`lightdm_state`、`sessions_count`、`launcher_ready`、`de_ready`、`audio_ready`、`deps_hard_missing`；
     - `launcher_restarts_total`（会话 watchdog 每次重启追加事件或计数）、`voice_wake_active`/`voice_asr_active`、`busy_voice_stuck_sec`；
     - `install_state`、`install_error`、`hw_state`、`disk_free_pct`、`log_dir_bytes`；
     - `ctl_page`、`ctl_native`。
   - 面板增加“历史/趋势”可只读最近事件，不必第一版做图表。

3. **L3 结构化日志与通知（P2）**
   - 统一日志前缀（如 `[fntv][component][level]`），让外部日志采集可按关键词告警；
   - 关键事件写 journal + 本地事件文件：`upgrade_start/success/fail`、`rollback_start/success/fail`、`launcher_restart`、`session_lost`、`wake_fuse`、`gateway_fix_fail`、`plugin_host_error`；
   - 确认日志总占用上限，避免 `/tmp` 与 `/var/lib/fnos-tv` 无上限增长；`install.log` 的 2MB×2 已可保留。

#### 建议指标与阈值（初始基线）

| 指标 | 正常 | 告警阈值 |
|---|---|---|
| 面板 `/api/status` 连续失败 | ≤1 次 | ≥3 次且持续 ≥90 秒 |
| `fnos-tv-launcher` 存活 | ≥1 | 60 秒内无进程（排除用户主动停止桌面） |
| launcher 重启 | 偶发 1 次 | 10 分钟内 ≥3 次或重启后仍无法进入首页 |
| `lightdm_active` | true | false 且非“桌面已关闭”操作/升级维护窗口 |
| 控制口 `state` 响应 | <200ms | >2 秒或无响应 |
| 硬依赖缺失 | 0 | ≥1 项（`deps --strict` rc≠0） |
| `install.state` | idle/done | failed 持续 ≥5 分钟或 running 无进度 ≥15 分钟 |
| 语音 wake/asr | active | 熔断（`failed` 且短时间 5 次重启）或持续不可用 ≥5 分钟 |
| 音频输出 | ≥1 sink | 无 sink 且非已知无音频设备机器 |
| 日志/磁盘 | 余量 >20% | 余量 <10% 或日志目录异常增长 |

---

## 五、告警

### 5.1 现状事实

- 仓库中未发现集中告警/通知实现（无 webhook、邮件、短信、即时通讯推送、Prometheus Alertmanager 等）。
- 现有“告警”主要是本地可见性：
  - 面板顶部提示（`systemd_ok=false`、`stop_issue`、桌面未装齐、启动器未部署、依赖/配置问题等）；
  - 安装日志中的警告与失败记录（如 `upgrade_callback` 特权分离/网关改写失败只记 `install.log`）；
  - `install.log` 中“修不了就记录日志并让面板告警”的说明；
  - systemd 自动重启与语音服务熔断；
  - 面板“日志”尾部与 `entry-diag` / `login-diag` 诊断文本；
  - 语音服务熔断后由启动器 `_svc_state` / 面板状态展示，未主动通知用户。

### 5.2 建议方案

#### 告警分级

| 级别 | 含义 | 示例 | 处理时限 |
|---|---|---|---|
| P0 紧急 | 电视桌面不可用或不可恢复 | 面板 90 秒不可达；launcher 重启风暴/无法进入首页；图形会话丢失且非维护；安装/升级失败导致桌面起不来 | 立即尝试自愈/回滚，并通知 |
| P1 严重 | 核心功能降级 | 硬依赖缺失；语音 wake/asr 熔断；网关入口修复失败；安装失败；控制口无响应 | 30 分钟内处理 |
| P2 警告 | 非核心功能或风险 | 音频无输出设备；日志/磁盘余量偏低；插件宿主异常；检测到版本漂移/缺少回滚快照 | 当天处理 |
| P3 信息 | 仅记录 | 升级开始/完成、回滚开始/完成、用户主动停桌面 | 无需即时通知 |

#### 通知通道（由近到远）

1. **本地第一出口**：面板顶部统一“当前告警”条 + 本机告警文件 `/var/lib/fnos-tv/monitor/alerts.jsonl`，保证无网络也有记录。
2. **系统日志**：写入 journal（`logger -t fnos-tv-alert`），便于 NAS 日志/远程排查。
3. **可选外部通知**：面板增加“告警 Webhook”配置（默认关闭），支持通用 JSON POST / 企业微信/钉钉/飞书机器人之一，URL 含密钥时面板只显示掩码、不写明文到日志；失败重试有限次数，不能阻塞主流程。
4. 不在代码中硬编码任何外部服务地址或密钥；未配置时只保留本地告警。

#### 告警规则与降噪

- **持续判定**：连续 N 次失败才告警（如面板 3 次 / 90 秒），恢复后发“已恢复”。
- **去重与冷却**：同一规则 10–15 分钟内只通知一次；值变化显著的告警才重新触发。
- **维护窗口**：应用中心升级/卸载/回滚期间写入 `/var/lib/fnos-tv/monitor/maintenance` 标记，抑制“进程退出/重启”类 P1，但保留安装失败 P0/P1。
- **防抖**：launcher 正常升级重启、用户主动“停止桌面”、重启 NAS 不应误报；需区分用户主动状态与异常退出码。
- **可操作**：每条告警必须带版本、主机/用户、触发值、最近 5 条相关日志摘要、建议动作（如“查看 install.log / 执行回滚快照恢复”）。

#### 告警示例

```text
[P0][fnos-desktop] launcher 异常重启风暴
host=kankan version=2.7.115 值=10分钟内4次
最近日志: [fnos-tv-session] launcher 退出（code=134），3 秒后重启
建议: 1) 查看 ~/.xsession-errors 与 journal 2) 使用回滚快照恢复上一版本
```

---

## 六、实施优先级与验收

### P0（建议下一轮直接做，约 1–2 天工作量）

1. **升级前快照脚本**：在 `upgrade_init` 保存版本、配置、清单、单元文件、入口行与校验值；保留最近 2 份。
2. **本地探活脚本/服务**：检查面板 HTTP、会话、launcher 进程与控制口、`deps --strict`；输出 `monitor/status.json` 与 `alerts.jsonl`，支持维护窗口。
3. **回滚操作手册**：把“停桌面 → 应用中心装旧 fpk → 恢复配置 → 重跑集成 → 校验”固化为 runbook（后续做面板按钮）。
4. **`tools/release_check.sh`**：输出发布记录（版本、md5、测试结果、文件清单）并归档上一版 fpk。

验收：
- 模拟升级失败/旧包安装后，10 分钟内能恢复到上一版本且配置不丢；
- 停掉面板或 launcher 后，90 秒内本地告警文件出现 P0/P1 记录，恢复后产生恢复记录；
- 主动停止桌面/升级维护期间不产生误报。

### P1（下一步）

1. 状态历史 `status.jsonl` + 关键事件计数（launcher 重启、语音失败、安装失败）。
2. 面板展示告警条/最近历史，提供可选 Webhook 配置。
3. 发布门禁脚本化：R1 kankan 回归清单 + R2 观察期记录。
4. 把升级回调每一步结构化落盘，失败时面板可见。

### P2（按需）

1. 自动回滚：仅在探活判定 P0 且旧包/快照齐全时触发，且必须默认关闭、可配置确认；优先仍走应用中心安装路径。
2. 多机集中监控/外部指标导出（如 `/metrics` 或 JSONL 汇聚）。
3. 更细的业务指标（播放成功率、语音识别耗时、首页加载时间）。

---

## 七、边界说明

- 本报告仅基于当前仓库源码与 2.7.115 在 kankan 的验证事实，**本轮未修改任何源码或打包产物**。
- fnOS 应用中心是安装/升级/降级的唯一入口，回滚方案不绕过应用中心（与现有 `fnos-app-install` 约束一致）。
- 开发分支 `slim` 与测试机 kankan 的已验证版本是本报告的基线；对外发布线的灰度与回滚还需在 GitHub Release 流程中补齐发布说明、旧包归档与用户回滚指引。
---

## 八、P0 落地记录（2.7.116）

本节为 2026-12-17 按本报告 P0 实施后的实际落地状态，与前文建议路径不一致处以此处为准。

- **升级前快照**：`cmd/ops_snapshot.py` 在 `upgrade_init` 中执行，保存配置（`desktop.conf`、`tv_apps.json`）、systemd 单元、`/usr/local/bin/fnos-*` 哈希、两个入口表只读快照与 manifest 到 `/var/lib/fnos-desktop/rollback/<version>/`（root 0700），只保留最近 2 份；同时把自包含恢复器 `rollback_restore.py` 复制到回滚根目录。
- **恢复器**：`cmd/rollback_restore.py` 支持 `--list`、预演、`--apply`、`--restore-config`、`--restore-units`；校验快照 sha256、白名单路径、覆盖前备份到 `pre-restore-<时间戳>/`，并保留配置原属主/权限。
- **主动探活与告警**：`app/server/panel_ops.py` + `fnos-tv-monitor.service/.timer`（30 秒）执行 `panel.py ops-monitor --once`，检查面板 HTTP、`collect_status()`、systemd、launcher、控制口、硬依赖与安装失败；连续 2 轮失败才告警、恢复发 recovery；输出 `/var/lib/fnos-desktop/monitor/status.json`、`alerts.jsonl`（2MB 轮转）、`monitor_state.json`。维护窗口为 `maintenance.json`（安装/升级写入 30 分钟），只抑制预期重启类规则，`deps_hard` 等仍告警；避免使用 `/var/lib/fnos-tv/monitor` 是为了避免 root 与面板用户混写目录。
- **发布检查**：`tools/release_check.sh` 校验版本、跑全量单测、归档旧 fpk 到 `release-archive/`、重新打包并生成 `release-<version>.txt` 发布记录。
- **操作手册**：`docs/rollback-runbook.md`。
- **测试**：新增 `tests/test_ops_p0.py`（快照/保留/篡改、配置恢复、探活健康/防抖/恢复/维护窗口/硬依赖告警、脚本接线），全量 `pytest -q tests` 684 passed。

未在本轮实施（保留为 P1/P2）：状态历史 `status.jsonl`、关键事件计数、面板告警条、Webhook 外部通知、自动回滚与外部指标导出。

- **kankan 真机验证（2.7.115 → 2.7.116，Web UI 应用中心手动安装）**：安装成功，版本号一致；生成 `/var/lib/fnos-desktop/rollback/2.7.115/`（3 份配置 + 13 个 systemd 单元）；`fnos-tv-monitor.timer` 为 enabled/active，30 秒一轮正常产出 `status.json`（面板/会话/launcher/控制口/硬依赖/安装状态全绿）；手动恢复预演校验通过、配置属主保持 `fnos-desktop:AppUsers`；停面板约 90 秒内 `alerts.jsonl` 出现 `panel_http` P0 告警，重启面板后出现 `recovery`；首页 3 磁贴与 tv_apps 清单未变化，截图已核对。


---

## 九、P1/P2 落地记录（2.7.117）

- **状态历史与计数（P1）**：`panel_ops.py` 每轮新增 `status.jsonl`（20MB 轮转保留 `.1`）记录版本/systemd/lightdm/会话数/launcher/依赖/安装状态/磁盘余量/告警摘要；`monitor_state.json` 累计 `counters`（告警/恢复/launcher 重启/语音失败/安装失败/会话丢失/自动回滚次数）。新增 `session_lost` P0 规则（连续 2 轮），开机自启关闭或存在 `/run/fnos-desktop/desktop-stopped` 时不误报。
- **面板告警条/历史与 Webhook（P1）**：monitor 将脱敏摘要写 `/usr/local/share/fnos-tv/ops_public.json`（0644，避免面板跨权限读 root 0700 目录），`/api/status` 返回 `ops_monitor` 与 `install_steps`；面板首页顶部显示当前告警条/维护窗口，折叠区显示计数、最近告警和安装升级步骤。`desktop.conf` 新增 `ops_webhook_url`（`SECRET_CONF_KEYS` 脱敏、空值保持、单独清除开关），告警/恢复时 JSON POST，失败重试一次且不影响监控主流程，状态只记录成功/错误摘要不记录 URL 明文；URL 校验限定 http/https 且不含空白。
- **结构化升级步骤（P1）**：新增 `cmd/record_step.py`，`install_callback`、`upgrade_init`、`upgrade_callback` 各关键步骤写入 `/usr/local/share/fnos-tv/install_steps.json`（0644，最近 80 条），失败也记录 `ok=false` + 摘要，面板诊断区可见。
- **发布门禁脚本化（P1）**：`tools/release_gate.py` 维护 `release-gates/<version>.json`，提供 `init/mark/observe/show/status`；`docs/kankan-regression-checklist.md` 定义 R1 kankan 回归清单与 R2 24 小时观察期；`tools/release_check.sh` 打包后自动初始化并打印门禁状态。
- **自动回滚（P2，默认关闭）**：`ops_auto_rollback=1` 且 `ops_auto_rollback_confirm=1` 时才生效；探活存在已激活 P0 且该版本未触发过时，调用回滚根目录的 `rollback_restore.py --apply --restore-config --no-daemon-reload` 自动恢复最近一份升级前配置快照，记录 `auto_rollback` 状态与 rollback 事件；旧版 fpk 不自动安装，明确标记 `package_rollback=manual_app_center`，仍走应用中心手动重装。
- **外部指标导出（P2）**：monitor 同目录写 `metrics.prom`（0644）供 Prometheus 文本采集，含版本、失败/告警计数、各规则 active/fails、systemd/lightdm/launcher/音频/依赖状态与磁盘余量；同时保留 `status.jsonl` 作为 JSONL 汇聚源。更细业务指标（播放成功率/语音耗时/首页加载）仍需后续埋点。
- **默认应用（2.7.117）**：默认集合扩为四个（影视TV/直播/相册/音乐TV），`defaults_rev=2`；仅旧三件套默认布局的清单一次性补入音乐TV，用户删除后不重复加；面板保存保留该修订号。
- **测试**：新增 `tests/test_ops_p1.py`（历史/公开摘要/指标/计数/会话规则/Webhook 隔离/步骤落盘/配置脱敏/自动回滚双重开关），默认应用相关测试更新为四项。
- **2.7.118 真机修正**：kankan 安装 2.7.117 后发现两个只在真机暴露的问题并已从源码修复——① `fnos-tv-monitor.service` 有 `ProtectSystem=full`，`/usr/local/share/fnos-tv` 对定时器只读，导致 `ops_public.json`/`metrics.prom` 静默写不进去；已在单元里补 `ReadWritePaths=/var/lib/fnos-desktop /usr/local/share/fnos-tv`，并把写公开摘要/指标失败打到 stderr。② `cmd/record_step.py` 原来按 `/var/apps/fnos-desktop/app/server` 导入 `panel_ops`，装机目录没有 `app/`（服务端在 `TRIM_APPDEST/server` 或 `/usr/local/apps/@appcenter/fnos-desktop/server`），导致升级/安装步骤静默丢失；现优先 `TRIM_APPDEST/server`、再试安装目录，并在模块缺失时同格式 JSON 回退。补 2 条回归用例；全量 `pytest -q tests` 692 passed。
- **2.7.118 kankan 实测**：应用中心手动安装成功（版本 2.7.118），首页四磁贴 `影视TV/相册/直播/音乐TV` 对齐第三排且无重叠（截图 `/tmp/tv-home-2.7.118.png`），音乐TV 从控制口可打开并返回首页；`fnos-tv-monitor.timer` active 每 30 秒运行，`/usr/local/share/fnos-tv/{ops_public.json,metrics.prom,install_steps.json}` 0644 落盘且 `fnos-desktop` 用户可读，`ops_public.json` 中 `failed=[] / alerts_active=[]`，`install_steps.json` 14 条含 install/upgrade 全流程；面板 `collect_status()` 能读到 `ops_monitor` 与 14 条步骤。发布门禁 `release-gates/2.7.118.json` 已按实测把安装/版本/进程/首页/监控/日志标 OK，遥控器、完整语音音频、影视TV/直播完整播放与 R2 观察期保持待验。
