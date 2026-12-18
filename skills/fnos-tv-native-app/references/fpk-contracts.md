# fnOS fpk 打包与生命周期契约

以下全部是实测结论（fnpack v1.3.3，fnOS 1.x，2026 年验证），照做可少踩一周的坑。

## 1. 包结构

```
<appname>.fpk  (tar.gz)
├── manifest
├── config/
│   ├── privilege            # run-as: root|package
│   └── resource             # usr-local-linker 等
├── cmd/                     # 9 个生命周期脚本（可执行）
│   ├── main  install_init  install_callback
│   ├── upgrade_init  upgrade_callback
│   ├── uninstall_init  uninstall_callback
│   └── config_init  config_callback
├── ICON.PNG                 # 64x64
├── ICON_256.PNG             # 256x256
└── app.tgz                  # 解到 $TRIM_APPDEST（程序根）
```

`app.tgz` 里的内容就是安装目录的根：`main.py`、`webconfig.py`、`webui/`、`bin/`、`assets/`、
`platform/`、`ui/`。**注意 `app/ui/config` 必须是一个「文件」**，做成目录 fnpack 会报
`is a directory` 并拒绝打包。

## 2. manifest 字段

| 字段 | 说明 | 本类应用取值 |
|------|------|--------------|
| `appname` | 唯一 ID，`/usr/local/bin` 软链、端口、unit 都用它 | 例 `fn-music-tv` |
| `version` | 版本号，应用中心据此判断升级 | `1.1.8` |
| `display_name` | 应用中心/桌面显示名 | `音乐TV` |
| `desc` | 一行描述 | 说明「设置都在面板」 |
| `platform` | `x86` | `x86` |
| `source` | `thirdparty` | `thirdparty` |
| `maintainer` / `distributor` | 作者 | 你的名字 |
| `ctl_stop` | **true 才会出现「打开」按钮**；false 状态恒为 `nostart`，只有「卸载」 | `true` |
| `checkport` | 打开前检查 `service_port` | `true` |
| `install_type` | `root` 装到 `/usr/local/apps/@appcenter/<appname>`；`package` 装到 `/vol1/@appcenter/<appname>` | `root` |
| `service_port` | 应用中心点图标要打开的 Web 端口 | 与 `ui/config.port` 一致 |
| `desktop_uidir` | 应用中心 iframe 配置目录 | `ui` |
| `desktop_applaunchname` | 对应 `ui/config` 里 `.url` 的 key | `<appname>.Application` |
| `os_min_version` | 最低系统版本 | `1.2.0` |
| `changelog` | 更新说明 | 中文一句话 |

`manifest.checksum` 由 `fnpack build` 自动写（app.tgz 的 md5），**不要手工维护**。

## 3. 运行身份：`config/privilege` 的 `run-as` 才是关键

```json
{"defaults": {"run-as": "root"}}
```

- `install_type=root` 只决定**安装路径**，不改生命周期脚本的运行身份。
  实测：只改 `install_type=root` 时，`install_callback` 仍以 `uid=977`（包用户）运行，
  `systemctl` 全失败，日志里只有 `WARN 非 root…`。
- 加 `run-as: root` 后，`install_callback`/`cmd/main` 都是 `uid=0 user=root`，才能写
  `/etc/systemd/system`、才能 `systemctl stop` 掉别的服务、才能杀桌面用户的进程。
- 代价：安装目录归 root，必须 `chmod -R a+rX` 让电视桌面用户能读能执行。

## 4. `config/resource` 与 `/usr/local/bin` 软链

```json
{"usr-local-linker": {"bin": ["bin/<appname>-run"]}}
```

- 非 root 安装时它会在 `/usr/local/bin/<appname>-run` 建软链，磁贴 `cmd` 指这个稳定路径。
- **root 安装时实测不一定生效**（`WARN /usr/local/bin/<appname>-run 不存在`）。所以
  `install_callback` 要把磁贴 `cmd` 退到真实路径 `<APPDEST>/bin/<appname>-run`，
  入口壳自己必须 `readlink -f $0` 自定位，不能写死安装路径。
