# 飞牛TV桌面（fnos-tv-desktop）

把飞牛 fnOS 变成一台遥控器能用的电视：一套全屏大屏桌面 + 影视 / 直播 / 音乐 / 相册入口，
附带一个管理面板，用来开关桌面、配置应用清单、直播源与 NAS 账号。

本项目以 fnOS 应用包（`.fpk`）形式发布，安装后出现在飞牛桌面的应用列表里。

> **版本**：当前 **v0.0.2**（2026-12-10），对应桌面本体内部版本 2.5.49。仓库里的源码
> 仍沿用内部版本号，两者是「发布线」与「开发线」的关系：对外发布按 0.0.x 起算，内部迭代照旧 2.x。

## 功能

- **遥控器大屏桌面**：首页 5 格常用应用，方向键移动、OK 打开、返回逐级退出；「全部应用」分页浏览。
- **全局音量键**：音量键由桌面会话独占，任何应用（包括第三方全屏网页）在前台按下都生效，并显示音量浮层。
- **虚拟键盘**：没有输入设备时用遥控器输入，支持小写 / 大写 / 数字符号三套键面。
- **语音**：语音输入（说的话直接填进输入框）与语音指令（「播放中央一台」「播放稻香」等），可接本地离线模型。
- **内置入口**：影视TV（原生播放器，mpv + VA-API 硬解）、直播（IPTV，m3u 源）、音乐、相册。
- **画面**：按显示器所在 GPU 选择解码卡，1080p60 输出；闲置自动关屏，遥控器一键唤醒。
- **管理面板**（默认 `http://<NAS>:18620`）：桌面启停、开机自启、应用清单、直播源、NAS 账号、语音与面板密码。
- **只装一个桌面**：安装器只提供 TV 电视桌面（X + lightdm + openbox + Qt6 WebEngine），不再提供 XFCE / GNOME 等通用桌面，也不装输入法、系统浏览器、VNC。依赖随包离线附带，断网也能装完。

## 更新日志

### v0.0.2（2026-12-10）对比 v0.0.1

本体 `fnos-desktop` 从 2.4.10 升到 2.5.49，主线是「语音真的能执行、影视TV 真的能落到季/集」。

**语音执行链路（最大一块，2.5.0 / 2.5.16–2.5.31）**

- 语音指令改成通用注册接口：应用装好、在面板登记声明后即被语音识别，不再写死在桌面里。
- 复合指令拆分：「帮我打开音乐，播放我收藏的歌曲」会拆成「开页面 + 在页面里开播」，只剩一次窗口切换；页面动词可以从「打开某页」升级成「在该页开播」。
- 音乐「收藏 / 每日推荐」支持语音直接开播（之前只会跳到收藏页、不播放）。
- 朗读与唤醒回应语统一换播音腔（离线 edge-tts），面板可选 9 个中文音色，换音色立即生效。
- 长回答改流水线合成：播第 N 段时后台已经在合成第 N+1 段，并裁掉每段头尾静音，段间停顿从约 1.2 秒降到 0.18 秒。
- 唤醒回应语加缓存（换文案或音色自动重热），不再每次唤醒都等合成。
- 没解析出具体动作的句子会交给 AI 助手二次识别，助手回一条命令就接着执行，而不是只回一句话。

**影视TV 语音选集与选季（2.5.32–2.5.49）**

- 「播放电视剧亮剑第10集」「播放第十二集」直接落到指定集，已在放同一部片时原地换集不重启应用。
- 「第二季第 N 集」可用了：这类库把每一季当成独立片条目（标题里写「第二季」），现在按标题季匹配对应条目再选集。
- 「只说季」接着上次看到的地方：读服务器「继续观看」记录挑那一集，快看完了自动跳下一集，不再每次都从第 1 集起。
- 正在放这部剧时说「播放第二季」不再把集号打回第 1 集。
- 修「已经在跑却每句话音都重启影视TV」（声明里的检测名和真实命令行不一致）。
- 修详情页两个同名方法互相遮蔽，导致语音选季永远判成「没有这一季」。
- 说「第 N 集」但没提片名时明确提示先选部片，不再空拉一个窗口。

**AI 助手与联网（2.5.13–2.5.14）**

- 面板加「测试连接 / 获取模型列表 / 模糊筛选」，模型列表缓存 6 小时。
- 免 key 联网检索（360 搜索，可另接 Tavily / 博查 / SearXNG）；天气走 Open-Meteo 直连。
- TV 端回答只朗读 + 底部一行字幕，不再弹整屏答案页；长回答边合成边播。

