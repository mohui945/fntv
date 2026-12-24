# 验收清单（真机逐条勾）

装到电视（fnOS + fnos-tv-desktop 2.7.144+ 包用户架构）后，按这份清单走一遍；任何一条不过都不算交付。

## A. 桌面与遥控

- [ ] 电视桌面点磁贴 → 应用全屏出现，无灰屏/黑屏超过 2 秒，无窗口边框
- [ ] 方向键 / OK / 返回 / 菜单 全部有响应；根页面按一次返回出「再按一次返回首页」，5 秒内再按立即退出（进程结束，回桌面）
- [ ] 根页面只按一次返回、之后不再按：5 秒到照样退出，不会停在「提示已消失但退不出去」的中间态
- [ ] 退出后桌面回到「显示模式」定的档位（自动档可能是 4K60，也可能是 1080p60），无残留 mpv / 无残留窗口
- [ ] 原生应用前台时音量键能加减/静音，音量条正确且与桌面样式一致（共享 `tv_volume_osd.VolumeCard` 或同款居中圆角卡片+橙色进度条）；退出后桌面音量保持
- [ ] 长按/连按方向、OK、返回只触发一次动作（X 自动重复与遥控连发已去重，直播/播放中一次返回不会连退两级）
- [ ] 播放/直播中顶栏、底栏、时钟、加载浮层不闪烁、不被 mpv 盖住（mpv 位于独立 `video_host` 子窗口最底层，无周期 raise）
- [ ] 手机遥控（18690）的方向/OK/返回/音量/语音在应用前台都生效
- [ ] 语音键（F8 或遥控语音键）仍由桌面浮层响应，应用没有抢走
- [ ] 同一应用重复点击磁贴不会出现第二个实例（flock 生效）

## B. 设置面板（应用中心）

- [ ] 应用中心状态是 `running`，有「打开」按钮（`ctl_stop=true`）
- [ ] 点「打开」直接内嵌设置页，不是空白页/新窗口
- [ ] `http://<NAS>:<port>/` 返回 200，页面无 `X-Frame-Options`
- [ ] `/api/state` 200；保存后电视端重开应用读到新配置
- [ ] 安装向导无配置项（`config_init` 空实现），全部设置只在面板

## C. fpk 生命周期与包用户

- [ ] manifest 为 `install_type=package`；`config/privilege` 为 `run-as: package`（无 root 声明）
- [ ] 安装后应用文件和进程属主是包用户，不是 root；`cmd/main start/stop/status` 可在包用户下执行
- [ ] 安装日志/面板日志可在 `$TRIM_PKGVAR/install.log`、`$TRIM_PKGVAR/panel.log` 找到；无 `/etc/systemd/system/*.service` 依赖
- [ ] 应用中心 Web UI 手动「停止」→ 面板端口 000；「启动」→ 10 秒内 200、状态 `running`
- [ ] 独立第三方 FPK 的 stop 只清理自己包用户服务；不尝试跨用户/跨包杀 `fnos-desktop` 拉起的原生实例
- [ ] 升级（版本号 +1，经 Web UI 应用中心安装/升级）后版本刷新、端口仍 200（没有 500/旧代码常驻）
- [ ] 卸载后：进程清理、磁贴消失（有会话时）、用户配置按约定保留/清理
- [ ] `bash scripts/verify_install.sh <appname> <port>` 全项 OK（无 root、无 systemctl、无 psql 查询）
- [ ] 外网：`https://<fnid>.fnos.net/app/<appname>/` 能打开（未登录时跳登录页，不 403）
- [ ] 手机遥控：局域网发现可用；切到 FN Connect 后按键仍生效（走 `/api/remote/cmd`）

## D. 打包与随包依赖

- [ ] `fnpack build` 成功；`tar -tzf` 能看到 manifest/config/cmd/两个 ICON/app.tgz
- [ ] `app.tgz` 里有 main.py、webconfig.py、webui/、bin/<appname>-run、ui/config
- [ ] `app/ui/config` 是文件，`url`/`gatewayPrefix` 的 `<appname>` 与 manifest `appname` 一致；manifest `service_port` 与 webconfig 端口一致
- [ ] 网关只通过 `ui/config` 声明；包内没有 `platform/gateway_fix.sh`、没有 `psql` 直写数据库、没有 `systemctl` 系统单元
- [ ] 原生所需 vendor 依赖已随 `app/vendor/` 打包（或复用桌面 vendor 的内部应用）；`install_init` 未在解压前检查 `vendor`
- [ ] mpv/PyQt6/ffmpeg 等通过 PATH/`FNOS_TV_VENDOR` 或本包 `vendor/` 使用，不假设系统 `/usr/bin/mpv`
- [ ] 图标 64/256 都是正方形 PNG，桌面磁贴图标与之一致
- [ ] 入口在 `config/resource` 声明且入口壳自定位到 `TRIM_APPDEST`；磁贴 `cmd` 可执行；不写死 `/usr/local/apps` 或 `/home/<user>`

## E. 语音能力（声明式，桌面 ≥ 2.5.0；不接语音可跳过）

