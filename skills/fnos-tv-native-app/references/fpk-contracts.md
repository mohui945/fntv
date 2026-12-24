# fnOS fpk 打包与生命周期契约

以下为 fnOS 包用户模式（`run-as: package`）的当前约定，已对齐 fnos-tv-desktop 2.7.144+（验证基线 2.7.215，fnpack v1.3.3）。

**先记住三条底线：**
1. `install_type=package`、`config/privilege` `run-as: package`；**不要 root，不要 apt，不要写 `/etc`、`/usr/local`、`/var/lib`**。
2. 运行依赖随包 `app/vendor/` 提供（或由 fnos-tv-desktop 随包提供）；不要假设系统有 PyQt6、mpv、cage、PulseAudio。
3. 外网网关只通过 `ui/config` 的 `gatewaySocket`/`gatewayPrefix` 声明；**禁止 `psql` 直写 `appcenter`、`trim_sac` 内部表**。

## 1. 包结构

```
<appname>.fpk  (tar.gz)
├── manifest
├── config/
│   ├── privilege            # {"defaults":{"run-as":"package"}}
│   └── resource             # usr-local-linker 声明
├── cmd/                     # 生命周期脚本（可执行）
│   ├── main  install_init  install_callback
│   ├── upgrade_init  upgrade_callback
│   ├── uninstall_init  uninstall_callback
│   └── config_init  config_callback
├── ICON.PNG                 # 64x64
├── ICON_256.PNG             # 256x256
└── app.tgz                  # 解到 $TRIM_APPDEST（程序根）
```

`app.tgz` 解出后的根目录包含：`main.py`、`webconfig.py`、`webui/`、`bin/`、`assets/`、`ui/config`，
以及可选的 `vendor/`。**注意 `app/ui/config` 必须是一个「文件」**，做成目录 fnpack 会报 `is a directory`。

## 2. manifest 字段

| 字段 | 说明 | 本类应用取值 |
|------|------|--------------|
| `appname` | 唯一 ID，安装目录/端口/包用户相关 | 例 `fn-xxx-tv` |
| `version` | 版本号，应用中心据此判断升级 | `0.1.0` |
| `display_name` | 应用中心/桌面显示名 | 例 `某某TV` |
| `desc` | 一行描述 | 说明「设置都在面板」、依赖随包提供 |
| `platform` | `x86` | `x86` |
| `source` | `thirdparty` | `thirdparty` |
| `maintainer` / `distributor` | 作者 | 你的名字 |
| `ctl_stop` | **true 才会出现「打开」按钮**；false 状态恒为 `nostart`，只有「卸载」 | `true` |
| `checkport` | 打开前检查 `service_port` | `true` |
| `install_type` | **`package`**：装到 `/vol1/@appcenter/<appname>`；旧的 `root`（`/usr/local/apps/@appcenter`）已废弃 | `package` |
| `service_port` | 应用中心点图标/健康检查用的 Web 端口 | 与 webconfig 默认端口、`cmd/main` 一致 |
| `desktop_uidir` | 应用中心 iframe 配置目录 | `ui` |
| `desktop_applaunchname` | 对应 `ui/config` 里 `.url` 的 key | `<appname>.Application` |
| `os_min_version` | 最低系统版本，统一网关与新应用中心要求 `≥1.1.3100` | `1.1.3100` |
| `changelog` | 更新说明 | 中文一句话 |

`manifest.checksum` 由 `fnpack build` 自动写（`app.tgz` 的 md5），**不要手工维护**。

## 3. 运行身份：一律包用户

```json
{
  "defaults": { "run-as": "package" },
  "join-groups": ["video", "render", "audio", "input"]
}
```

- 生命周期脚本（`cmd/*`）、应用中心面板、网页设置服务都以本应用包用户运行；当前桌面包的包用户名为
  `fnos-desktop`（不同机器 uid 可能不同，不要写死 uid）。`join-groups` 按需保留，不需要的组可删。
- **旧文档里的 `run-as: root`、`systemctl`、`chown`、写 `/etc/systemd/system` 全部失效**：包用户没有权限，
  即使旧版本安装时看似成功，也会在官方商店合规/新机复现失败。
- 包用户 HOME 可能是 `/vol1/@apphome/<appname>`（桌面包是 `/vol1/@apphome/fnos-desktop`），
  `/home/<user>` 可能不存在。用 `TRIM_PKGHOME` / `os.path.expanduser("~")`，不要拼 `/home/<user>`。