**显示、面板与稳定性**

- 桌面分辨率自动识别（16:9、刷新率 ≥50Hz 取最大），面板可手动锁档。
- 修面板卡在「重启中」：状态查询成功却被当成离线，现在能自愈，并留了请求日志开关排障。
- 安装期间与开机都有启动画面，装完默认把桌面起起来。
- 修开机后只见到登录框、安装半路崩掉等现场问题。

**安全加固（2.5.3–2.5.8）**

- 两轮审计共 19 项落地：提权链、原生命令白名单、空密码仅限内网、遥控配对鉴权、cookie 桥、argv 传密码、DOM XSS、限速桶与直播 SSRF。
- 清掉仓库里的真机凭据并改写历史；网关这一跳不再被空密码误拦，app.sock 权限收到 root-only。

**安卓遥控器**

- 连过一次的手机记住 IP，下次扫描照旧给 token，App 打开即连。

**配套应用**

- 红果短剧 TV 1.3.0 → 1.3.1：接入桌面语音通用注册（`--search`），装好后能被「播放某某短剧」这类指令直接叫起来。
- 音乐 TV 1.1.18、光鸭云盘 TV 2.9.2、夸克网盘 1.13.24、遥控器 APK 0.3-m12 版本不变。

**升级方式**

应用中心「手动安装应用」选新的 `fnos-tv-desktop_2.5.49_x86.fpk` 覆盖安装即可，
面板密码、语音音色、应用清单与直播源都保留。

### v0.0.1（2026-12-09）

对外首发，桌面本体 2.4.10。

## 安装

