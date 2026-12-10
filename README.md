# 飞牛TV桌面（fnos-tv-desktop）

把飞牛 fnOS 变成一台遥控器能用的电视：一套全屏大屏桌面 + 影视 / 直播 / 音乐 / 相册入口，
附带一个管理面板，用来开关桌面、配置应用清单、直播源与 NAS 账号。

本项目以 fnOS 应用包（`.fpk`）形式发布，安装后出现在飞牛桌面的应用列表里。

> **版本**：对外首发 **v0.0.1**（2026-12-09）。仓库里的源码仍沿用内部版本号 2.4.10，
> 两者是「发布线」与「开发线」的关系：对外发布按 0.0.1 起算，内部迭代照旧 2.x。

## 功能

- **遥控器大屏桌面**：首页 5 格常用应用，方向键移动、OK 打开、返回逐级退出；「全部应用」分页浏览。
- **全局音量键**：音量键由桌面会话独占，任何应用（包括第三方全屏网页）在前台按下都生效，并显示音量浮层。
- **虚拟键盘**：没有输入设备时用遥控器输入，支持小写 / 大写 / 数字符号三套键面。
- **语音**：语音输入（说的话直接填进输入框）与语音指令（「播放中央一台」「播放稻香」等），可接本地离线模型。
- **内置入口**：影视TV（原生播放器，mpv + VA-API 硬解）、直播（IPTV，m3u 源）、音乐、相册。
- **画面**：按显示器所在 GPU 选择解码卡，1080p60 输出；闲置自动关屏，遥控器一键唤醒。
- **管理面板**（默认 `http://<NAS>:18620`）：桌面启停、开机自启、应用清单、直播源、NAS 账号、语音与面板密码。
- **只装一个桌面**：安装器只提供 TV 电视桌面（X + lightdm + openbox + Qt6 WebEngine），不再提供 XFCE / GNOME 等通用桌面，也不装输入法、系统浏览器、VNC。依赖随包离线附带，断网也能装完。

## 安装

图形界面：飞牛桌面 → 应用中心 → 设置 → 手动安装应用 → 选择
[fnos-tv-desktop_2.4.10_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.1/fnos-tv-desktop_2.4.10_x86.fpk)
（在 [Releases](https://github.com/mohui945/fntv/releases/tag/v0.0.1) 下载；也可用 `tools/build_fpk.sh` 自行构建）。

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

## 下载安装包

所有安装包都挂在 [Releases → v0.0.1](https://github.com/mohui945/fntv/releases/tag/v0.0.1) 的附件里，
仓库本身只放源码，不再提交二进制（避免仓库随每次发版无限膨胀）。

| 包 | 应用 | 版本 | 说明 |
| --- | --- | --- | --- |
| [fnos-tv-desktop_2.4.10_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.1/fnos-tv-desktop_2.4.10_x86.fpk) | 飞牛TV桌面（本体） | 2.4.10 | 电视桌面 + 面板 + 内置入口；对外首发 0.0.1 对应的就是这一版 |
| [fn-music-tv_1.1.18_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.1/fn-music-tv_1.1.18_x86.fpk) | 音乐TV | 1.1.18 | 音乐播放，对接 fnOS 音乐库 |
| [guangyapan-tv_2.9.2_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.1/guangyapan-tv_2.9.2_x86.fpk) | 光鸭云盘 TV | 2.9.2 | 云盘浏览 / 海报墙 / 原生播放，网页设置页含扫码登录 |
| [fn-hongguo-tv_1.3.0_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.1/fn-hongguo-tv_1.3.0_x86.fpk) | 红果短剧 TV | 1.3.0 | 短剧浏览与播放，应用中心网页设置页（`http://<NAS>:18632/`）可扫码登录 |
| [quarkdrive_1.13.24_x86.fpk](https://github.com/mohui945/fntv/releases/download/v0.0.1/quarkdrive_1.13.24_x86.fpk) | 夸克网盘 | 1.13.24 | 文件管理 / HLS 播放 / 下载到 NAS，应用中心「停止」会连电视端一起关 |
| [fnos-tv-remote_0.3-m12_debug.apk](https://github.com/mohui945/fntv/releases/download/v0.0.1/fnos-tv-remote_0.3-m12_debug.apk) | 安卓遥控器 | 0.3-m12 | 手机当遥控器（debug 签名，安装时需允许未知来源） |

安装方式同上：应用中心「手动安装应用」选对应的 `.fpk`。四个应用都依赖本仓库的 TV 桌面提供磁贴与焦点/返回约定，
单独装也能用浏览器或应用中心入口打开。

> 这些包是个人使用的逆向/自用改造产物（夸克、光鸭），仅供学习与自用，不保证与官方客户端一致，
> 不承担因账号风控、服务变更导致的任何后果。

## 许可

**个人非商业许可**（Personal Non-Commercial License 1.0），见 `LICENSE`。

- 允许：个人出于兴趣、学习研究，安装使用、复制分享、修改源码。
- 禁止：任何商业用途，包括销售、打包进付费产品、以本项目为核心提供收费服务、
  投放广告或内购变现、企业在其生产经营中的使用。

需要商业授权请联系作者。本协议属于源码可见（source-available）许可，不是 OSI 开源许可。
