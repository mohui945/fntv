# TV 面板特权分离：实施记录（2.7.76 历史 + 2.7.83 后现状）

> **历史实施记录（2.7.76–2.7.140）**：第 1–9 节记录 2.7.76–2.7.79 的逐步演进，第 10 节记录 2.7.83 之后
> `fntv-privd` 阶段的运行形状。**2.7.144 起项目已改为包用户模式（`run-as=package`，cage + XWayland + bwrap），
> 移除了 root helper、`fntv-privd`、systemd 单元、lightdm 与 `/usr/lib/fntv` 等宿主特权依赖；本文所有
> root / systemd / lightdm 剖面均不再代表当前实现。** 当前架构与契约见 `skills/fnos-tv-native-app/`、
> `docs/maintenance-log.md` 和源码 `app/server/fnos_tv_bundle.py`、`server/config/privilege`。

日期：2026-12-13（初始）　分支：slim　当前源码版本：2.7.109

本文记录**实际改成了什么样**。设计推演与取舍见《TV面板特权分离改造与测试方案.md》，
逐位置调查见《TV面板特权分离改动位置调查报告.md》。三份文档冲突时，以本文（源码现状）为准。

## 1. 改造后的运行剖面

| 进程 | 身份 | 由谁拉起 | 说明 |
| --- | --- | --- | --- |
| 面板 HTTP 服务 | `fnos-desktop` | `fnos-desktop-panel.service` | 手工以 root 启动会被拒绝（退出码 2） |
| 启动器 / 播放器 / 语音 / 插件 | 桌面用户 `mohui945` | 桌面会话 | 未改动 |
| 特权服务 `fntv-privd` + helper | systemd socket（无常驻进程） | `fntv-privd.socket` 监听，`fntv-privd@.service` 按连接拉起短命 root 实例，面板经 unix socket 调用 | 2.7.140 起取消 root 常驻守护；只做固定动作，不做业务 |
| 桌面启停 / 安装 / 驱动 / 自启 / 登录器刷新 | root | 独立 systemd 一次性单元 | 面板进程不再 fork root 子进程 |

> 2.7.83 起 `sudo -n` 与 sudoers 已废止（详见第 10 节），上表已是现状剖面。

当前面板单元（`app/packaging/fnos-desktop-panel.service`）实际加固项：
`PrivateTmp=yes`、`ProtectSystem=full`、`ProtectControlGroups=yes`，并显式配置
`ReadWritePaths`；`ProtectHome` 仍关闭（本机口令镜像要写进桌面用户家目录）。
历史文档曾写 `ProtectSystem=strict`、`ProtectKernelTunables=yes`、`RestrictSUIDSGID=yes`、
`CapabilityBoundingSet=` 清空，这些**当前并未开启**；`NoNewPrivileges=yes` 也尚未开启。
旧理由「设了 sudo 就失效」在 2.7.83 删除 sudo/sudoers 后已不成立，收紧项待真机逐项验证后再补。

## 2. 新增/修改的文件

新增（随包发布）：

- `app/privileged/fntv` —— 特权 helper（Python，`-I` 隔离模式，root:root 0755 装到 `/usr/lib/fntv/privileged/fntv`）
- `app/packaging/fnos-desktop-panel.service` —— 面板单元（User=fnos-desktop）
- `app/packaging/fntv-desktop@.service` —— 桌面 start/stop（`desktop-op %i`）
- `app/packaging/fntv-install.service` —— 安装队列（`install-now`，不设超时）
- `app/packaging/fntv-hw@.service` —— 驱动 install/rollback/check（`hw-op %i`）
- `app/packaging/fntv-autostart@.service` —— 开机自启 on/off
- `app/packaging/fntv-desktop-apply.service` —— 登录管理器配置刷新
- `app/packaging/fnos-desktop.sudoers` —— 逐条命令、无通配符的白名单（**2.7.83 已删除并清理，仅存档**）
- `cmd/privileged_setup.sh` —— 部署 helper / 单元 / 目录属主（幂等；同时清理旧 sudoers）
- `cmd/db_setup.sh` —— 建/更新数据库专用角色 `fntv_gw` 并做列级授权（幂等）
- `tests/test_privileged_separation.py` —— 23 条单测

修改：

