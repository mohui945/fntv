# 验收清单（真机逐条勾）

装到电视（fnOS + fnos-tv-desktop）后，按这份清单走一遍；任何一条不过都不算交付。

## A. 桌面与遥控

- [ ] 电视桌面点磁贴 → 应用全屏出现，无灰屏/黑屏超过 2 秒，无窗口边框
- [ ] 方向键 / OK / 返回 / 菜单 全部有响应；根页面按一次返回出「再按一次返回首页」，5 秒内再按立即退出（进程结束，回桌面）
- [ ] 根页面只按一次返回、之后不再按：5 秒到照样退出，不会停在「提示已消失但退不出去」的中间态
- [ ] 退出后桌面回到「显示模式」定的档位（自动档可能是 4K60，也可能是 1080p60），无残留 mpv / 无残留窗口
- [ ] 原生应用前台时音量键能加减/静音，音量条正确；退出后桌面音量保持
- [ ] 手机遥控（18690）的方向/OK/返回/音量/语音在应用前台都生效
- [ ] 语音键（F8 或遥控语音键）仍由桌面浮层响应，应用没有抢走
- [ ] 同一应用重复点击磁贴不会出现第二个实例（flock 生效）

## B. 设置面板（应用中心）

- [ ] 应用中心「音乐TV/你的应用」状态是 `running`，有「打开」按钮（`ctl_stop=true`）
- [ ] 点「打开」直接内嵌设置页，不是空白页/新窗口
- [ ] `http://<NAS>:<port>/` 返回 200，页面无 `X-Frame-Options`
- [ ] `/api/state` 200；保存后电视端重开应用读到新配置
- [ ] 安装向导无配置项（`config_init` 空实现），全部设置只在面板

## C. fpk 生命周期

- [ ] 安装后 `systemctl cat <appname>-web.service` 指向真实安装目录，`User=` 是桌面用户
- [ ] `appcenter-cli stop` → 面板端口 000、状态 `stopped`、电视端实例与 mpv 都没了
- [ ] `appcenter-cli start` → 10 秒内 200、状态 `running`
- [ ] 升级（版本号 +1，先卸载再装）后单元指向新目录，端口仍 200（没有 500）
- [ ] 卸载后：单元删除、进程清理、磁贴消失；`~/.config/<appname>` 保留
- [ ] `scripts/verify_install.sh <appname> <port>` 六项全 OK
- [ ] 外网：`https://<fnid>.fnos.net/app/<appname>/` 能打开（未登录时跳登录页，不 403）
- [ ] 手机遥控：局域网发现可用；切到 FN Connect 后按键仍生效（走 `/api/remote/cmd`）

## D. 打包

- [ ] `fnpack build` 成功；`tar -tzf` 能看到 manifest/config/cmd/两个 ICON/app.tgz
- [ ] `app.tgz` 里有 main.py、webconfig.py、webui/、bin/<appname>-run、platform/web.service.in
- [ ] `app/ui/config` 是文件，`port` 与 manifest `service_port` 一致
- [ ] 包里含 `platform/gateway_fix.sh`，`install_callback` 与 `upgrade_callback` 都会执行网关注册
- [ ] 图标 64/256 都是正方形 PNG，桌面磁贴图标与之一致
- [ ] 入口在 `/usr/local/bin` 下有软链或安装回调已回退真实路径，磁贴 cmd 可执行

## E. 语音能力（声明式，桌面 ≥ 2.5.0；不接语音可跳过）

- [ ] 磁贴条目里有 `voice`：`python3 -c "import json;[print(a['name'],a.get('voice')) for a in json.load(open('/usr/local/share/fnos-tv/tv_apps.json'))['apps']]"` 能看到本应用
- [ ] `fnos-tv-voice-register list` 能查到本应用；卸载后 `list` 里没了、磁贴也没了（声明跟着磁贴走）
- [ ] 桌面没装/被卸时装包不失败：`register` 带 `|| true`，安装日志里留一条「桌面不在，跳过」，而不是让 fpk 装失败
- [ ] 点名搜索：控制口灌 `<关键词>搜<词>` → `~/.xsession-errors` 出现 `[voice] 命中声明：{'app': '<本应用>', 'op': 'search', ...}`，随后 `[tv] 启动原生应用: <cmd> ... '<词>'`
- [ ] `cmd` 必须是可执行文件本身：写成 `"/bin/bash /x.sh"` 会 `not found`（启动器按「一个可执行 + 参数」拉起）
- [ ] 声明了 `socket` 的：应用已在跑时再喊一次 → 同一个窗口换内容、PID 不变（不是杀掉重开）
- [ ] 声明了 `roam` / `pages.<名>` 的：说那整句 → 落到对应状态，查询词不被带进去（`query` 为空）
- [ ] 内置三应用没被抢走：`播放赵传的歌曲` → 音乐tv；`我的收藏` → 收藏页；`随便放首歌` → 随机漫游

