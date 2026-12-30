# 2.7.94 静态复核报告（v4）核对与处置

> **历史快照**：本文针对 2.7.94（2026-12-14），不代表示当前版本安全状态；当前源码已到 2.7.109，
> 后续安装级验证见第 7 节，安全处置与遗留项以最新代码和最新复核为准。

- 报告：`fntv_security_report_v4_2.7.94.pdf`（20 页，F-01～F-19 + 新增 V4-P1、V4-1～V4-7、V4-A1）
- 核对基线：`c522044`（本体 2.7.94）
- 核对方式：逐条读 2.7.94 源码；关键前提在真机（laomi）上查了属主/单元渲染
- 核对日期：2026-12-14

## 一、总体判断

报告的事实部分大体可靠，但存在两类偏差：

1. **有 2 条断言与代码不符**：F-19A（登录限速按 unix peer）在现部署下不成立；
   V4-6 的「Cookie 桥只按名筛选、不看 domain」与 `cdp_cookies.py` 实际实现相反。
2. **把「换了架构、没按报告设想改」记为未修**（F-02 的 `systemd-run`、F-05 的
   discovery 来源地址等，实际都已收口）。

真正能把「面板 UID」抬到 root 的只有 **V4-P1** 一条；V4-4 是暴露面/产品决策；
安卓（F-10/V4-7）是独立工程；其余多数是「设计上更干净会更好」。

## 二、确实有问题（已修）

| 编号 | 问题 | 处置 |
|---|---|---|
| V4-P1 | `local_auth._write()` 用固定 `local.token.tmp` + `O_CREAT\|O_TRUNC`，无 `O_EXCL/O_NOFOLLOW`，写完按路径 `chown/chmod`；`shared/` 目录属主是面板用户 → 可预置链接让 root 跟随写目标，再 chown 给面板 UID | 改为：目录 `O_DIRECTORY\|O_NOFOLLOW` 打开后全程操作 fd；临时名随机 + `O_CREAT\|O_EXCL\|O_NOFOLLOW`；`fchown/fchmod/fsync` 同一 fd；`os.replace(src_dir_fd=, dst_dir_fd=)`。`_read()` 也改 `O_NOFOLLOW` + 只认普通文件 |
| V4-A1 | 通用 `POST /api/config` 可改 `panel_pwd`，只查长度上限；专用改密接口要求旧密码 + 8～64 位 + 非默认 | 新增 `panel.pwd_policy_error()`，两条入口共用；`validate()` 不放这条（CLI apply、读盘要能接受老机器上的短口令）。原样交回同一个口令不算改密 |
| files TLS 降级 | `_ac_open()` 在 `pinned_opener()` 异常时静默退回 `ssl._create_unverified_context()` | 改为抛 `AppCenterError(kind="tls")` 失败关闭；`pinned_opener()` 返回 None 也拒绝 |
| V4-2 | `safe_paths.open_dir(fix_existing=True)` 对**每一级**已存在目录 `fchown`，写 `~/.cache` 会顺手把 `/home`、卷根改给目标用户 | `fix_existing` 只修最后一级；新建层级照旧修。需要连祖先一起修的调用方显式传 `fix_ancestors=True`（当前无） |
| V4-3 | `atomic_write()` 先 replace 再按路径 `chown`，home 拥有者可在两步之间换链接 | `atomic_write()` 增加 `uid/gid`，在临时文件 fd 上 `fchmod/fchown` 后再 replace；`ensure_user_files()` 不再做路径 chown |
| helper 日志 | **真机实测**：`/var/lib/fnos-tv` 与 `privileged.log` 都是面板用户所有（安装脚本 `chown -R` 顺手改的），面板可把日志换成链接，下次 root 记日志即跟随写 | 日志移到 root 独占的 `/var/lib/fnos-tv/logs/`；helper 用 `O_NOFOLLOW\|O_APPEND` + `fstat` 校验普通文件；安装脚本显式把该目录和日志 chown 给 root；卸载脚本清理；契约 `PRIV_LOG` 同步 |

## 三、真的存在，但当前打不动（未修，留档）

| 编号 | 说明 |
|---|---|
| V4-4 默认口令 123456789 | 面板监听 `0.0.0.0:18620`，改密只验「旧密码=当前密码」，同网段可抢先改密接管。**属产品决策**（首装随机口令 / 仅本机首登），需确认后再改 |
| V4-7 / F-10 安卓 | `TrustAll` + `usesCleartextTraffic` + 局域网明文 HTTP。需单独排期（自签证书主机绑定 / 指纹固定） |
| V4-5 / F-06 files FPK | `/api/install` 无 step-up，`_same_origin()` 无 Origin/Referer 时放行；但 8768 只听回环，只能本机进程利用。需设计一次性确认票据 |
| V4-2 之外：F-09 SQLite Cookie 全表 | `select name, value from cookies` 无 `host_key` 过滤，会把别域 Cookie 拼进 NAS 请求。改动会影响相册登录域匹配，需真机验证后再动 |
| F-13 `/raw` 无调用方授权 | 只有 Host/Origin 守卫。需要接入本机令牌，涉及前端取图方式 |
| F-16 `--panel-pwd` | `panel.py` 仍注册该参数、`upgrade_callback` 仍在传。移除需同步改安装链路并真机验证 |
| F-17 `/tmp/tvdeploy` | 固定目录、无 `mktemp`。`tools/` 开发脚本，不进用户包 |
| F-19B M3U/SSRF | `MAX_M3U_BYTES=8MiB` 已有；缺统一协议/私网/逐跳重定向策略 |
| F-19D album | 无 Host 白名单、无 Origin/Referer 放行。仅本机可利用 |