- `app/server/panel.py`
  - 新增 helper 调用层：`am_root()`、`helper()`、`helper_json()`、`spool_write()`、`_spawn_priv_task()`
  - `cmd_serve()` 拒绝 root；移除 `app.sock` 监听与 `ensure_root_audio_quiet()` 运行期调用
  - 按身份分流的入口：`desktop_action_async` / `hw_action_async` / `start_install_async` /
    `apply_autostart` / `ensure_lightdm` / `display_state` / `display_apply` /
    `apply_album_creds` / `write_media_tv_config` / `app_start_pkg` / `_schedule_app_rekick`
  - 状态页四项 root 专有信息改由 helper 返回（`root_status()`，30 秒缓存，避免 2 秒轮询每次都 sudo）
  - （2.7.140 已移除）数据库读写原走 `fntv_gw`；现应用不访问应用中心内部数据库
  - 新增特权侧 CLI：`desktop-apply`、`display-state`、`display-apply`、`user-files`、
    `mediatv-state`、`mediatv-apply`、`mediatv-login`、`local-token-sync`、`status-root`、`mic-boost`
  - 新增 `fix_runtime_ownership()`：安装收尾把运行期目录交回包用户
  - 卸载新增 `remove_privileged_integration()`：停/删单元、helper、sudoers、`/run/fntv`、数据库角色
- `app/server/fnos-tv-launcher.py` —— 插件日志固定到 `/var/lib/fnos-tv/plugin-logs`（面板降权后读不到 `~/.cache`）
- `app/server/tv_plugin_register.py` —— 读日志时优先查固定目录
- `cmd/main` —— systemctl 启停；`stop` 保留「按端口找本包面板」兜底；入口自愈优先用 `fntv_gw`
- `cmd/gateway_fix.sh` —— 改用 `fntv_gw`，`su - postgres` 只在首次安装兜底
- `cmd/install_callback`、`cmd/upgrade_callback` —— 拉起面板前先跑 `privileged_setup.sh` 与 `db_setup.sh`
- `cmd/uninstall_init`、`panel.purge()` —— 清理特权产物
- `manifest` —— 2.7.76 + 更新说明；`tools/build_fpk.sh` —— 必检清单加 helper 与六个单元模板

## 3. helper 的动词表（全部固定参数）

| 动词 | 参数 | 动作 |
| --- | --- | --- |
| `desktop start/stop` | 枚举 | 启动 `fntv-desktop@start\|stop.service` |
| `install` | 无 | 启动 `fntv-install.service` |
| `hw install/rollback/check` | 枚举 | 启动 `fntv-hw@<x>.service` |
| `desktop-apply` | 无 | 启动 `fntv-desktop-apply.service` |
| `autostart on/off` | 枚举 | 启动 `fntv-autostart@<x>.service` |
| `display-state` | 无 | `panel.py display-state`（root 侧 runuser xrandr） |
| `display-set saved` | 固定值 | 读 `/run/fntv/display.mode` 校验后 `panel.py display-apply` |
| `user-files` | 无 | `panel.py user-files`（家目录文件 + 相册凭据） |
| `mediatv-state` / `mediatv-apply` / `mediatv-login` | 无 | 影视TV 配置的读、合并写、登录换 token |
| `status` | 无 | `panel.py status-root`（root 是否设密、登录诊断、输出设备、声卡数） |
| `mic-boost` | 无 | `panel.py mic-boost`（helper 兜底路径） |
| `app-start saved` | 固定值 | 读 `/run/fntv/app.pkg` 校验后在 `/var/apps/<pkg>` 存在时 `appcenter-cli start` |
| `rekick` | 无 | `systemctl start fntv-gwfix.service` 固定单元：sleep 20 → stop → sleep 2 → start，三步写在单元的顺序 ExecStart 里（2.7.94，见第 10.4 节） |
| `gateway-restart` | 无 | `systemctl restart trim_http_cgi` |

> 2.7.83 之后 `ACTIONS` 又增加了 `local-token`、`music-web`、`voice-vosk` 等动词；
> 完整清单以 `app/privileged/fntv::ACTIONS` 为准（本节上表保留的是 2.7.76–2.7.94 的记录）。

