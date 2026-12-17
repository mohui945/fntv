# 升级失败与回滚操作手册

- 适用版本：`fnos-desktop` 2.7.116 及以后（快照、本地探活、状态历史/指标与自动回滚开关随包提供）
- 原则：**fnOS 应用中心是安装/升级/降级的唯一入口**，回滚旧 fpk 必须在 Web UI 应用中心手动安装；本手册里的脚本只负责配置/单元恢复与校验。

## 1. 机制速览

| 能力 | 路径/入口 | 说明 |
|---|---|---|
| 升级前快照 | `/var/lib/fnos-desktop/rollback/<version>/` | `upgrade_init` 自动触发，root 0700；保留最近 2 份（按快照时间） |
| 快照内容 | `snapshot.json`、`config/`、`units/`、`manifest.txt` | 配置、systemd 单元、`/usr/local/bin/fnos-*` 哈希、入口表只读快照 |
| 自包含恢复器 | `/var/lib/fnos-desktop/rollback/rollback_restore.py` | 每次快照自动更新副本，不依赖旧版 `panel.py` |
| 维护窗口 | `/var/lib/fnos-desktop/monitor/maintenance.json` | 安装/升级期间自动写入 30 分钟，抑制预期重启误报；也可 `maintenance` 空文件 |
| 本地探活 | `fnos-tv-monitor.timer`（30 秒）→ `panel.py ops-monitor --once` | 输出 `/var/lib/fnos-desktop/monitor/status.json`、`alerts.jsonl`、`monitor_state.json` |
| 发布检查 | `tools/release_check.sh` | 校验版本 → 全量单测 → 归档旧 fpk → 重新打包 → 生成 `release-<version>.txt` |

## 2. 什么情况执行回滚

满足任一条即进入回滚评估：

- 升级后桌面无法进入首页、黑屏/灰屏卡死、远程遥控失效，且 15 分钟内无法定位修复；
- 面板不可用或 `fnos-tv-monitor` 连续产生 P0/P1 告警（面板 HTTP、launcher、控制口、硬依赖、安装失败）；
- 安装/升级日志出现不可恢复错误，或数据/配置结构不兼容；
- kankan 回归关键项失败：首页磁贴、相册/直播/影视TV、语音、音频、遥控。

先看现场，再动手：

```bash
# 当前状态与告警
cat /var/lib/fnos-desktop/monitor/status.json
tail -n 50 /var/lib/fnos-desktop/monitor/alerts.jsonl

# 安装/升级日志
tail -n 100 /usr/local/apps/@appdata/fnos-desktop/install.log

# 最近快照与恢复预演（只读，不改系统）
python3 /var/lib/fnos-desktop/rollback/rollback_restore.py --list
python3 /var/lib/fnos-desktop/rollback/rollback_restore.py --snapshot <旧版本> --restore-config
```

> `rollback_restore.py` 不带 `--apply` 时只做校验与预演输出，适合先确认快照完整。

## 3. 标准回滚步骤（目标 10 分钟内）

### 第 1 步：保留现场

```bash
STAMP=$(date +%Y%m%d-%H%M%S)
mkdir -p /root/fnos-tv-incident-$STAMP
cp -a /var/lib/fnos-desktop/monitor /root/fnos-tv-incident-$STAMP/ 2>/dev/null || true
cp -a /usr/local/apps/@appconf/fnos-desktop /root/fnos-tv-incident-$STAMP/conf 2>/dev/null || true
cp -a /usr/local/apps/@appdata/fnos-desktop/install.log /root/fnos-tv-incident-$STAMP/ 2>/dev/null || true
journalctl -u fnos-desktop-panel -u fnos-tv-monitor -n 200 --no-pager > /root/fnos-tv-incident-$STAMP/journal.txt 2>&1 || true
```

不要立即清空日志或数据库入口行；后续排障需要现场。

### 第 2 步：停止桌面，避免写入新数据

```bash
python3 /usr/local/apps/@appcenter/fnos-desktop/server/panel.py desktop stop
```

或由桌面用户打开面板点击「停止桌面」。停止后监控会进入预期退出判断，避免告警刷屏；必要时可先开维护窗口：`panel.py ops-monitor --maintenance --reason rollback`。

