# TV 面板特权分离：实施记录（2.7.76）

日期：2026-12-13　　分支：slim　　状态：代码完成、单测通过、已出包；尚未真机安装验证

本文记录**实际改成了什么样**。设计推演与取舍见《TV面板特权分离改造与测试方案.md》，
逐位置调查见《TV面板特权分离改动位置调查报告.md》。三份文档冲突时，以本文（源码现状）为准。

## 1. 改造后的运行剖面

| 进程 | 身份 | 由谁拉起 | 说明 |
| --- | --- | --- | --- |
| 面板 HTTP 服务 | `fnos-desktop` | `fnos-desktop-panel.service` | 手工以 root 启动会被拒绝（退出码 2） |
| 启动器 / 播放器 / 语音 / 插件 | 桌面用户 `mohui945` | 桌面会话 | 未改动 |
| 特权 helper | root（仅一次调用） | 面板经 `sudo -n` | 只做固定动作，不做业务 |
| 桌面启停 / 安装 / 驱动 / 自启 / 登录器刷新 | root | 独立 systemd 一次性单元 | 面板进程不再 fork root 子进程 |

面板进程的加固项（`app/packaging/fnos-desktop-panel.service`）：
`PrivateTmp=yes`、`ProtectSystem=strict`、`ProtectKernelTunables=yes`、
`ProtectControlGroups=yes`、`RestrictSUIDSGID=yes`、`CapabilityBoundingSet=` 清空；
**故意不设** `NoNewPrivileges=yes`（设了 sudo 就失效）。
`ProtectHome` 暂未开启：本机口令镜像要写进桌面用户家目录，等真机确认后再逐条加。

## 2. 新增/修改的文件

新增（随包发布）：

- `app/privileged/fntv` —— 特权 helper（Python，`-I` 隔离模式，root:root 0755 装到 `/usr/lib/fntv/privileged/fntv`）
- `app/packaging/fnos-desktop-panel.service` —— 面板单元（User=fnos-desktop）
- `app/packaging/fntv-desktop@.service` —— 桌面 start/stop（`desktop-op %i`）
- `app/packaging/fntv-install.service` —— 安装队列（`install-now`，不设超时）
- `app/packaging/fntv-hw@.service` —— 驱动 install/rollback/check（`hw-op %i`）
- `app/packaging/fntv-autostart@.service` —— 开机自启 on/off
- `app/packaging/fntv-desktop-apply.service` —— 登录管理器配置刷新
- `app/packaging/fnos-desktop.sudoers` —— 逐条命令、无通配符的白名单
- `cmd/privileged_setup.sh` —— 部署 helper / 单元 / sudoers / 目录属主（幂等）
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
  - 数据库读写改走 `fntv_gw`（`_psql`；无口令文件且自己是 root 时才退回 `su - postgres`）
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
| `rekick` | 无 | `systemd-run` 瞬时单元：停再起本应用，促使网关重注册 |
| `gateway-restart` | 无 | `systemctl restart trim_http_cgi` |

校验在两层都做：sudoers 只放行上表命令；helper 再校验动词、参数个数、长度、
字符集（拒绝空格、`;|&$` 引号、通配符等），并对变量做枚举/正则检查。
变参一律不走命令行，只从 `/run/fntv/*`（0700，归 `fnos-desktop`）读单行文件。

## 4. 数据库

- 角色：`fntv_gw`（LOGIN，非超级用户），口令随机 32 位十六进制，存 `/var/lib/fnos-tv/db.pass`（0600，属主 `fnos-desktop`）
- `appcenter`：`GRANT SELECT(service_name), UPDATE(url, default_url, gateway_socket, gateway_prefix) ON app_service`
- `trim_sac`：`GRANT SELECT(service_name), UPDATE(state, gateway_socket, gateway_prefix, url) ON entry`
- 认证：本机 `local all all md5`，面板经 unix socket 用口令登录
- 面板运行期不再 `su - postgres`；`su - postgres` 只保留在「首次安装、角色尚未建出」的一次性兜底

## 5. 测试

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

未配置开发证书，按 `--nosign` 出包，**仅限本机安装验证**。

## 7. 真机验证清单（安装后逐条核对）

安装：kankan（或 laomi）Web UI → 应用中心 → 手动安装该 fpk。

1. `systemctl status fnos-desktop-panel` 应为 active，`ps -o user= -p $(systemctl show -p MainPID --value fnos-desktop-panel)` 输出 `fnos-desktop`
2. 端口 18620 可访问、需登录（默认 `admin` / `123456789`，首登强制改密）
3. `sudo -u fnos-desktop sudo -n /usr/lib/fntv/privileged/fntv status` 返回 JSON 四项；同身份执行 `helper desktop start` 有反应，执行 `helper shell` 必须被拒（rc=2）并记日志 `/var/log/fntv-privileged.log`
4. 面板里点「启动桌面 / 停止桌面」：`systemctl status 'fntv-desktop@*'` 有对应一次性单元记录；电视画面随之启停
5. 面板点「安装/修复」：`systemctl status fntv-install` 有运行记录，安装日志在 `@appdata` 下
6. 改分辨率、保存 NAS 账号、保存影视TV 配置、开关开机自启：分别对应 `display-set`、`user-files`、`mediatv-apply`、`autostart` 出现在 helper 日志
7. `mohui945` 名下无 `python3 ... panel.py serve`；面板日志无「拒绝以 root 运行」
8. `psql -U fntv_gw -d appcenter -c "select service_name,url from app_service"` 能读；用其他列（如 `select *`）应被拒绝
9. 重启整机：面板、桌面、语音、插件均正常起来；`/var/lib/fnos-tv/plugin-logs` 有新日志且面板能读
10. 升级/卸载：单元、helper、sudoers、`/run/fntv`、数据库角色都被正确替换/清理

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