校验在两层做：**2.7.83 起是「socket 权限 + SO_PEERCRED 复核 uid」**（sudoers
已删，见第 10 节）；helper 侧再校验动词、参数个数、长度、字符集（拒绝空格、
`;|&$` 引号、通配符等），并对变量做枚举/正则检查。
变参一律不走命令行，只从 `/run/fntv/*`（0700，归 `fnos-desktop`）读单行文件。

## 4. 数据库

- 角色：`fntv_gw`（LOGIN，非超级用户），口令随机 32 位十六进制，存 `/var/lib/fnos-tv/db.pass`（0600，属主 `fnos-desktop`）
- `appcenter`：`GRANT SELECT(service_name), UPDATE(url, default_url, gateway_socket, gateway_prefix) ON app_service`
- `trim_sac`：`GRANT SELECT(service_name), UPDATE(state, gateway_socket, gateway_prefix, url) ON entry`
- 认证：本机 `local all all md5`，面板经 unix socket 用口令登录
- 面板运行期不再 `su - postgres`；`su - postgres` 只保留在「首次安装、角色尚未建出」的一次性兜底

## 5. 测试

以下为 2.7.76 当时的测试记录（后续用例已继续增补）：

```
python3 -m pytest tests/test_privileged_separation.py -q   # 23 passed
python3 -m pytest tests -q                                 # 509 passed, 1 failed
```

唯一失败是 `test_plugin_sandbox.py::test_sandbox_argv_hides_home_and_credentials`：
用例断言沙箱要清空 `/vol2`，而 kankan 上没有 `/vol2` 这个挂载，属环境差异，
与本次改动无关（改前同样会红）。

新增用例覆盖：未知动词/多余参数/特殊字符拒绝、投递文件非法值拒绝、helper 无 shell 通道、
sudoers 无通配符且通过 visudo、单元渲染无占位符、面板拒绝 root、非 root 走 helper、
数据库用 `fntv_gw` 且无口令时不越权、投递文件 0600。

## 6. 出包

在 laomi（`/vol2/1000/fnos-tv-desktop`，slim）执行 `tools/build_fpk.sh`：

```
==> 完成: /vol2/1000/fnos-tv-desktop/fnos-desktop.fpk (55M)
   版本: 2.7.76
   app.tgz 关键文件齐全
```

2.7.76 出包时未配置开发证书，按 `--nosign` 出包，**仅限本机安装验证**。
后续已配置开发证书，`tools/build_fpk.sh` 在 `fnpack cert status` 就绪时正常签名；`--nosign` 仍只用于无证书的本机测试，不得用于发布。

## 7. 真机验证清单（安装后逐条核对）

安装：kankan（或 laomi）Web UI → 应用中心 → 手动安装该 fpk。

1. `systemctl status fnos-desktop-panel` 应为 active，`ps -o user= -p $(systemctl show -p MainPID --value fnos-desktop-panel)` 输出 `fnos-desktop`
2. 端口 18620 可访问、需登录（默认 `admin` / `123456789`，首登强制改密）
3. 2.7.83 后不再经 `sudo -n` 调 helper：核对面板进程以 `fnos-desktop` 运行，特权动作经 `/run/fntv-privd/privd.sock` 交给 `fntv-privd`；未知动词（如 `shell`）必须被拒（rc=2）并记日志 `/var/log/fntv-privileged.log`（2.7.76 历史清单中的 `sudo -n` 命令已失效）
4. 面板里点「启动桌面 / 停止桌面」：`systemctl status 'fntv-desktop@*'` 有对应一次性单元记录；电视画面随之启停
5. 面板点「安装/修复」：`systemctl status fntv-install` 有运行记录，安装日志在 `@appdata` 下
6. 改分辨率、保存 NAS 账号、保存影视TV 配置、开关开机自启：分别对应 `display-set`、`user-files`、`mediatv-apply`、`autostart` 出现在 helper 日志
7. `mohui945` 名下无 `python3 ... panel.py serve`；面板日志无「拒绝以 root 运行」
8. `psql -U fntv_gw -d appcenter -c "select service_name,url from app_service"` 能读；用其他列（如 `select *`）应被拒绝
9. 重启整机：面板、桌面、语音、插件均正常起来；`/var/lib/fnos-tv/plugin-logs` 有新日志且面板能读
10. 升级/卸载：单元、helper、旧 sudoers（应已清理）、`/run/fntv`、数据库角色都被正确替换/清理