### 第 3 步：在 Web UI 应用中心安装旧 fpk

1. 用有权限的 fnOS 账号登录目标设备的 Web UI 应用中心；
2. 手动安装回滚目标版本的签名 fpk：
   - kankan 回归环境：旧包归档在 laomi 仓库 `release-archive/fnos-desktop-<版本>.fpk`，按 `fnos-app-install` 流程先复制到 kankan 可浏览目录，再从应用中心安装；
   - 外部设备：使用上一版 Release 资产或本机 `release-archive/` 对应版本 fpk。
3. 等待应用中心“更新中”结束，确认版本号已下降（应用详情或 `panel.py --version` / 面板页脚）。

> 禁止用 `dpkg -i` 或直接覆盖 `/usr/local/apps` 绕过应用中心。

### 第 4 步：按需恢复配置与单元

- **常规回滚**（旧版本只缺少新字段）：优先不覆盖用户配置，仅让旧版按兼容字段运行。
- **配置损坏或需要严格还原到升级前**：用恢复器恢复配置与 systemd 单元：

```bash
# 先预演（不带 --apply，只校验并列出会改哪些文件）
python3 /var/lib/fnos-desktop/rollback/rollback_restore.py \
  --snapshot <旧版本> --restore-config --restore-units

# 确认无误后真正执行
python3 /var/lib/fnos-desktop/rollback/rollback_restore.py \
  --snapshot <旧版本> --apply --restore-config --restore-units
```

恢复器行为：

- 校验 `snapshot.json` 内每个文件的 sha256，校验失败直接中止；
- 只允许白名单路径（应用配置目录与 `/etc/systemd/system` 下本应用单元），拒绝路径穿越与符号链接；
- 覆盖前把当前文件备份到 `/var/lib/fnos-desktop/rollback/pre-restore-<时间戳>/`；
- 恢复配置时保留原属主/权限（如 `fnos-desktop:AppUsers`、`0600`），避免面板用户读不到 `desktop.conf`；
- 恢复单元后自动 `systemctl daemon-reload`（可用 `--no-daemon-reload` 跳过）。

恢复 `desktop.conf` 会把面板密码/用户设置还原到升级前；若升级后用户改过密码，请先记录。

### 第 5 步：重跑系统集成并启动桌面

旧 fpk 安装后，应用中心会执行旧版 `upgrade_callback`；若需手动补齐：

```bash
/usr/local/apps/@appcenter/fnos-desktop/cmd/upgrade_callback 2>/dev/null || true
# 或通过面板/旧版脚本恢复
/usr/local/apps/@appcenter/fnos-desktop/cmd/start 2>/dev/null || true
```

若桌面仍未起来，通过应用中心「启动」应用，或切换桌面开关一次。

### 第 6 步：回滚后校验

```bash
# 版本与进程
cat /usr/local/apps/@appcenter/fnos-desktop/manifest | head -3

# 监控状态（等待 30–90 秒让 timer 跑一轮）
cat /var/lib/fnos-desktop/monitor/status.json

# 面板 HTTP（端口按 fntv_contracts.ports.PANEL）
curl -fsS "http://127.0.0.1:${PANEL_PORT:-18620}/api/status" | head -c 400

# 控制口（按实际桌面会话 uid 替换路径）
python3 -c 'import glob,socket; ps=sorted(glob.glob("/tmp/fnos-tv-ctl-*")); print("sockets:",ps); s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); s.settimeout(2); s.connect(ps[0]); s.sendall(b"{\"t\":\"state\"}"); print(s.recv(65536).decode("utf-8","replace"))'
```

更直接的真机检查：

1. 面板可打开，状态页显示版本号为旧版本、`systemd_ok=true`、`lightdm_active=true`、`sessions` 非空；
2. TV 首页正常出现 4 个默认应用磁贴（影视TV/直播/相册/音乐TV），遥控方向/OK/返回可用；
3. 打开相册、直播、影视TV 正常，音频输出有设备；
4. 语音指令与唤醒词各验证一次；
5. `alerts.jsonl` 在恢复后出现 `recovery` 记录，`status.json` 的 `alerts_active` 为空。