## 四、过度挑刺 / 不成立（不改）

- **F-19A**：`_UnixHTTPServer` 只有定义，`cmd_serve` 只起 `0.0.0.0:port` 的 TCP，限速键是真实客户端 IP（IPv6 归 /64）。报告看到类就下结论。
- **V4-1 语音下载/解压**：语音目录 `chown -R` 给面板用户本身，能预置链接的人就是面板用户；`_voice_extract_model_zip()` 解压前先 `rmtree`（不跟随链接）。同 UID 攻击零收益。
- **V4-6 Cookie 桥**：`cdp_cookies.py:166-171` 按 `domain != host` 跳过；桥路径把 host 交给启动器，不在报告审的范围内。
- **V4-3（竞态部分）**：被 chown 的对象就是发起者自己，且只经显式 `user-files` 动词。
- **F-11 图标 TOCTOU**：`icon_src` 由已认证配置指定，面板已降权，等于自伤。
- **F-14 CDP**：默认关，`FNOS_TV_DEBUG_CDP=1` 才开，绑回环 + `--remote-allow-origins`；旧问题实质关闭。
- **F-05**：discovery 已用 `addr[0]`；剩余配对宽限/TTL 是产品模型取舍。
- **F-04 AI Key 只比 hostname**：要利用得先控制同一主机另一端口，那台主机本来就是你信任的。
- **F-15 历史凭据**：是提醒（轮换/查历史），不是当前树里的缺陷。

## 五、验证

- `tests/tv/unit` + `tests` 全量（python3.11）：**1182 passed / 15 failed**，与改动前基线**同一批失败**（均为本机环境引起的 fixture 问题：`basetemp` 属主校验、缺 PyQt6），无新增回归。
- 新增 `tests/test_security_2794_fixes.py`（9 例）：预置 tmp 链接、shared 目录为链接、祖先不 chown、新建目录仍修、`atomic_write` 在 fd 上 chown 且先于 replace、口令策略、`/api/config` 拒绝 1 位口令、files 不再回退未验证 TLS、helper 日志不跟随链接。
- 安装级验证（打包 → Web UI 手动安装 → 真机看 `/var/lib/fnos-tv/logs` 属主、本机口令、改密）**后续已完成**，见第 7 节（2.7.95/2.7.96，kankan）。

## 六、处置结论（2026-12-14 确认）

1. 改动进**私有仓** `mohui945/fnos-tv-desktop`；fntv 不发版、不动版本行。
2. V4-4 定格为**固定默认口令 + 首登强制改密**（维持 `123456789` + `panel_must_change=1`），
   不做随机首装口令。报告建议的「随机一次性初始秘密」暂不采纳，原因是电视端首装没有键盘、
   现场排障要靠这个固定值进门；暴露面用「只在内网/网关后」约束。
3. 出 `2.7.95` 测试包做装机验证（私有仓版本号，不对外发布）。

## 七、装机验证（2026-12-14，kankan）

2.7.95 出包 → 应用中心手动安装 → 逐项核对，抓到 1 处真漏项，已在 2.7.96 修掉。

| 验收项 | 2.7.95 | 2.7.96 |
| --- | --- | --- |
| 版本 / 服务 | 2.7.95，panel/privd 均 active | 2.7.96，均 active |
| 面板身份 | `User=fnos-desktop`、`ProtectSystem=full` | 同左 |
| 默认口令登录 | `POST /login` `u=admin&p=123456789` → 302 `/set-password` | 同左 |
| 首登闸 | `/api/status` → 403 `must_change_password` | 同左 |
| 本机口令 | `shared/local.token` `fnos-desktop:Users 0640` | 同左 |
| helper 日志目录 | **FAIL** `logs/` 与 `privileged.log` 仍是 `fnos-desktop:AppUsers` | PASS `root:root` 0755 / 0644 |
| helper 动词 | `display-state` / `status` / `local-token` 均 rc=0 | 同左，且日志仍能由 root 写入 |
| 软链 | `/var/log/fntv-privileged.log → /var/lib/fnos-tv/logs/privileged.log` | 同左 |

漏项根因：安装收尾 `fix_runtime_ownership()` 会 walk 整个 `/var/lib/fnos-tv`
把目录与文件交给包用户，只跳过了 `shared/`——`logs/` 在 helper 建好之后又被
改回去。2.7.96 把 `logs/` 与 `shared/` 一起跳过，并在函数末尾钉死
`root:root` 0755 / 0644；新增静态用例 `test_runtime_ownership_walk_keeps_helper_log_dir_root`。

另外两处顺手记下（非安全缺陷）：
- kankan 的 `/vol1/1000/光鸭云盘` FUSE 挂载失效（`Transport endpoint is not connected`），
  应用中心「从 NAS 添加」的文件选择器会一直转圈。`umount -l` 后立即恢复。
- 2.7.95 的私有仓提交用了 `git commit -am`，新增文件（`panel_install.py` /
  `panel_routes.py` 等）没入库；2.7.96 提交补全，`.github/workflows/` 因 token 缺
  `workflow` scope 未入私有仓（发布仓 fntv 里保留）。