回滚：装回 2.7.75 包，并手工执行
`systemctl disable --now fnos-desktop-panel; rm -f /etc/systemd/system/fnos-desktop-panel.service /etc/sudoers.d/fnos-desktop; rm -rf /usr/lib/fntv; systemctl daemon-reload`
（旧包会以 root 方式重新拉起面板）。

## 8. 尚未处理 / 已知限制

- **麦克风增益**：按用户决定，先让面板用户进 `audio` 组自行写控件，失败才走 `mic-boost`。这一步要在真机上验证（`boost_mic_capture_gain` 已按此顺序实现）。
- **桌面用户仍是管理员**：`mohui945` 在 `Administrators` 组，磁贴原生命令以该用户执行，输密码即可 root。本次未改，属剩余风险。
- **helper 的 root 侧子命令仍可读整个配置**：`panel.py` 的 `status-root` 等以 root 运行，能读 `desktop.conf`（含面板口令）。这是「helper 只做固定动作」的边界内，但不是零信任。
- **`cmd/main` 的 `stop` 兜底会按端口杀进程**：只认 cmdline 含 `panel.py` 的进程，避免误杀；若将来面板改名需同步。
- **`/run/fntv` 投递文件**：面板被攻破时可写入任意档位/包名（经正则与目录存在性校验），不能借此执行命令。
- `ProtectHome=read-only`、`MemoryMax` 等加固项尚未开启，待真机逐条验证后再加。

## 9. 真机装机验证记录（kankan，2026-12-13）

首轮按 Web UI 手动安装 2.7.76 成功（版本、单元、helper、sudoers 全部落地），
随后逐条核对第 7 节清单，发现三处真机专属问题，已修到 2.7.79 并重新装机复验。

### 9.1 首轮暴露的问题与修法

| 现象 | 根因 | 修法（版本） |
| --- | --- | --- |
| 面板用户 `amixer` 打不开声卡（`Invalid card number`），麦克风增益只能走 helper | `fnos-desktop` 不在 `audio` 组，`/dev/snd/controlC*` 是 root:audio 0660 | 装机脚本 `usermod -aG audio fnos-desktop`（2.7.77）；实测以面板用户直接 `cset numid=6 35`（+23dB）成功，helper `mic-boost` 退为兜底 |
| `psql -U fntv_gw` 报「套接字权限不够」 | 本机 postgres 的 unix socket 是 0660 + ACL `group:OfficialAppUsers:rw`，包用户不在该组 | 装机脚本 `usermod -aG OfficialAppUsers fnos-desktop`（2.7.77） |
| 入口自愈静默失败：`ERROR: permission denied for table app_service` | 授权只给了 `SELECT(service_name)`，而面板写入口前要读回 `url/gateway_*` | `db_setup.sh` 两库按实际 SQL 给全读列（2.7.77）。装完后日志出现「入口读回：app_service=http://${host}:18620/ … entry=running …」 |
| 插件日志目录为空，桌面用户写不进去 | 安装收尾 `fix_runtime_ownership` 把 `/var/lib/fnos-tv` 整棵树 chown 给包用户，覆盖了脚本设的属主 | 脚本与收尾函数都对 `plugin-logs` 单独 `chown 桌面用户:AppUsers 0775`（2.7.78 / 2.7.79） |

另外确认：`appcenter-cli install-fpk` 对被装应用只会回一句「Application [fnos-desktop] is installed.」，
不做升级——升级必须走应用中心 UI「手动安装 → 从 NAS 添加」。

### 9.2 复验结果（2.7.79）