### 典型路径（宿主真实目录）

| 用途 | 环境变量 | 宿主常见路径 |
|------|----------|--------------|
| 程序安装目录 | `TRIM_APPDEST` | `/vol1/@appcenter/<appname>`（稳定入口 `/var/apps/<appname>/target`） |
| 运行数据/日志 | `TRIM_PKGVAR` | `/vol1/@appdata/<appname>`（稳定入口 `/var/apps/<appname>/var`） |
| 配置 | `TRIM_PKGETC` | `/vol1/@appconf/<appname>`（稳定入口 `/var/apps/<appname>/etc`） |
| 家目录 | `TRIM_PKGHOME` / `HOME` | `/vol1/@apphome/<appname>` |
| 临时错误回显 | `TRIM_TEMP_LOGFILE` | 安装期由系统注入 |

路径一律优先从环境变量取；兼容旧机器时才回退 `/var/apps/<appname>/target|var|etc`。不要写死 `/usr/local`。

## 4. `config/resource` 与稳定入口

```json
{
  "usr-local-linker": {
    "bin": ["bin/<appname>-run"]
  }
}
```

- 包安装由应用中心处理 `usr-local-linker`，可在 `/usr/local/bin/<appname>-run` 形成稳定入口；
  入口壳必须 `readlink -f` 自定位，磁贴 `cmd` 用 `<TRIM_APPDEST>/bin/<appname>-run` 或稳定入口。
- `/usr/local/bin` 里**不能预先存在同名普通文件**，否则 link 失败、安装可能整体回滚。
- **不要**在 `install_callback` 里 `ln -s` 到 `/usr/local/bin`、`/usr/local/share`；这些目录归系统/桌面包。
- 图标只能放应用自己的 `app/assets/icon.png`；桌面磁贴图标由桌面面板按 API 注册，不要复制到 `/usr/local/share/fnos-tv`。

## 5. `cmd` 生命周期（包用户，无 systemd）

| 脚本 | 何时 | 本类应用要做的事 |
|------|------|------------------|
| `install_init` | 安装前，**app.tgz 解压前** | 只检查宿主基础项（如 `python3`）；**不能检查 `$APPDEST/vendor`**（还没解压）；不判断 PyQt6/mpv 等随包项 |
| `install_callback` | 文件落地后（包用户） | `mkdir -p $TRIM_PKGVAR $TRIM_PKGETC $TRIM_PKGHOME`；chmod 自己目录；复制 `tv_tile.py` 到 `TRIM_PKGVAR`；尝试登记磁贴（失败只记日志，不失败）；需要时调用 `fnos-tv-voice-register || true` |
| `upgrade_init` | 升级前 | 记日志即可 |
| `upgrade_callback` | 升级后 | `exec install_callback`（幂等）；如 webconfig 在跑，先停旧进程再让应用中心 `cmd/main start` 拉新 |
| `uninstall_init` | 卸载前（包用户） | 停掉自己包用户的 webconfig（按 pidfile）；不要 `systemctl`/`pkill` 别的用户进程 |
| `uninstall_callback` | 卸载后 | 尝试摘磁贴（有登录态时；失败 `|| true`）；用户配置按产品约定保留或清理 |
| `config_init/callback` | 安装向导 | 本类应用无向导项，`exit 0` |
| `main` | 应用中心 打开/停止/启动 | `start/stop/status` 三态；包用户直接管理 webconfig 进程与端口 |

### `cmd/main` 三条硬规则（无 systemd 版）

1. **start 必须轮询端口**：后台拉起 `webconfig.py` 后，端口 listen 有 1~2 秒延迟，立刻 `curl` 会误判失败。
   用 `setsid ... &`（或 `nohup`）+ pidfile；不要依赖 `/etc/systemd/system` 或 `systemctl`。
2. **stop 的「已停」判据是 HTTP 200**，不是 `curl -sf`（500 也是连上了）。停止后再探 200，仍 200 就 `exit 1`。
3. **stop 只停自己包用户的进程**：优先 pidfile 里的 PID，其次精确 cmdline 匹配本应用目录下的 `webconfig.py`；
   先 `TERM`、等 1 秒再 `KILL`。**独立第三方 FPK 不能用 `pgrep` 杀桌面用户 `fnos-desktop` 拉起的原生实例**
   （无权限，也不应跨包）；需要退出原生端时走应用自己的控制 socket/HTTP 退出接口。
   若应用作为桌面包内置应用分发，则由 fnos-desktop 的 `fnos_tv_bundle.py` 统一管理进程组与播放器。