- `/usr/local/bin` 里**不能事先存在同名普通文件**：usr-local-linker 建软链会失败并整体
  回滚安装（报 `readlink … invalid argument`）。迁移旧手工部署时先备份删除旧文件。

## 5. cmd 生命周期

| 脚本 | 何时 | 本类应用要做的事 |
|------|------|------------------|
| `install_init` | 安装前 | 检查 python3 / PyQt6，缺了写 `$TRIM_TEMP_LOGFILE` 并 `exit 1` |
| `install_callback` | 文件落地后（root） | `chmod a+rX`、渲染并 `systemctl restart` 网页单元、建目录软链、注册磁贴 |
| `upgrade_init` | 升级前 | 记日志即可 |
| `upgrade_callback` | 升级后 | 直接 `exec install_callback`（同一套重置） |
| `uninstall_init` | 卸载前（root） | 停/删单元、杀电视端实例与播放器、删目录软链 |
| `uninstall_callback` | 卸载后 | 摘磁贴（保留 `~/.config/<appname>`） |
| `config_init/callback` | 安装向导 | 本类应用无向导项，`exit 0` |
| `main` | 应用中心 打开/停止/启动 | `start/stop/status` 三态，见下 |

可用环境变量（系统注入）：`TRIM_APPDEST`（安装目录）、`TRIM_PKGVAR`（`/var/apps/<appname>/var`）、
`TRIM_TEMP_LOGFILE`（安装期错误回显文件）、`TRIM_APPVER`/`TRIM_OLD_APPVER`。

### `cmd/main` 的三条硬规则（实测）

1. **start 必须轮询端口**：`systemctl start` 返回到端口 listen 有 1~2 秒延迟，
   立刻 `curl` 判定会把正常启动误判失败（应用中心显示 stopped，但服务其实在跑）。
2. **stop 的「已停」判据是 HTTP 200**，不是 `curl -sf`（500 也是「连上了」，会把坏状态
   当成 down，导致误报 stop ok）。停止后再探 200，仍 200 就 `exit 1`。
3. **stop 要停两处**：`systemctl stop <appname>-web.service` + 杀电视端实例
   （优先 `/tmp/<appname>-run.pid`，再按「安装目录/main.py」精确 cmdline 兜底），
   有播放器（mpv）的再按应用声明的 pattern 兜底。杀之前先 `TERM`、等 1 秒再 `KILL`。
4. **stop 还要杀「不归 systemd 的孤儿」**：`start` 里如果留了 runuser/`&` 兜底拉起分支，
   那条进程不在 systemd 管辖内，`systemctl stop` 管不到它，端口一直 200，stop 判
   「web still up」就 `exit 1`，应用中心直接报 **10350**（实测音乐TV 1.1.16 踩过）。
   兜底：stop 里按 `pgrep -f "webconfig\.py .*--port ${PORT}"` 再 `TERM`→`KILL` 一遍；
   `start` 开头先 `web_up` 命中就 `exit 0`（幂等），别重复拉起造成双进程抢端口。

## 6. 应用中心面板（`ui/config`）

```json
{
  ".url": {
    "<appname>.Application": {
      "title": "音乐TV",
      "icon": "images/icon_{0}.png",
      "type": "iframe",
      "protocol": "http",
      "port": "18630",
      "url": "/",
      "allUsers": false,
      "control": {"accessPerm": "editable"}
    }
  }
}
```

- `type=iframe` + `port`：在应用中心/桌面点图标直接**内嵌**打开设置页（不弹新窗口），
  这就是「把设置面板挂到应用中心」的官方形态。
- 页面必须允许被 iframe：**不要发 `X-Frame-Options` / `frame-ancestors`**。
- `manifest.service_port` 必须等于这里的 `port`，否则「打开」按钮指向空端口。
- `allUsers: false`：只对电视桌面登录用户可见（设置本身就要写这个用户的配置）。