| # | 项 | 结果 |
| --- | --- | --- |
| 1 | `fnos-desktop-panel` active + enabled，MainPID 属 `fnos-desktop` | PASS |
| 2 | 18620 监听；未登录访问 `/api/status` 返回 401，页面只给登录框 | PASS |
| 3 | `sudo -n helper status` 返回 JSON 四项；`helper shell` 直接执行 rc=2（经 sudo 时被 sudoers 挡在密码环节） | PASS |
| 4 | `helper desktop stop/start` 产生 `fntv-desktop@stop`、`fntv-desktop@start` 一次性单元记录，电视会话随之启停 | PASS |
| 5 | `helper install` 拉起 `fntv-install.service` 跑完整安装队列（10.5s），日志完整、入口写回成功 | PASS |
| 6 | `display-state` / `autostart on` 在 `/var/log/fntv-privileged.log` 留痕；`user-files`、`mediatv-apply` 需面板 UI 操作触发，未单独演练 | 部分 |
| 7 | 面板进程只有 `fnos-desktop` 一个，`mohui945` 名下无 `panel.py serve` | PASS |
| 8 | `fntv_gw` 能读 `app_service(service_name,url,…)`、`entry(state,url,…)`；`select *` 被拒 | PASS |
| 9 | 重启整机 | **未做**（当前会话把重启列为阻断操作，需手动重启后核对） |
| 10 | 升级替换单元/helper/sudoers | 已连续做 2.5.12→2.7.76→2.7.77→2.7.78→2.7.79 四次升级，替换正常；卸载清理未演练 |

### 9.3 仍待做

- 重启后核对：面板/桌面/语音/插件自起，插件日志有新文件。
- 卸载演练：确认单元、helper、sudoers、`/run/fntv`、`fntv_gw` 角色都被清理。
- 面板 UI 侧把「修改分辨率 / 保存 NAS 账号 / 保存影视TV 配置」各点一次，补齐第 6 项 helper 日志。

## 10. privd 常驻服务与接口权限表（2.7.83 起的现状）

本节是 2.7.83 特权重构后的**现状**记录，与第 1–7 节（2.7.76 sudoers 时代）
冲突时以本节为准。第 1–9 节保留是因为它们记录了 2.7.76–2.7.79 的真机排障过程，
其中 sudoers 相关内容均已过时。

### 10.1 运行形状：systemd socket 按需激活 + 一张接口权限表

```
面板（fnos-desktop 用户，fnos-desktop-panel.service）
   │  unix socket /run/fntv-privd/privd.sock（0600，属主=面板 uid）
   ▼
fntv-privd.socket（systemd 持有监听，无常驻进程）
   │  每个连接拉起 fntv-privd@.service（Type=simple，fntv serve）
   ▼
固定 systemd 单元 或 固定参数面板子命令
```

- **为什么用 socket 按需激活**：2.7.140 起不再部署 root 常驻守护，
  systemd 只在有连接时启动一个短命 root 实例；处理一个固定动词、写回一行
  JSON 后立即退出，日常没有 root 常驻进程。
- **两层校验**：socket 文件 0600 + `RuntimeDirectory=fntv-privd`
  root:root 0755，并由 systemd `SocketUser/SocketGroup` 限定属主；连上后
  `SO_PEERCRED` 复核 uid 必须等于 `fntv.conf` 里的 `PANEL_USER`。
- **fail-closed**：`panel.helper()` 拿不到 socket 直接返回 127，**不退回 sudo**。
  `PANEL_USER` 认不出（缺配置、用户不存在、居然是 root）时实例拒绝执行（rc=2）。
- **合规边界**：应用不再访问应用中心/`trim_sac` 内部数据库，不再改写入口表或
  重启平台网关；统一网关由应用中心按 `app/ui/config` 自动注册。

### 10.2 健壮性观察点（root 常驻是新的单点）

设计上它比 sudo-per-call 更收紧（单一口子、双校验、fail-closed），但
「一个 root 守护进程」值得盯这几处，出问题的表现与排查入口：

| 观察点 | 现状实现 | 出问题时的表现 / 排查 |
| --- | --- | --- |
| 单点 | `fntv-privd.service`，socket 不在面板所有特权功能一起失败 | `journalctl -u fntv-privd`；面板日志「特权服务不可用」 |
| 每连接一线程 | `threading.Thread(daemon=True)` + `BoundedSemaphore(6)` 上限 | 6 个慢动作占满后第 7 个连接排队等待（`sem.acquire()` 阻塞在 accept 循环里），表现为面板某个特权按钮变慢而非报错 |
| 连接超时 | 读请求 `settimeout(10)`，收完请求改 `None`（动作可跑几十秒） | 卡死的动作占一个线程槽；`dispatch` 对 `TimeoutExpired` 回 rc=3 并记日志 |
| 动作超时 | 每个动词 `run(..., timeout=30~180)` | 超时 rc=3，日志一行「超时」，不挂死 |
| 响应上限 | `PRIVD_MAX_RESP=262144`，请求 `PRIVD_MAX_REQ=4096` | 超大输出被截断，不撑爆面板侧读循环 |
| socket 生命周期 | 启动时 `unlink` 死 socket 再 bind；`chmod 0600` + `chown` 面板 uid | 启动顺序错会留旧 socket；`journalctl` 看「privd 就绪」行核对 uid |
| 日志 | `/var/lib/fnos-tv/privileged.log`（>1MB 自滚动到 `.1`），`/var/log/fntv-privileged.log` 是软链 | 每次调用一行：谁（uid/pid）、何时、动词、rc、输出前 200 字 |
| 进程崩溃 | `Restart=` 由单元决定；崩了面板立刻 fail-closed | 面板报「特权服务不可用」，不是静默降级 |