`cmd/main` 的参考实现见 `assets/fpk-template/cmd/main`：只管理 `$TRIM_APPDEST/webconfig.py`，
用 `TRIM_PKGVAR/webconfig.pid` 记录进程，不申请 root；如果被 root 调起，应主动降权回包用户再执行。

## 6. 应用中心面板（`ui/config`）与统一网关

`app/ui/config` 是一个 JSON 文件，声明应用中心内嵌面板与网关入口：

```json
{
  ".url": {
    "<appname>.Application": {
      "title": "<显示名>",
      "icon": "images/icon_{0}.png",
      "type": "iframe",
      "protocol": "",
      "url": "/app/<appname>/",
      "gatewaySocket": "app.sock",
      "gatewayPrefix": "/app/<appname>",
      "allUsers": false,
      "control": { "accessPerm": "editable" }
    }
  }
}
```

- `type=iframe` + `port`/`service_port`：应用中心点图标内嵌打开；页面必须允许被 iframe 嵌入（不发 `X-Frame-Options`）。
- **FN Connect 外网**：应用同时监听 TCP `service_port` 和 Unix socket `<TRIM_APPDEST>/app.sock`，
  由 `ui/config` 的 `gatewaySocket`/`gatewayPrefix` 声明；应用中心读取配置后自动写内部表。
- **不要再写 `platform/gateway_fix.sh`，不要 `su - postgres ... psql` 改 `appcenter.app_service` / `trim_sac.entry`，
  不要 root 重启平台网关**：2.7.140 起桌面包已移除直写数据库，官方商店也会按越权/内部接口拒绝。
- 统一网关会保留 `/app/<appname>` 前缀，webconfig 需剥掉前缀后再路由（模板已处理）。
- socket 权限建议 `0600`（网关进程以 root 连入即可）；不要 0666 把面板暴露给同机任意用户。
- 修改 `ui/config` 后需升级/重装应用包让应用中心重新读取；不要手改应用中心数据库。

## 7. 随包 vendor 与依赖契约

当前 fnos-tv-desktop 2.7.144+ 不再通过 apt 安装运行依赖；桌面包 `app/vendor/` 内置：
`cage`、`Xwayland`、`PyQt6`、QtWebEngine、`mpv`、PulseAudio/pactl、X11 工具、ffmpeg、websockets 等，
由 `app/server/fnos_tv_bundle.py` 的 `package_env()` 注入 `PATH`、`LD_LIBRARY_PATH`、`PYTHONPATH`、
`QT_PLUGIN_PATH`、`QTWEBENGINE*`、`PULSE_CLIENTCONFIG`、`WLR_XWAYLAND` 等。

- **当前活动依赖台账**：`app/lib/fntv_contracts/deps.py`（硬依赖 9 项：`python3`、`bwrap`、`mpv`、`pyqt6`、
  `qtwebengine`、`display-session`、`x11-tools`、`pulseaudio`、`alsa-utils`；软依赖含 `pypinyin`、`espeak-ng`、
  `voice-py`、`websockets`、`ffmpeg` 及宿主可选 `python3-xlib`/`cryptography`/`numpy`）。
- **旧 apt 包名单**只在 `app/lib/fntv_contracts/legacy_apt.py` 保留，用于卸载清理；不要再往 `deps.py`
  添加 `apt-get install` 项，也不要在修复提示里叫用户 `apt-get install`。
- 自检实现 `app/server/panel_deps.py` 支持 `kind=vendor`（一组路径存在/可执行）、`kind=bundle`、
  `kind=sys-py`；缺失时提示“重新安装当前应用包”，不是装系统包。
- 独立第三方 FPK：PyQt6/mpv 等同样要随自己的 `app/vendor/` 打包，并在 `bin/<appname>-run` 中前置注入；
  不要假设桌面包的 vendor 对其他包用户可见。桌面包内置原生应用（影视TV/直播/音乐TV）直接复用桌面 vendor。