灌文本自检（不用麦克风，走同一条分发链路；uid 用 `.xsession-errors` 那个用户）：

```bash
python3 - <<'PY'
import os, socket, json
s = socket.socket(socket.AF_UNIX)
s.connect("/tmp/fnos-tv-ctl-%d" % os.getuid())
s.sendall((json.dumps({"t": "voice_text", "text": "红果搜霸道总裁"}, ensure_ascii=False) + "\n").encode())
print(s.recv(4096).decode())
PY
```

看结果：`~/.xsession-errors` 里 `[voice] 命中声明`（路由对不对）、`[tv] 启动原生应用`（命令行对不对）；
走 socket 落地成功的还有一行 `[voice] <应用> 落地 '...' -> ok=True title='...'`，失败是 `ok=False reason='...'`。

## F. 显示与缩放（桌面 ≥ 2.5.1）

- [ ] 自动档位对得上硬件：`curl -s http://127.0.0.1:18620/api/display` 里 `current` 应等于 `auto`
      （4K60 屏 → `3840x2160`；只有 4K30 的电视 → `1920x1080`；4:3 老屏 → 显示器 preferred）
- [ ] 是启动器自己定的档，不是碰巧：`grep '\[tv\] 显示模式' ~/.xsession-errors` 有 `旧档 -> 新档（原因）`；
      已经在目标档时没有这一行属正常（不重复 modeset）
- [ ] 面板「显示模式」四块都有值：当前档位 / 自动会选什么 / 可选档位列表 / 应用按钮
- [ ] 面板选某一档 → 屏幕当场变，`cat /usr/local/share/fnos-tv/display.json` 的 `mode` 就是刚选的
- [ ] 重启桌面后仍按面板存的档位走（手动档位不会被「自动」覆盖）
- [ ] 4K60 上进原生应用不再黑一下换分辨率：`grep '\[tv\] 播放模式' ~/.xsession-errors` 应为空
- [ ] 应用内比例与桌面一致：1080p 与 4K 各截一张图，缩到同宽后占比相同（影视TV 左侧「分类」栏都约屏宽 16%）
- [ ] 应用开着时用面板切档 → 面板回「xxx 还开着，退出重进才会排满新屏幕」，不是静默错位
- [ ] （有条件）21:9 / 4:3 屏：界面不拉伸变形，取 16:9 档或显示器 preferred

## G. 桌面接口鉴权（桌面 ≥ 2.7.83）

- [ ] `tv_tile.py --list` 不带登录态回 401，带 `--password <面板密码>` 或
      `--cookie "fdpwd=..."` 能列出磁贴
- [ ] 写磁贴后面板 GET 与桌面首页都看到同一条（`--merge-json` 没把别的 native 顶掉）
- [ ] `ls -l /var/lib/fnos-tv/shared/local.token` 是 `0640`、属主 `fnos-desktop`、
      属组是**桌面用户主组**（fnOS 上是 `Users`；只有桌面用户在 `AppUsers` 组里时才用 `AppUsers`）。
      桌面用户要能读到这份口令（`sudo -u <桌面用户> cat /var/lib/fnos-tv/shared/local.token`），
      读不到本机调用会全 401
- [ ] 带 `X-FNTV-Local: <token>` 调 `POST /api/app-start {"pkg":"..."}` 不再是 401
- [ ] 未登记的 `/api/*` 回 404（不是 200），说明权限表闸生效
- [ ] 若应用页面里嵌了 8765：`GET /`、`/index.html`、`/player.html` 都应回 410，不能当页面用