## 4. 若回滚失败

- **不要在原机上反复覆盖安装**；保留第 1 步的现场目录与所有日志；
- 检查 `/var/lib/fnos-desktop/rollback/pre-restore-*` 是否保存了升级后配置，避免丢失用户数据；
- 检查快照 `snapshot.json` 是否包含所需版本；若没有升级前快照（首次升级到 2.7.116 之前），使用 `release-archive/` 旧包手动安装；
- P2 自动回滚默认关闭（`ops_auto_rollback=0`），开启需同时勾选二次确认；触发时只自动恢复最近升级前配置快照，旧版 fpk 仍必须通过 fnOS 应用中心手动重装。
- 若入口表/数据库行异常，先只读查看两个入口（`appcenter.app_service`、`trim_sac.entry`），确认旧版 `upgrade_callback` 能否幂等重建，再决定是否人工修复；
- 仍无法恢复时按“最终人工回退”处理：记录设备、版本、失败步骤、日志摘要与现场路径，停止继续自动化操作。

## 5. 监控与告警使用

```bash
# 手动跑一轮探活（只读；写入 state-dir 便于演练）
python3 /usr/local/apps/@appcenter/fnos-desktop/server/panel.py ops-monitor --once

# 停止桌面引发的预期重启：先开维护窗口 30 分钟
python3 /usr/local/apps/@appcenter/fnos-desktop/server/panel.py ops-monitor --maintenance --reason manual-stop
# 提前结束维护窗口
python3 /usr/local/apps/@appcenter/fnos-desktop/server/panel.py ops-monitor --clear-maintenance
```

告警文件 `/var/lib/fnos-desktop/monitor/alerts.jsonl` 每行一条 JSON，包含 `level/rule/kind/message/hint/ts`；文件超过 2MB 自动轮转为 `.1`。当前为**本地告警**，未接外部 Webhook（P1/P2 规划项）。

### 常见告警速查

| rule | 级别 | 含义 | 先做什么 |
|---|---|---|---|
| `panel_http` | P0 | 面板 HTTP 连续 2 轮不可达 | `systemctl status fnos-desktop-panel`；看 `install.log` |
| `launcher` | P0 | 无 launcher 进程 | 看桌面会话与 `~/.xsession-errors`；确认桌面是否被手动停止 |
| `ctl_socket` | P1 | 控制口不存在/无响应 | 看 launcher 是否卡死；`state` 是否 2 秒内返回 |
| `systemd_ok` | P0 | 关键 systemd 单元失败 | `systemctl --failed`；按单元日志排查 |
| `session_lost` | P0 | 非维护窗口下 lightdm 不活跃或无会话 | 检查 X/lightdm；确认不是用户主动停桌面 |
| `deps_hard` | P1 | 硬依赖缺失（维护窗口仍告警） | `panel.py deps --strict`，按 `docs/dependencies.md` 补齐 |
| `install_failed` | P1 | `INSTALL_STATE=failed` | 看 `install.log` 末尾错误与重试步骤 |

## 6. 发布前检查与演练

本地发布前：

```bash
cd /vol2/1000/fnos-tv-desktop
bash tools/release_check.sh
# 跳过重打包只看测试/记录：
bash tools/release_check.sh --skip-tests --no-build
```

输出 `release-<version>.txt`，其中包含 manifest 版本、git commit、pytest 结果、fpk 大小/md5/sha256、关键文件清单；旧包归档到 `release-archive/fnos-desktop-prev-<md5>.fpk`。

回滚演练（不装包的最小演练）：

1. 在升级前确认 `/var/lib/fnos-desktop/rollback/<旧版本>/snapshot.json` 存在且 `rollback_restore.py --list` 可见；
2. 故意把 `desktop.conf` 备份一份后修改一个无害字段（如 `autostart` 注释）→ 预演恢复 → 执行恢复 → 确认文件内容与属主/权限恢复；
3. 停面板/launcher 或开启维护窗口，观察 `status.json` 与 `alerts.jsonl` 的告警/恢复记录；
4. 确认维护窗口内面板重启不产生误报、`deps_hard` 仍会告警。