- [ ] 磁贴条目里有 `voice`：在桌面运行时内读 `/usr/local/share/fnos-tv/tv_apps.json`（宿主 `$TRIM_PKGVAR/runtime/share/fnos-tv/tv_apps.json`）能看到本应用
- [ ] `fnos-tv-voice-register list` 能查到本应用（或面板接口返回包含本应用）；卸载后 `list` 里没了、磁贴也没了
- [ ] 桌面没装/被卸/包用户无权限时：`register`/`remove` 带 `|| true`，只在日志留记录，装包不失败
- [ ] 点名搜索：控制口灌 `<关键词>搜<词>` → 桌面日志（`$TRIM_PKGVAR/runtime/logs/desktop.log` 或 `$TRIM_PKGVAR/panel.log`）出现 `[voice] 命中声明：{'app': '<本应用>', 'op': 'search', ...}`，随后 `[tv] 启动原生应用: <cmd> ... '<词>'`
- [ ] `cmd` 必须是可执行文件本身：写成 `"/bin/bash /x.sh"` 会 `not found`（启动器按「一个可执行 + 参数」拉起）
- [ ] 声明了 `socket` 的：应用已在跑时再喊一次 → 同一个窗口换内容、PID 不变（不是杀掉重开）
- [ ] 声明了 `roam` / `pages.<名>` 的：说那整句 → 落到对应状态，查询词不被带进去（`query` 为空）
- [ ] 内置三应用没被抢走：`播放赵传的歌曲` → 音乐tv；`我的收藏` → 收藏页；`随便放首歌` → 随机漫游

灌文本自检（不用麦克风，走同一条分发链路；在桌面包用户/运行时内，uid 用当前 `os.getuid()`）：

```bash
python3 - <<'PY'
import os, socket, json
s = socket.socket(socket.AF_UNIX)
s.connect("/tmp/fnos-tv-ctl-%d" % os.getuid())
s.sendall((json.dumps({"t": "voice_text", "text": "红果搜霸道总裁"}, ensure_ascii=False) + "\n").encode())
print(s.recv(4096).decode())
PY
```

看结果：`$TRIM_PKGVAR/runtime/logs/desktop.log` 里 `[voice] 命中声明`（路由对不对）、
`[tv] 启动原生应用`（命令行对不对）；走 socket 落地成功的还有
`[voice] <应用> 落地 '...' -> ok=True title='...'`，失败是 `ok=False reason='...'`。

## F. 显示与缩放（桌面 ≥ 2.5.1）

- [ ] 自动档位对得上硬件：`curl -s http://127.0.0.1:18620/api/display` 里 `current` 应等于 `auto`
      （4K60 屏 → `3840x2160`；只有 4K30 的电视 → `1920x1080`；4:3 老屏 → 显示器 preferred）
- [ ] 是启动器自己定的档，不是碰巧：`$TRIM_PKGVAR/runtime/logs/desktop.log` 有 `[tv] 显示模式` 的
      `旧档 -> 新档（原因）`；已经在目标档时没有这一行属正常（不重复 modeset）
- [ ] 面板「显示模式」四块都有值：当前档位 / 自动会选什么 / 可选档位列表 / 应用按钮
- [ ] 面板选某一档 → 屏幕当场变；运行时内 `/usr/local/share/fnos-tv/display.json`
      （宿主 `$TRIM_PKGVAR/runtime/share/fnos-tv/display.json`）的 `mode` 就是刚选的
- [ ] 重启桌面后仍按面板存的档位走（手动档位不会被「自动」覆盖）
- [ ] 4K60 上进原生应用不再黑一下换分辨率：桌面日志中 `[tv] 播放模式` 应为空
- [ ] 应用内比例与桌面一致：1080p 与 4K 各截一张图，缩到同宽后占比相同
- [ ] 应用开着时用面板切档 → 面板回「xxx 还开着，退出重进才会排满新屏幕」，不是静默错位
- [ ] （有条件）21:9 / 4:3 屏：界面不拉伸变形，取 16:9 档或显示器 preferred

## G. 桌面接口鉴权（桌面 ≥ 2.7.83）

- [ ] `tv_tile.py --list` 不带登录态回 401，带 `--password <面板密码>` 或
      `--cookie "fdpwd=..."` 能列出磁贴
- [ ] 写磁贴后面板 GET 与桌面首页都看到同一条（`--merge-json` 没把别的 native 顶掉）
- [ ] 本机口令文件在桌面运行时内 `/var/lib/fnos-tv/shared/local.token`
      （宿主 `$TRIM_PKGVAR/runtime/var/lib/fnos-tv/shared/local.token`）为 `0640`、属主 `fnos-desktop`、
      属组与桌面用户主组/`AppUsers` 规则一致；用包用户身份能读到
- [ ] 带 `X-FNTV-Local: <token>` 调 `POST /api/app-start {"pkg":"..."}` 不再是 401
- [ ] 未登记的 `/api/*` 回 404（不是 200），说明权限表闸生效
- [ ] 若应用页面里嵌了 8765：`GET /`、`/index.html`、`/player.html` 都应回 410，不能当页面用