## 7. 网页设置服务的实现契约

- 端口：建议 `18630-18699`。避开桌面已占的：18620 面板、18632 语音声明、18690/18691 遥控与发现，以及 8765 直播后端、8766 相册、8767 光鸭、8768 文件管理。语音识别 ASR 走 unix socket（`/tmp/fnos-tv-asr-<uid>.sock`）不占端口；旧号 18765、18631（音乐TV 设置，2.7.107 退役）不要再用，端口唯一权威是桌面包 `app/lib/fntv_contracts/ports.py`。
- 健康检查：`GET /api/state` 返回 200 JSON（`cmd/main` 与入口壳都靠它判断在不在）。
- 保存：`POST /api/save`；测试连接：`POST /api/test`；其它按业务扩展。
- CSRF：GET 首页下发 `Set-Cookie`，POST 必须校验（模板见本技能 `assets/web-config/webconfig_skeleton.py`）。
- 配置落盘：与电视端进程**同一份** `~/.config/<appname>/config.json`，保存后电视端重启即生效。
- 只用标准库（`http.server`）即可，不需要额外依赖；`getsockopt` 端口占用要显式报错。
- systemd 单元用 `restart` 启动，**绝不能用 `enable --now`**：对已在运行的旧进程它是 no-op，
  升级后新单元指向新路径、旧进程还跑旧路径，表现就是「装完端口一直 500」。

## 8. 统一网关注册（要让 FN Connect / 手机外网访问，必做）

局域网走 `service_port` 就够；**外网（FN Connect、手机 App 远程）第三方应用要登记成「socket 网关式」**
（实测红果TV、夸克网盘、光鸭都这样登记；桌面自身的 18620 面板在 2.7.76 起改回裸端口 + 明文 http 注册，
见桌面 `cmd/gateway_fix.sh`，不要照抄它去写第三方应用）。
不注册的表现：局域网 `http://NAS:<port>/` 正常，外网 `/app/<appname>/` 一律 403——极难发现。

### 8.1 应用要提供什么

1. 在安装目录下监听 **Unix socket `<APPDEST>/app.sock`**（HTTP over Unix socket，`chmod 0666`），
   与 TCP `service_port` 同时提供同一套路由（局域网 TCP、外网 socket）。
2. 路由要剥统一网关带过来的前缀：`/app/<appname>/api/x` 到你这儿仍是
   `/app/<appname>/api/x`（trim_http_cgi 只剥 Host 不剥 Path）。启动时定
   `PATH_PREFIX=/app/<appname>`，`path = path[len(prefix):] or "/"`。
3. 页面内所有请求用**相对路径**（或注入前缀），否则外网 404。

### 8.2 两个库都要写（appcenter 与 trim_sac）

```bash
SOCK="${APPDEST}/app.sock"
su - postgres -c "psql -d appcenter -v ON_ERROR_STOP=1" <<SQL
UPDATE app_service SET
  url = '://\${host}/app/<appname>/',
  default_url = '://\${host}/app/<appname>/',
  gateway_socket = '${SOCK}',
  gateway_prefix = '/app/<appname>'
WHERE service_name = '<appname>.Application';
SQL
su - postgres -c "psql -d trim_sac -v ON_ERROR_STOP=1" <<SQL2
UPDATE entry SET
  state = 'running',
  gateway_socket = '${SOCK}',
  gateway_prefix = '/app/<appname>',
  url = '{"path":"/app/<appname>/"}'::jsonb
WHERE service_name = '<appname>.Application';
SQL2
```

- `appcenter.app_service`：应用中心界面显示的地址；
- `trim_sac.entry`：**网关 trim_http_cgi 真正查的表**；只写前者，外网照样 403。

### 8.3 必须写三次，否则会被应用中心改回去（实测）