图形界面：飞牛桌面 → 应用中心 → 设置 → 手动安装应用 → 选择
[fnos-tv-desktop_2.5.49_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.2/fnos-tv-desktop_2.5.49_x86.fpk)
（在 [Releases](https://github.com/mohui945/fntv/releases/tag/v0.0.2) 下载；也可用 `tools/build_fpk.sh` 自行构建）。

命令行（向导字段必须用 `-e` 传入）：

```bash
printf 'wizard_user=\nwizard_root_login=0\nwizard_audio=1\nwizard_autostart=0\nwizard_panel_pwd=\n' > /tmp/wiz.env
appcenter-cli install-fpk fnos-tv-desktop.fpk -e /tmp/wiz.env
```

## 目录结构

```
manifest              fnOS 应用清单（名称、版本、端口、向导入口）
cmd/                  应用中心生命周期脚本（install / upgrade / uninstall / config）
wizard/               安装向导字段
app/server/           面板（panel.py）、桌面启动器（fnos-tv-launcher.py）、直播/原生播放、音量与语音
app/native/media-tv/  影视TV 原生播放器（PyQt6 + mpv）
app/www/album/        相册代理（免登录、cookie 注入）
app/ui/               桌面图标与入口配置
app/bundle/           构建时下载的离线依赖 deb（不入库）
test/tv/              单元测试与 e2e（Xvfb + openbox 真跑桌面）
tools/                构建与部署脚本
android-remote/       安卓遥控器 App 源码（Kotlin）
（安装包不放在仓库里，见下方「下载安装包」的 Releases 附件）
```

## 构建

```bash
tools/build_fpk.sh
```

产物为仓库根目录的 `fnos-desktop.fpk`。构建时先在 `/tmp` 复制一份工作树并统一文件权限
（`/vol2` 这类挂载会把新建文件记成 000/600，`fnpack` 会原样打进包里，装完应用用户读不到），
再调 `fnpack build`。`app/bundle/` 里的离线依赖 deb 由构建脚本按需下载，不入版本库。

## 部署到测试机（可选）

```bash
FNOS_TV_HOST=192.168.1.20 FNOS_TV_USER=tvuser tools/tv_deploy.sh
```

脚本把源码推到目标机的 `/tmp/tvdeploy`，再以 root 执行 `tools/tv_deploy_apply.sh`
落到 `/usr/local/bin/fnos-tv-launcher` 等运行位置，并按「pid 必须变化、进程启动时间晚于文件
修改时间」两条判据确认新代码真的被加载。sudo 密码从目标机的
`/root/.config/fnos-tv/deploy.pw` 读取，不写在仓库里。

## 测试

```bash
# 单元测试（无需显示器）
QT_QPA_PLATFORM=offscreen python3.11 -m pytest test/tv/unit tests -q

# e2e：在 Xvfb 里起 openbox 和真实启动器，用截图验证界面
cd test/tv/e2e && python3.11 -m pytest . -q
```

e2e 需要 `Xvfb`、`openbox`、`xdotool`、`scrot`，端口 9333 空闲。

## 面板接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/status` | 桌面 / 会话 / 声音 / 安装进度汇总 |
| GET / POST | `/api/config` | 读取与保存配置 |
| POST | `/api/desktop` | `{"action":"start"}` / `{"action":"stop"}` |
| POST | `/api/autostart` | 开机自启开关 |
| GET / POST | `/api/tv-apps` | 桌面应用清单 |

面板监听 `0.0.0.0:18620`。**访问密码留空 = 局域网内免密**；设了密码则下发 30 天 Cookie，
密码以 0600 存在 `etc/desktop.conf`，接口不回显。面板以 root 运行（要动 `apt` 与 `systemctl`），
建议设置密码。

## 已知限制

- 网页端部分第三方 DRM 片源（Widevine）在 Linux 版 QtWebEngine 上无法播放；飞牛影视自有转码直链可播。
- 直播依赖自备的 m3u 源，源失效时播放页会提示并可换台。
- 影视 / 相册的网页界面本身是鼠标导向，遥控器以方向键滚动与逐级返回为主。
- 语音「说到第几集」是对整部/整季条目生效；「集内看到第几分钟」靠服务器起播返回的进度，没有逐部验证。
- 安卓遥控器仍是 debug 签名（0.3-m12），安装时要允许未知来源。

## 下载安装包

所有安装包都挂在 [Releases → v0.0.2](https://github.com/mohui945/fntv/releases/tag/v0.0.2) 的附件里，
仓库本身只放源码，不再提交二进制（避免仓库随每次发版无限膨胀）。

| 包 | 应用 | 版本 | 说明 |
| --- | --- | --- | --- |
| [fnos-tv-desktop_2.5.49_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.2/fnos-tv-desktop_2.5.49_x86.fpk) | 飞牛TV桌面（本体） | 2.5.49 | 电视桌面 + 面板 + 内置入口；语音执行链路、影视TV 选季续播、AI 联网都在这版 |
| [fn-music-tv_1.1.18_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.2/fn-music-tv_1.1.18_x86.fpk) | 音乐TV | 1.1.18 | 音乐播放，对接 fnOS 音乐库；支持语音「播放我收藏的歌曲」 |
| [guangyapan-tv_2.9.2_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.2/guangyapan-tv_2.9.2_x86.fpk) | 光鸭云盘 TV | 2.9.2 | 云盘浏览 / 海报墙 / 原生播放，网页设置页含扫码登录 |
| [fn-hongguo-tv_1.3.1_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.2/fn-hongguo-tv_1.3.1_x86.fpk) | 红果短剧 TV | 1.3.1 | 短剧浏览与播放，已接入桌面语音注册；设置页 `http://<NAS>:18632/` 可扫码登录 |
| [quarkdrive_1.13.24_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.2/quarkdrive_1.13.24_x86.fpk) | 夸克网盘 | 1.13.24 | 文件管理 / HLS 播放 / 下载到 NAS，应用中心「停止」会连电视端一起关 |
| [fnos-tv-remote_0.3-m12_debug.apk](https://github.com/mohui945/fntv/releases/download/v0.0.2/fnos-tv-remote_0.3-m12_debug.apk) | 安卓遥控器 | 0.3-m12 | 手机当遥控器（debug 签名，安装时需允许未知来源） |

安装方式同上：应用中心「手动安装应用」选对应的 `.fpk`。四个应用都依赖本仓库的 TV 桌面提供磁贴与焦点/返回约定，
单独装也能用浏览器或应用中心入口打开。

> 这些包是个人使用的逆向/自用改造产物（夸克、光鸭），仅供学习与自用，不保证与官方客户端一致，
> 不承担因账号风控、服务变更导致的任何后果。

## 说明

本项目代码全部由 AI 生成，作者负责提需求、调试与验收。因此代码结构、注释和文档可能存在
不一致，也不一定符合人工编写的惯例，引用或借鉴前请自行核验。问题欢迎提 Issue。

## 许可

MIT，见 `LICENSE`。
