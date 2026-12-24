# 升级失败与回滚操作手册（包用户版）

- 适用版本：`fnos-desktop` 2.7.144 及以后（`run-as=package`，uid 为包用户 `fnos-desktop`，cage + XWayland + bwrap 私有运行时）
- 原则：**fnOS 应用中心（Web UI）是安装 / 升级 / 降级的唯一入口**；旧版 fpk 必须在应用中心手动安装，本文的命令只用于保留现场、恢复配置和校验。

## 1. 当前运行与路径

| 项目 | 包用户模式下的位置 |
| --- | --- |
| 应用代码（只读） | `/vol1/@appcenter/fnos-desktop`（稳定软链 `/var/apps/fnos-desktop/target`） |
| 配置 | `/vol1/@appconf/fnos-desktop`（稳定软链 `/var/apps/fnos-desktop/etc`，如 `desktop.conf`） |
| 数据与运行时 | `/vol1/@appdata/fnos-desktop`（稳定软链 `/var/apps/fnos-desktop/var`） |
| 桌面运行时 | `/vol1/@appdata/fnos-desktop/runtime/`（`bin/`、`logs/desktop.log`、`run/` 等；沙箱内映射到 `/usr/local/bin`、`/usr/local/share/fnos-tv*`、`/var/lib/fnos-tv`、`/run/fntv`） |
| 升级前配置备份 | `/vol1/@appdata/fnos-desktop/backup/desktop.conf.pre-upgrade` |

当前模式**不再安装** root systemd 单元、lightdm 配置或 `/usr/local/apps/...` 运行文件，也没有 `fntv-privd` 常驻服务。仓库里的 `cmd/ops_snapshot.py`、`cmd/rollback_restore.py`、`app/server/panel_ops.py` 中的 `/var/lib/fnos-desktop` 路径与 `fnos-tv-monitor.timer` 属于旧 root 架构，包用户安装流程不会调用它们；回滚不要依赖这些旧脚本。

## 2. 什么情况进入回滚

- 升级后电视桌面无法启动、黑屏/灰屏卡死、遥控器失效，15 分钟内无法定位修复；
- 面板不可用，或重装/重启后仍持续报缺少运行时依赖；
- 安装/升级日志出现不可恢复错误；
- 真机回归关键项失败：首页磁贴、影视/直播/音乐/相册、语音、音频输出、遥控器按键。

## 3. 回滚步骤（目标 10 分钟内）

### 第 1 步：保留现场

```bash
STAMP=$(date +%Y%m%d-%H%M%S)
DEST=/tmp/fnos-desktop-incident-$STAMP
mkdir -p "$DEST"
cp -a /vol1/@appconf/fnos-desktop "$DEST/conf" 2>/dev/null || true
cp -a /vol1/@appdata/fnos-desktop/backup "$DEST/backup" 2>/dev/null || true
cp -a /vol1/@appdata/fnos-desktop/runtime/logs "$DEST/logs" 2>/dev/null || true
```

面板的「诊断日志」页可查看最近安装日志和状态；应用中心也有本次安装日志，排障时一并保留。不要先清空配置或删除 `runtime/`。

### 第 2 步：停止桌面

在面板「桌面控制」点「关闭桌面」，或由应用中心停止应用。确认桌面进程不再运行后再换包。

### 第 3 步：通过应用中心安装旧版 fpk

1. 浏览器打开 NAS 的飞牛 Web UI，进入「应用中心」；
2. 找到 `fnos-desktop`，选择手动安装 / 更新，上传上一版 `fnos-desktop-<版本>.fpk`；
3. 按向导完成安装并等待应用启动。包用户、路径和权限由应用中心重新创建，不需要手工执行 `dpkg` / `apt` / `systemctl`。

### 第 4 步：恢复配置（仅在旧版需要时）

旧版的 `desktop.conf` 默认会被安装回调保留。若升级后配置损坏或需要回到升级前：

```bash
# 确认属主为包用户，权限 0600，再做替换
ls -l /vol1/@appconf/fnos-desktop/desktop.conf \
      /vol1/@appdata/fnos-desktop/backup/desktop.conf.pre-upgrade
cp -a /vol1/@appdata/fnos-desktop/backup/desktop.conf.pre-upgrade \
      /vol1/@appconf/fnos-desktop/desktop.conf
```

配置里的 `panel_pwd` 是哈希，不要把旧版 root 路径下的 `/var/lib/fnos-tv/...` 文件直接搬过来；插件、语音与相册配置以 `migrate_legacy.py` 迁移后的包用户目录为准。

### 第 5 步：校验

- 应用中心显示目标版本，应用处于运行状态；
- 面板 `/api/status`：`package_mode=true`、`version` 正确、`desktop_running=true`、`deps.ok=true`；
- 电视端能进入首页、遥控器方向/OK/返回/语音正常，音频输出有设备；
- 打开影视 TV / 直播 / 音乐 TV / 相册无长时间黑屏或灰屏。

## 4. 旧 root 架构遗留文件

从旧版本（2.7.143 及以前）升级而来时，宿主上可能残留旧 root 架构的 `/var/lib/fnos-tv`、`/usr/local/apps/...`、systemd 单元或 lightdm 配置。包用户模式不会读取或修改这些路径，它们不影响新桌面运行；确认不再回滚旧版后，可由管理员按需手工清理，清理前先备份。

## 5. 回滚后仍失败

保留 `$DEST` 现场、面板日志与 `runtime/logs/desktop.log`，重新在应用中心安装当前版本或旧版本 fpk；不要用 SSH 直接改应用中心管理的包目录来绕过安装流程。