**后续要盯的**：线程数上限是硬编码 6，慢动作（`mediatv-login` 90s、
`app-start` 180s）叠加时会排队；若面板出现「特权动作偶发变慢」，先看这 6 个
槽是不是被长动作占满，再考虑按动词分池或改异步任务表。

### 10.3 接口权限表（`app/lib/fntv_contracts/api.py::ROUTES`）

面板 HTTP 侧每个接口的权限声明在一张表里，判定只走一个入口
`Handler._route_gate`。**没登记的路径一律 404，不「默认放行」**——新增接口
忘了登记是「打不开」而不是「谁都能打开」，首装安装入口漏登记（2.7.90 修）
就是这么暴露的。

| 权限类 | 含义 | 典型接口 |
| --- | --- | --- |
| `public` | 无需登录 | `/`、`/login`、`/set-password`、`POST /api/login` |
| `session` | 已登录的浏览器会话 | `/api/status`、`/api/config`(GET)、`/api/install`、应用清单与直播源 |
| `session_or_local` | 已登录，**或**可信本机调用（回环 + `X-FNTV-Local` 口令） | `/api/remote/cmd`、`/api/ai/chat`、`/api/app-start`、`/api/tv-voice` |
| `admin` | 已登录且请求不是转发进来的 | 改面板口令、AI/TTS 配置、影视TV 保存、`POST /api/config` |
| `local` | 只接受可信本机调用 | `/api/remote/ping` |

- 变更类接口除权限类外还声明 body：`json` 必须是 JSON（拦跨站表单），
  `raw` 允许二进制上传（插件包）。
- `session_or_local` 的「local」判定 = 回环地址 + `paths.LOCAL_TOKEN` 口令，
  供桌面进程（启动器、遥控代理、语音）使用；两条路任一不满足就退回
  「必须已登录」。
- **测试**：`tests/test_audit_v3.py` 遍历 `ROUTES` 断言每个接口都在权限表里；
  漏登记直接红。

### 10.4 rekick 收编（2.7.94）：全文件最后一处拼 shell 串已移除

`act_rekick` 原来是 helper 里唯一违反文件头第 3 条的动作：

```python
systemd-run --unit fnos-tv-gwfix ... /bin/sh -c \
    "sleep 20; appcenter-cli stop fnos-desktop; sleep 2; appcenter-cli start fnos-desktop"
```

内容是写死的常量、无用户输入，实际风险低，但「不经 shell、不拼命令字符串」
是自己定的规矩，全文件唯一一处例外就等于规矩没有约束力。2.7.94 收编方式：

- 三步写进随包单元 `app/packaging/fntv-gwfix.service` 的多条顺序
  `ExecStart`（`Type=oneshot`，systemd 本身就按顺序执行，不需要 shell）；
- `act_rekick` 退化成 `unit_start(conf, "fntv-gwfix.service")`，与
  `install` / `desktop-apply` 等动词同构；
- 面板侧 `_schedule_app_rekick` 同步删掉 `systemd-run /bin/sh -c`，
  root 分支只发 `systemctl start --no-block fntv-gwfix.service`，
  非 root 分支走 privd 动词 `rekick`；
- 单元进 `cmd/privileged_setup.sh` 安装清单与 `tools/build_fpk.sh` 必检清单；
- 静态测试钉住：helper 可执行代码里不得出现 `/bin/sh` 与 `"-c"`
  （tokenize 掉注释与 docstring 后断言），单元的 `ExecStart` 列表逐条精确匹配。