应用中心在**安装 / 升级 / 重扫**收尾时会把这两行重建成「端口式」：`gateway_socket` 清空、
`url` 变 `http://host:<port>/`。所以：

1. `install_callback` 写一次；
2. `upgrade_callback` 也写一次（不能只抄 install 那份，历史上就是漏这里导致「当天能用、第二天 403」）；
3. 常驻进程启动后**延迟 15 秒再写一次**（排在应用中心收尾之后），并在每次 `cmd/main start` 时
   幂等校验（只在 `gateway_socket` 为空时补）。

模板：`assets/fpk-template/platform/gateway_fix.sh`（`install_callback` 已调用）。

### 8.4 排查

```bash
ss -xl | grep app.sock                                   # socket 是否在监听
su - postgres -c 'psql -d trim_sac -Atc "select service_name,state,gateway_socket,gateway_prefix from entry where service_name='"'"'<appname>.Application'"'"'"'
curl -s http://127.0.0.1:<port>/api/state                # 局域网 TCP
curl -s https://<fnid>.fnos.net/app/<appname>/api/state   # 外网（需面板密码 Cookie）
```

## 9. 安装/升级/卸载（命令行验证）

```bash
appcenter-cli install-fpk /tmp/<appname>.fpk     # 首次安装
appcenter-cli list | grep <appname>              # 看 running/stopped
appcenter-cli stop|start <appname>               # 等价应用中心按钮
appcenter-cli uninstall <appname>                # 同 appname 已装时，升级必须先卸载
```

- CLI 对**同 appname 已安装**只提示 installed，不做覆盖升级；Web UI 应用中心的「升级」可以。
- 包里有 `wizard/config` 时 CLI 安装必须带环境文件，否则报 `[Error]Something wrong with
  environment variables.`（看着像包坏了，其实是缺向导输入）：
  `printf 'wizard_port=18600\nwizard_savedir=\n' > /tmp/a.env && appcenter-cli install-fpk /tmp/<appname>.fpk -e /tmp/a.env`。
  Web UI 安装是填表单，没这个问题。
- 打包脚本里 `go build` 要带 `-buildvcs=false`：包内 `.git` 属主不是当前构建用户时会
  `error obtaining VCS status: exit status 128`，整个构建停在第一步。
- 本地验证用 `fnpack build --nosign`；正式分发给用户前再 `fnpack cert import` 签名。
- 装完用 `scripts/verify_install.sh <appname> <port>` 跑五项验收（状态/unit/200/停止 000/启动 200）。

## 10. 高频坑（按出现频率排序）

1. `ctl_stop=false` → 永远没有「打开」按钮，状态恒 `nostart`。
2. 只改 `install_type=root` → `cmd/install_callback` 仍是包用户，`systemctl` 无效。
3. `enable --now` 不重启旧进程 → 升级后 500；必须 `restart`。
4. start 立刻判端口 → 假失败；必须 10 秒轮询。
5. `curl -sf` 判 stop → 把 500 当 down；必须判 HTTP 200 / 000。
6. 入口壳写死 `/vol1/@appcenter/...` → root 安装后路径变 `/usr/local/apps/@appcenter/...`，
   真机报 `can't open file .../main.py`；必须 `readlink -f` 自定位。
7. `app/ui/config` 做成目录 → fnpack 拒绝。
8. 磁贴写回不带 `--merge-json` → 原生磁贴被「去重」后真删。
9. 在 `/usr/local/bin` 留同名旧文件 → usr-local-linker 建链失败、安装回滚（code 10268）。
10. 应用里 `XGrabKeyboard` → 遥控 xdotool 事件投递异常、桌面回不去。
11. 只做 `service_port` 不做 `app.sock` + 两库登记 → 局域网正常、FN Connect 外网一律 403。
12. 手机遥控「局域网能用、外网不能用」→ 正常现象：18690 不对外，外网必须走面板
    `/api/remote/*`（见 `references/platform-contracts.md` 第 8 节）。