- 调用 mpv 用 PATH 查找（launcher 已前置 `vendor/bin`，并会把部分随包工具覆盖到 `/usr/bin/<tool>`），
  不要在代码里写死 `/usr/bin/mpv`；`pactl`、`ffmpeg`、`xdotool` 同理。
- `install_init` 在 app.tgz 解压前执行，不能检查 `$TRIM_APPDEST/vendor`；安装后校验放在 `install_callback`
  或启动自检中。`bwrap` 是否随包/可执行也应在解压后检查（新装包若缺 bwrap，安装包直接失败，不要等启动时才报错）。

## 8. 构建、安装、验证

构建（在应用仓库根目录）：

```bash
bash scripts/build_fpk.sh              # 产物 dist/<appname>.fpk
bash scripts/build_fpk.sh --out /tmp/x
```

- `app/ui/config` 保持文件；未配开发者证书时 `fnpack build --nosign` 仅用于本地验证，正式分发再导入证书。
- 不要手工改 `manifest.checksum`；`fnpack` 自动生成。

安装（按用户规则）：

- **测试安装必须从 Web UI 进入应用中心 → 手动安装 → 从 NAS 选择 fpk**；禁止 SSH `dpkg -i`、
  禁止用 `appcenter-cli install-fpk` 绕过 Web UI。
- 升级到同 appname 新版本可在应用中心 UI 执行升级/覆盖安装；等待后台解压完成，核对
  `/var/apps/<appname>/manifest` 版本后再验功能。
- 安装失败时看 `/var/log/trim_app_center/info.log` 和 `$TRIM_PKGVAR/install.log`（宿主常见 `/vol1/@appdata/<appname>`）。

装后自检：

```bash
bash scripts/verify_install.sh <appname> <port>
```

检查项：manifest 版本、进程/文件归属是包用户而非 root、HTTP 200、`/api/state` 200、`app.sock` 存在；
不调用 `systemctl`、不查 `psql`、不需要 root。应用中心「停止/启动」在 Web UI 操作后再看端口与进程。

## 9. 实测坑

1. **只改 `install_type=root` 不改 privilege** → `cmd` 仍是包用户，旧文档的 `systemctl` 全失败。
   现在反过来：**全部用 `package` + 包用户**，不要再用 root 方案。
2. **在 `install_init` 检查 `$APPDEST/vendor/bin/bwrap`** → 此时 app.tgz 还没解压，必然误报缺 bwrap。
   随包 bwrap 在 `install_callback`/启动时校验，打包脚本做必检。
3. **入口壳写死 `/usr/local/apps/@appcenter/<app>` 或 `/usr/local/bin`** → 包用户安装路径变
   `/vol1/@appcenter/<app>`，升级后直接找不到 `main.py`；必须 `readlink -f` 自定位 + `TRIM_APPDEST`。
4. **在 `/usr/local/bin` 留同名旧普通文件** → `usr-local-linker` 建链失败、安装回滚。
5. **`su - postgres ... psql` 写 appcenter/trim_sac** → 2.7.140+ 已移除，官方商店禁止；改用 `ui/config` 声明网关。
6. **写死 `/home/<appuser>`** → 包用户 HOME 是 `/vol1/@apphome/<app>`，`/home/<appuser>` 可能不存在；
   配置用 `TRIM_PKGETC` / `TRIM_PKGHOME`。
7. **用 `systemctl cat <app>-web.service` 排查** → 当前包用户模式没有 root systemd unit（桌面包只在 bwrap 内
   提供最小 `systemctl --user` 兼容 shim 管理内部服务）；请改看 `$TRIM_PKGVAR/panel.log`、`runtime/logs/desktop.log`。
8. **安装回调里直接注册磁贴/语音并让失败中断安装** → 包用户没有面板登录态、无权写桌面包文件；
   `tv_tile.py --password/--cookie` 需要用户态会话，注册失败应 `|| true` 并留日志，稍后登录面板补登记。
9. **独立第三方包尝试 `pgrep -u fnos-desktop` 杀桌面端进程** → 无权限；包用户 stop 只停自己包用户服务，
   原生端退出用应用自己的控制 socket/HTTP 接口。
10. **`~/.config/<app>` 在第三方包里被网页端和桌面端同时读写** → 两者可能属于不同包用户，HOME 不同；
    改用 `TRIM_PKGETC` 下双方可读的配置路径，或由原生端调 webconfig 本机接口读取。