# 第三方组件声明（Third-Party Notices）

本文件随老米TV桌面（`fnos-desktop`）安装包一起分发，列出包内随附的第三方
二进制、库、数据与脚本组件，以及各自版本、许可证、源码来源和许可证全文位置。

## 许可证范围（重要）

- 仓库根目录 `LICENSE` 的 MIT 许可证**只覆盖本项目原创源码与资源**（`app/` 中除
  `vendor/`、`vendor-licenses/`、`server/voice-assets/` 之外的项目代码、`tools/`、
  `cmd/`、`plugins/` 等），**不覆盖随包第三方组件**，也不表示整个 FPK 都是 MIT。
- 随包第三方二进制与数据（Qt6 / QtWebEngine / PyQt6 / Chromium、mpv、FFmpeg、
  PulseAudio、cage、Xwayland、bubblewrap、ALSA、X11 工具、espeak-ng 等）仍受
  各自许可证约束（含 LGPL-3.0、GPL-2.0/3.0、BSD、MIT 等），逐一列在下文。
- 每个 Debian 组件的版权与许可证原文位于 `app/vendor-licenses/debian/<包名>.txt`；
  Debian 通用许可证全文位于 `app/vendor-licenses/common/`；项目自建组件许可证在
  `app/vendor-licenses/custom/`。
- 语音资源（`app/server/voice-assets/`）的许可证声明另见
  `app/server/voice-assets/THIRD_PARTY_NOTICES.md`，与本文件同时随包。

## 机器可读清单

- 依赖与文件哈希清单：`app/vendor/VENDOR_MANIFEST.json`（每个随包文件的 sha256）
- SBOM：`app/vendor/SBOM.cdx.json`（CycloneDX 1.5）
- 固定系统/依赖基线：`tools/vendor_baseline.json`（源码仓，构建时强校验；
  包内副本 `vendor-baseline.json`，内容与源码仓版本 sha256 一致）

## 固定构建基线

- 宿主系统：debian 12（bookworm）/amd64，glibc 2.36，CPython 3.11
- 随包 Debian 组件共 323 个二进制包，版本与版权文本 sha256 全部锁定在基线中；
  构建时任一版本、文件哈希或许可证文本不一致即失败。
- 离线 .deb 来源（不取宿主同名二进制）：
  - `ffmpeg` 7:5.1.9-0+deb12u1（amd64），sha256 `2ba8ead87657c123ce6de2de5ecdbc1fb4ead9a4b317b85b8ec41e16c890fe01`
  - `xwayland` 2:22.1.9-1（amd64），sha256 `ab9234a54433c69593983ffdcd92bfe4882ff0a6302fcc1e64607da35682c631`

## 重点随包组件

| 组件 | 版本 | 许可证 | 源码 / 上游 | 说明 |
|---|---|---|---|---|
| Qt 6 基础库（qt6-base） | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6gui6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6widgets6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6network6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6dbus6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6opengl6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6sql6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6printsupport6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6test6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6xml6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| libqt6openglwidgets6 | 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-base/6.4.2+dfsg-10/ |  |
| QtWebEngine（Chromium） | 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-webengine/6.4.2-final+dfsg-1/ |  |
| libqt6webenginewidgets6 | 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-webengine/6.4.2-final+dfsg-1/ |  |
| libqt6webenginequick6 | 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-webengine/6.4.2-final+dfsg-1/ |  |
| libqt6webengine6-data | 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-webengine/6.4.2-final+dfsg-1/ |  |
| Qt 6 QML / Quick | 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-declarative/6.4.2+dfsg-1/ |  |
| libqt6quick6 | 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-declarative/6.4.2+dfsg-1/ |  |
| libqt6quickwidgets6 | 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-declarative/6.4.2+dfsg-1/ |  |
| libqt6webchannel6 | 6.4.2-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-webchannel/6.4.2-1/ |  |
| libqt6qmlmodels6 | 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-declarative/6.4.2+dfsg-1/ |  |
| libqt6positioning6 | 6.4.2-1 | LGPL-3.0-only OR GPL-2.0-only | https://sources.debian.org/src/qt6-positioning/6.4.2-1/ |  |
| PyQt6 / PyQt6-WebEngine | 6.4.2-1 | GPL-3.0-only | https://sources.debian.org/src/pyqt6/6.4.2-1/ |  |
| python3-pyqt6.qtwebengine | 6.4.0-1 | GPL-3.0-only | https://sources.debian.org/src/pyqt6-webengine/6.4.0-1/ |  |
| python3-pyqt6.qtqml | 6.4.2-1 | GPL-3.0-only | https://sources.debian.org/src/pyqt6/6.4.2-1/ |  |
| mpv 播放器 | 0.35.1-4 | LGPL-2.1-or-later | https://sources.debian.org/src/mpv/0.35.1-4/ |  |
| FFmpeg（Debian 包内二进制） | 7:5.1.9-0+deb12u1 | GPL-2.0-or-later | https://sources.debian.org/src/ffmpeg/7:5.1.9-0+deb12u1/ | Debian 12 官方 ffmpeg/ffprobe 二进制；替代 fnOS trim 包内启用 --enable-nonfree 的 mediasrv ffmpeg 8.1.1 |
| PulseAudio | 16.1+dfsg1-2+b1 | LGPL-2.1-or-later | https://sources.debian.org/src/pulseaudio/16.1+dfsg1-2/ |  |
| libpulse0 | 16.1+dfsg1-2+b1 | LGPL-2.1-or-later | https://sources.debian.org/src/pulseaudio/16.1+dfsg1-2/ |  |
| cage（项目自建，带息屏控制 socket） | 0.1.4+fntv.1 | MIT | https://github.com/Hjdskes/cage/tree/0.1.4 | 按 tools/build_cage.sh 由仓内修改版源码构建；对应源码随仓库提供 |
| Xwayland | 2:22.1.9-1 | MIT | https://sources.debian.org/src/xwayland/2:22.1.9-1/ | Debian 12 官方 Xwayland 二进制，固定版本与哈希，不再运行时 apt-get download |
| bubblewrap | 0.8.0-2+deb12u1 | LGPL-2.0-or-later | https://sources.debian.org/src/bubblewrap/0.8.0-2+deb12u1/ |  |
| ALSA 工具与库 | 1.2.8-1 | GPL-2.0-only | https://sources.debian.org/src/alsa-utils/1.2.8-1/ |  |
| libasound2 | 1.2.8-1+b1 | LGPL-2.1-or-later | https://sources.debian.org/src/alsa-lib/1.2.8-1/ |  |
| espeak-ng（语音兜底） | 1.51+dfsg-10+deb12u2 | GPL-3.0-or-later | https://sources.debian.org/src/espeak-ng/1.51+dfsg-10+deb12u2/ |  |
| espeak-ng-data | 1.51+dfsg-10+deb12u2 | GPL-3.0-or-later | https://sources.debian.org/src/espeak-ng/1.51+dfsg-10+deb12u2/ |  |
| libespeak-ng1 | 1.51+dfsg-10+deb12u2 | GPL-3.0-or-later | https://sources.debian.org/src/espeak-ng/1.51+dfsg-10+deb12u2/ |  |
| libva（fnOS mediasrv 2.25.0 副本） | 2.25.0 | MIT | https://github.com/intel/libva/tree/2.25.0 | 取自 fnOS trim 1.2.1202 的 /usr/trim/lib/mediasrv/lib/libva.so.2.2500.0（Intel libva 2.25.0，MIT/Expat）；固定用于匹配 iHD 驱动的 1_20/1_25 入口点，源码对应上游 intel/libva 2.25.0 系列 |

## 全部随包 Debian 组件

| 二进制包 | 版本 | 源码包 | 许可证（SPDX） | 许可证原文 |
|---|---|---|---|---|
| `alsa-utils` | 1.2.8-1 | alsa-utils 1.2.8-1 | GPL-2.0-only | `app/vendor-licenses/debian/alsa-utils.txt` |
| `bubblewrap` | 0.8.0-2+deb12u1 | bubblewrap 0.8.0-2+deb12u1 | LGPL-2.0-or-later | `app/vendor-licenses/debian/bubblewrap.txt` |
| `espeak-ng` | 1.51+dfsg-10+deb12u2 | espeak-ng 1.51+dfsg-10+deb12u2 | GPL-3.0-or-later | `app/vendor-licenses/debian/espeak-ng.txt` |
| `espeak-ng-data` | 1.51+dfsg-10+deb12u2 | espeak-ng 1.51+dfsg-10+deb12u2 | GPL-3.0-or-later | `app/vendor-licenses/debian/espeak-ng-data.txt` |
| `ffmpeg` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | GPL-2.0-or-later | `app/vendor-licenses/debian/ffmpeg.txt` |
| `libacl1` | 2.3.1-3 | acl 2.3.1-3 | GPL-2.0-or-later | `app/vendor-licenses/debian/libacl1.txt` |
| `libaom3` | 3.6.0-1+deb12u2 | aom 3.6.0-1+deb12u2 | BSD-2-Clause | `app/vendor-licenses/debian/libaom3.txt` |
| `libarchive13` | 3.6.2-1+deb12u3 | libarchive 3.6.2-1+deb12u3 | BSD-2-Clause | `app/vendor-licenses/debian/libarchive13.txt` |
| `libasound2` | 1.2.8-1+b1 | alsa-lib 1.2.8-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libasound2.txt` |
| `libass9` | 1:0.17.1-1 | libass 1:0.17.1-1 | ISC | `app/vendor-licenses/debian/libass9.txt` |
| `libasyncns0` | 0.8-6+b3 | libasyncns 0.8-6 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libasyncns0.txt` |
| `libatk-bridge2.0-0` | 2.46.0-5 | at-spi2-core 2.46.0-5 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libatk-bridge2.0-0.txt` |
| `libatk1.0-0` | 2.46.0-5 | at-spi2-core 2.46.0-5 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libatk1.0-0.txt` |
| `libatspi2.0-0` | 2.46.0-5 | at-spi2-core 2.46.0-5 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libatspi2.0-0.txt` |
| `libavahi-client3` | 2:0.8-10+deb12u1+trim-1 | avahi 2:0.8-10+deb12u1+trim-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavahi-client3.txt` |
| `libavahi-common3` | 2:0.8-10+deb12u1+trim-1 | avahi 2:0.8-10+deb12u1+trim-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavahi-common3.txt` |
| `libavc1394-0` | 0.5.4-5 | libavc1394 0.5.4-5 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavc1394-0.txt` |
| `libavcodec59` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavcodec59.txt` |
| `libavdevice59` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavdevice59.txt` |
| `libavfilter8` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavfilter8.txt` |
| `libavformat59` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavformat59.txt` |
| `libavutil57` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libavutil57.txt` |
| `libb2-1` | 0.98.1-1.1 | libb2 0.98.1-1.1 | CC0-1.0 | `app/vendor-licenses/debian/libb2-1.txt` |
| `libblas3` | 3.11.0-2 | lapack 3.11.0-2 | BSD-3-Clause | `app/vendor-licenses/debian/libblas3.txt` |
| `libblkid1` | 2.38.1-5+deb12u4 | util-linux 2.38.1-5+deb12u4 | GPL-2.0-or-later | `app/vendor-licenses/debian/libblkid1.txt` |
| `libbluray2` | 1:1.3.4-1 | libbluray 1:1.3.4-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libbluray2.txt` |
| `libbrotli1` | 1.0.9-2+b6 | brotli 1.0.9-2 | MIT | `app/vendor-licenses/debian/libbrotli1.txt` |
| `libbs2b0` | 3.1.0+dfsg-7 | libbs2b 3.1.0+dfsg-7 | MIT | `app/vendor-licenses/debian/libbs2b0.txt` |
| `libbsd0` | 0.11.7-2 | libbsd 0.11.7-2 | BSD-3-Clause | `app/vendor-licenses/debian/libbsd0.txt` |
| `libbz2-1.0` | 1.0.8-5+b1 | bzip2 1.0.8-5 | bzip2-1.0.6 | `app/vendor-licenses/debian/libbz2-1.0.txt` |
| `libcaca0` | 0.99.beta20-3 | libcaca 0.99.beta20-3 | WTFPL | `app/vendor-licenses/debian/libcaca0.txt` |
| `libcairo-gobject2` | 1.16.0-7 | cairo 1.16.0-7 | LGPL-2.1-only OR MPL-1.1 | `app/vendor-licenses/debian/libcairo-gobject2.txt` |
| `libcairo2` | 1.16.0-7 | cairo 1.16.0-7 | LGPL-2.1-only OR MPL-1.1 | `app/vendor-licenses/debian/libcairo2.txt` |
| `libcap2` | 1:2.66-4+deb12u3+b1 | libcap2 1:2.66-4+deb12u3 | BSD-3-Clause OR GPL-2.0-only | `app/vendor-licenses/debian/libcap2.txt` |
| `libcdio-cdda2` | 10.2+2.0.1-1 | libcdio-paranoia 10.2+2.0.1-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libcdio-cdda2.txt` |
| `libcdio-paranoia2` | 10.2+2.0.1-1 | libcdio-paranoia 10.2+2.0.1-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libcdio-paranoia2.txt` |
| `libcdio19` | 2.1.0-4 | libcdio 2.1.0-4 | GPL-3.0-only | `app/vendor-licenses/debian/libcdio19.txt` |
| `libchromaprint1` | 1.5.1-2+b1 | chromaprint 1.5.1-2 | MIT | `app/vendor-licenses/debian/libchromaprint1.txt` |
| `libcjson1` | 1.7.15-1+deb12u4 | cjson 1.7.15-1+deb12u4 | MIT | `app/vendor-licenses/debian/libcjson1.txt` |
| `libcodec2-1.0` | 1.0.5-1 | codec2 1.0.5-1 | LGPL-2.1-only | `app/vendor-licenses/debian/libcodec2-1.0.txt` |
| `libcom-err2` | 1.47.0-2+b2 | e2fsprogs 1.47.0-2 | GPL-2.0-only | `app/vendor-licenses/debian/libcom-err2.txt` |
| `libcups2` | 2.4.2-3+deb12u9 | cups 2.4.2-3+deb12u9 | Apache-2.0 | `app/vendor-licenses/debian/libcups2.txt` |
| `libdatrie1` | 0.2.13-2+b1 | libdatrie 0.2.13-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libdatrie1.txt` |
| `libdav1d6` | 1.0.0-2+deb12u1 | dav1d 1.0.0-2+deb12u1 | BSD-2-Clause | `app/vendor-licenses/debian/libdav1d6.txt` |
| `libdb5.3` | 5.3.28+dfsg2-1 | db5.3 5.3.28+dfsg2-1 | Sleepycat AND BSD-3-Clause | `app/vendor-licenses/debian/libdb5.3.txt` |
| `libdbus-1-3` | 1.14.10-1~deb12u1 | dbus 1.14.10-1~deb12u1 | GPL-2.0-or-later OR AFL-2.1 | `app/vendor-licenses/debian/libdbus-1-3.txt` |
| `libdc1394-25` | 2.2.6-4 | libdc1394 2.2.6-4 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libdc1394-25.txt` |
| `libdecor-0-0` | 0.1.1-2 | libdecor-0 0.1.1-2 | MIT | `app/vendor-licenses/debian/libdecor-0-0.txt` |
| `libdouble-conversion3` | 3.2.1-1 | double-conversion 3.2.1-1 | BSD-3-Clause | `app/vendor-licenses/debian/libdouble-conversion3.txt` |
| `libdrm2` | 2.4.134-3 | libdrm 2.4.134-3 | MIT | `app/vendor-licenses/debian/libdrm2.txt` |
| `libdvdnav4` | 6.1.1-1 | libdvdnav 6.1.1-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libdvdnav4.txt` |
| `libdvdread8` | 6.1.3-1 | libdvdread 6.1.3-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libdvdread8.txt` |
| `libdw1` | 0.188-2.1 | elfutils 0.188-2.1 | GPL-3.0-or-later | `app/vendor-licenses/debian/libdw1.txt` |
| `libegl1` | 1.6.0-1 | libglvnd 1.6.0-1 | MIT | `app/vendor-licenses/debian/libegl1.txt` |
| `libelf1` | 0.188-2.1 | elfutils 0.188-2.1 | GPL-3.0-or-later | `app/vendor-licenses/debian/libelf1.txt` |
| `libepoxy0` | 1.5.10-1 | libepoxy 1.5.10-1 | MIT | `app/vendor-licenses/debian/libepoxy0.txt` |
| `libespeak-ng1` | 1.51+dfsg-10+deb12u2 | espeak-ng 1.51+dfsg-10+deb12u2 | GPL-3.0-or-later | `app/vendor-licenses/debian/libespeak-ng1.txt` |
| `libevdev2` | 1.13.0+dfsg-1 | libevdev 1.13.0+dfsg-1 | MIT | `app/vendor-licenses/debian/libevdev2.txt` |
| `libevent-2.1-7` | 2.1.12-stable-8 | libevent 2.1.12-stable-8 | BSD-3-Clause | `app/vendor-licenses/debian/libevent-2.1-7.txt` |
| `libexpat1` | 2.5.0-1+deb12u2 | expat 2.5.0-1+deb12u2 | MIT | `app/vendor-licenses/debian/libexpat1.txt` |
| `libffi8` | 3.4.4-1 | libffi 3.4.4-1 | MIT | `app/vendor-licenses/debian/libffi8.txt` |
| `libfftw3-single3` | 3.3.10-1 | fftw3 3.3.10-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libfftw3-single3.txt` |
| `libflac12` | 1.4.2+ds-2 | flac 1.4.2+ds-2 | GPL-2.0-or-later OR LGPL-2.1-or-later | `app/vendor-licenses/debian/libflac12.txt` |
| `libflite1` | 2.2-5 | flite 2.2-5 | GPL-2.0-or-later | `app/vendor-licenses/debian/libflite1.txt` |
| `libfontconfig1` | 2.14.1-4 | fontconfig 2.14.1-4 | MIT | `app/vendor-licenses/debian/libfontconfig1.txt` |
| `libfontenc1` | 1:1.1.4-1 | libfontenc 1:1.1.4-1 | MIT | `app/vendor-licenses/debian/libfontenc1.txt` |
| `libfreetype6` | 2.12.1+dfsg-5+deb12u4 | freetype 2.12.1+dfsg-5+deb12u4 | FTL | `app/vendor-licenses/debian/libfreetype6.txt` |
| `libfribidi0` | 1.0.8-2.1 | fribidi 1.0.8-2.1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libfribidi0.txt` |
| `libgbm1` | 26.3.1-1~bpo12u1 | mesa 26.3.1-1~bpo12u1 | MIT | `app/vendor-licenses/debian/libgbm1.txt` |
| `libgcc-s1` | 12.2.0-14+deb12u1 | gcc-12 12.2.0-14+deb12u1 | GPL-3.0-or-later WITH GCC-exception-3.1 | `app/vendor-licenses/debian/libgcc-s1.txt` |
| `libgcrypt20` | 1.10.1-3 | libgcrypt20 1.10.1-3 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libgcrypt20.txt` |
| `libgdk-pixbuf-2.0-0` | 2.42.10+dfsg-1+deb12u4 | gdk-pixbuf 2.42.10+dfsg-1+deb12u4 | LGPL-2.0-or-later AND LGPL-2.1-or-later AND CC0-1.0 | `app/vendor-licenses/debian/libgdk-pixbuf-2.0-0.txt` |
| `libgfortran5` | 12.2.0-14+deb12u1 | gcc-12 12.2.0-14+deb12u1 | GPL-3.0-or-later WITH GCC-exception-3.1 | `app/vendor-licenses/debian/libgfortran5.txt` |
| `libgl1` | 1.6.0-1 | libglvnd 1.6.0-1 | MIT | `app/vendor-licenses/debian/libgl1.txt` |
| `libgles2` | 1.6.0-1 | libglvnd 1.6.0-1 | MIT | `app/vendor-licenses/debian/libgles2.txt` |
| `libglib2.0-0` | 2.74.6-2+deb12u9 | glib2.0 2.74.6-2+deb12u9 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libglib2.0-0.txt` |
| `libglvnd0` | 1.6.0-1 | libglvnd 1.6.0-1 | MIT | `app/vendor-licenses/debian/libglvnd0.txt` |
| `libglx0` | 1.6.0-1 | libglvnd 1.6.0-1 | MIT | `app/vendor-licenses/debian/libglx0.txt` |
| `libgme0` | 0.6.3-6 | game-music-emu 0.6.3-6 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libgme0.txt` |
| `libgmp10` | 2:6.2.1+dfsg1-1.1 | gmp 2:6.2.1+dfsg1-1.1 | GPL-2.0-or-later OR LGPL-3.0-or-later | `app/vendor-licenses/debian/libgmp10.txt` |
| `libgnutls30` | 3.7.9-2+deb12u5 | gnutls28 3.7.9-2+deb12u5 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libgnutls30.txt` |
| `libgomp1` | 12.2.0-14+deb12u1 | gcc-12 12.2.0-14+deb12u1 | GPL-3.0-or-later WITH GCC-exception-3.1 | `app/vendor-licenses/debian/libgomp1.txt` |
| `libgpg-error0` | 1.46-1 | libgpg-error 1.46-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libgpg-error0.txt` |
| `libgraphite2-3` | 1.3.14-1 | graphite2 1.3.14-1 | LGPL-2.1-or-later OR MPL-1.1 OR GPL-2.0-or-later | `app/vendor-licenses/debian/libgraphite2-3.txt` |
| `libgsm1` | 1.0.22-1 | libgsm 1.0.22-1 | TU-Berlin-2.0 | `app/vendor-licenses/debian/libgsm1.txt` |
| `libgssapi-krb5-2` | 1.20.1-2+deb12u4 | krb5 1.20.1-2+deb12u4 | MIT | `app/vendor-licenses/debian/libgssapi-krb5-2.txt` |
| `libgstreamer-plugins-base1.0-0` | 1.22.0-3+deb12u7 | gst-plugins-base1.0 1.22.0-3+deb12u7 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libgstreamer-plugins-base1.0-0.txt` |
| `libgstreamer1.0-0` | 1.22.0-2+deb12u1 | gstreamer1.0 1.22.0-2+deb12u1 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libgstreamer1.0-0.txt` |
| `libgtk-3-0` | 3.24.38-2~deb12u3 | gtk+3.0 3.24.38-2~deb12u3 | LGPL-2.0-or-later AND LGPL-2.1-or-later AND MIT | `app/vendor-licenses/debian/libgtk-3-0.txt` |
| `libgudev-1.0-0` | 237-2 | libgudev 237-2 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libgudev-1.0-0.txt` |
| `libharfbuzz-subset0` | 6.0.0+dfsg-3 | harfbuzz 6.0.0+dfsg-3 | MIT | `app/vendor-licenses/debian/libharfbuzz-subset0.txt` |
| `libharfbuzz0b` | 6.0.0+dfsg-3 | harfbuzz 6.0.0+dfsg-3 | MIT | `app/vendor-licenses/debian/libharfbuzz0b.txt` |
| `libhogweed6` | 3.8.1-2 | nettle 3.8.1-2 | LGPL-3.0-or-later OR GPL-2.0-or-later | `app/vendor-licenses/debian/libhogweed6.txt` |
| `libhwy1` | 1.0.3-3+deb12u1 | highway 1.0.3-3+deb12u1 | Apache-2.0 | `app/vendor-licenses/debian/libhwy1.txt` |
| `libice6` | 2:1.0.10-1 | libice 2:1.0.10-1 | MIT | `app/vendor-licenses/debian/libice6.txt` |
| `libicu72` | 72.1-3+deb12u1 | icu 72.1-3+deb12u1 | MIT | `app/vendor-licenses/debian/libicu72.txt` |
| `libidn2-0` | 2.3.3-1+b1 | libidn2 2.3.3-1 | GPL-3.0-or-later | `app/vendor-licenses/debian/libidn2-0.txt` |
| `libiec61883-0` | 1.2.0-6+b1 | libiec61883 1.2.0-6 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libiec61883-0.txt` |
| `libinput10` | 1.22.1-1+deb12u1 | libinput 1.22.1-1+deb12u1 | MIT | `app/vendor-licenses/debian/libinput10.txt` |
| `libjack-jackd2-0` | 1.9.21~dfsg-3 | jackd2 1.9.21~dfsg-3 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libjack-jackd2-0.txt` |
| `libjpeg62-turbo` | 1:2.1.5-2 | libjpeg-turbo 1:2.1.5-2 | LicenseRef-BSD-BY-LC-NE | `app/vendor-licenses/debian/libjpeg62-turbo.txt` |
| `libjxl0.7` | 0.7.0-10+deb12u1 | jpeg-xl 0.7.0-10+deb12u1 | BSD-3-Clause | `app/vendor-licenses/debian/libjxl0.7.txt` |
| `libk5crypto3` | 1.20.1-2+deb12u4 | krb5 1.20.1-2+deb12u4 | MIT | `app/vendor-licenses/debian/libk5crypto3.txt` |
| `libkeyutils1` | 1.6.3-2 | keyutils 1.6.3-2 | GPL-2.0-or-later | `app/vendor-licenses/debian/libkeyutils1.txt` |
| `libkrb5-3` | 1.20.1-2+deb12u4 | krb5 1.20.1-2+deb12u4 | MIT | `app/vendor-licenses/debian/libkrb5-3.txt` |
| `libkrb5support0` | 1.20.1-2+deb12u4 | krb5 1.20.1-2+deb12u4 | MIT | `app/vendor-licenses/debian/libkrb5support0.txt` |
| `liblapack3` | 3.11.0-2 | lapack 3.11.0-2 | BSD-3-Clause | `app/vendor-licenses/debian/liblapack3.txt` |
| `liblcms2-2` | 2.14-2 | lcms2 2.14-2 | MIT | `app/vendor-licenses/debian/liblcms2-2.txt` |
| `liblilv-0-0` | 0.24.14-1 | lilv 0.24.14-1 | ISC | `app/vendor-licenses/debian/liblilv-0-0.txt` |
| `libltdl7` | 2.4.7-7~deb12u1 | libtool 2.4.7-7~deb12u1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libltdl7.txt` |
| `liblua5.2-0` | 5.2.4-3 | lua5.2 5.2.4-3 | MIT | `app/vendor-licenses/debian/liblua5.2-0.txt` |
| `liblz4-1` | 1.9.4-1 | lz4 1.9.4-1 | BSD-2-Clause | `app/vendor-licenses/debian/liblz4-1.txt` |
| `liblzma5` | 5.4.1-1+deb12u1 | xz-utils 5.4.1-1+deb12u1 | LicenseRef-Public-Domain | `app/vendor-licenses/debian/liblzma5.txt` |
| `libmbedcrypto7` | 2.28.3-1 | mbedtls 2.28.3-1 | Apache-2.0 | `app/vendor-licenses/debian/libmbedcrypto7.txt` |
| `libmd0` | 1.0.4-2 | libmd 1.0.4-2 | BSD-3-Clause | `app/vendor-licenses/debian/libmd0.txt` |
| `libmd4c0` | 0.4.8-1 | md4c 0.4.8-1 | MIT | `app/vendor-licenses/debian/libmd4c0.txt` |
| `libmfx1` | 22.5.4-1 | intel-mediasdk 22.5.4-1 | MIT | `app/vendor-licenses/debian/libmfx1.txt` |
| `libminizip1` | 1.1-8+deb12u1 | minizip 1.1-8+deb12u1 | Zlib | `app/vendor-licenses/debian/libminizip1.txt` |
| `libmount1` | 2.38.1-5+deb12u4 | util-linux 2.38.1-5+deb12u4 | GPL-2.0-or-later | `app/vendor-licenses/debian/libmount1.txt` |
| `libmp3lame0` | 3.100-6 | lame 3.100-6 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libmp3lame0.txt` |
| `libmpg123-0` | 1.31.2-1+deb12u1 | mpg123 1.31.2-1+deb12u1 | LGPL-2.1-only | `app/vendor-licenses/debian/libmpg123-0.txt` |
| `libmtdev1` | 1.1.6-1 | mtdev 1.1.6-1 | MIT | `app/vendor-licenses/debian/libmtdev1.txt` |
| `libmujs2` | 1.3.2-1 | mujs 1.3.2-1 | ISC | `app/vendor-licenses/debian/libmujs2.txt` |
| `libmysofa1` | 1.3.1~dfsg0-1 | libmysofa 1.3.1~dfsg0-1 | BSD-3-Clause | `app/vendor-licenses/debian/libmysofa1.txt` |
| `libncursesw6` | 6.4-4 | ncurses 6.4-4 | MIT | `app/vendor-licenses/debian/libncursesw6.txt` |
| `libnettle8` | 3.8.1-2 | nettle 3.8.1-2 | LGPL-3.0-or-later OR GPL-2.0-or-later | `app/vendor-licenses/debian/libnettle8.txt` |
| `libnsl2` | 1.3.0-2 | libnsl 1.3.0-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libnsl2.txt` |
| `libnspr4` | 2:4.35-1 | nspr 2:4.35-1 | MPL-2.0 | `app/vendor-licenses/debian/libnspr4.txt` |
| `libnss3` | 2:3.87.1-1+deb12u1 | nss 2:3.87.1-1+deb12u1 | MPL-2.0 | `app/vendor-licenses/debian/libnss3.txt` |
| `libnuma1` | 2.0.16-1 | numactl 2.0.16-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libnuma1.txt` |
| `libogg0` | 1.3.5-3 | libogg 1.3.5-3 | BSD-3-Clause | `app/vendor-licenses/debian/libogg0.txt` |
| `libopenal1` | 1:1.19.1-2 | openal-soft 1:1.19.1-2 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libopenal1.txt` |
| `libopengl0` | 1.6.0-1 | libglvnd 1.6.0-1 | MIT | `app/vendor-licenses/debian/libopengl0.txt` |
| `libopenjp2-7` | 2.5.0-2+deb12u2 | openjpeg2 2.5.0-2+deb12u2 | BSD-2-Clause | `app/vendor-licenses/debian/libopenjp2-7.txt` |
| `libopenmpt0` | 0.6.9-1 | libopenmpt 0.6.9-1 | BSD-3-Clause | `app/vendor-licenses/debian/libopenmpt0.txt` |
| `libopus0` | 1.3.1-3 | opus 1.3.1-3 | BSD-3-Clause | `app/vendor-licenses/debian/libopus0.txt` |
| `liborc-0.4-0` | 1:0.4.33-2 | orc 1:0.4.33-2 | BSD-2-Clause | `app/vendor-licenses/debian/liborc-0.4-0.txt` |
| `libp11-kit0` | 0.24.1-2 | p11-kit 0.24.1-2 | BSD-3-Clause | `app/vendor-licenses/debian/libp11-kit0.txt` |
| `libpango-1.0-0` | 1.50.12+ds-1 | pango1.0 1.50.12+ds-1 | LGPL-2.0-or-later AND LGPL-2.1-or-later | `app/vendor-licenses/debian/libpango-1.0-0.txt` |
| `libpangocairo-1.0-0` | 1.50.12+ds-1 | pango1.0 1.50.12+ds-1 | LGPL-2.0-or-later AND LGPL-2.1-or-later | `app/vendor-licenses/debian/libpangocairo-1.0-0.txt` |
| `libpangoft2-1.0-0` | 1.50.12+ds-1 | pango1.0 1.50.12+ds-1 | LGPL-2.0-or-later AND LGPL-2.1-or-later | `app/vendor-licenses/debian/libpangoft2-1.0-0.txt` |
| `libpcaudio0` | 1.2-2 | pcaudiolib 1.2-2 | GPL-3.0-or-later | `app/vendor-licenses/debian/libpcaudio0.txt` |
| `libpcre2-16-0` | 10.42-1+deb12u2 | pcre2 10.42-1+deb12u2 | LicenseRef-BSD-3-clause-Cambridge | `app/vendor-licenses/debian/libpcre2-16-0.txt` |
| `libpcre2-8-0` | 10.42-1+deb12u2 | pcre2 10.42-1+deb12u2 | LicenseRef-BSD-3-clause-Cambridge | `app/vendor-licenses/debian/libpcre2-8-0.txt` |
| `libpipewire-0.3-0` | 1.4.2-1~bpo12+1 | pipewire 1.4.2-1~bpo12+1 | MIT | `app/vendor-licenses/debian/libpipewire-0.3-0.txt` |
| `libpixman-1-0` | 0.42.2-1 | pixman 0.42.2-1 | MIT | `app/vendor-licenses/debian/libpixman-1-0.txt` |
| `libplacebo208` | 4.208.0-3 | libplacebo 4.208.0-3 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libplacebo208.txt` |
| `libpng16-16` | 1.6.39-2+deb12u1 | libpng1.6 1.6.39-2+deb12u1 | Libpng | `app/vendor-licenses/debian/libpng16-16.txt` |
| `libpocketsphinx3` | 0.8+5prealpha+1-15 | pocketsphinx 0.8+5prealpha+1-15 | BSD-2-Clause | `app/vendor-licenses/debian/libpocketsphinx3.txt` |
| `libpostproc56` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libpostproc56.txt` |
| `libproxy1v5` | 0.4.18-1.2 | libproxy 0.4.18-1.2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libproxy1v5.txt` |
| `libpulse0` | 16.1+dfsg1-2+b1 | pulseaudio 16.1+dfsg1-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libpulse0.txt` |
| `libpulsedsp` | 16.1+dfsg1-2+b1 | pulseaudio 16.1+dfsg1-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libpulsedsp.txt` |
| `libpython3.11` | 3.11.2-6+deb12u9 | python3.11 3.11.2-6+deb12u9 | PSF-2.0 | `app/vendor-licenses/debian/libpython3.11.txt` |
| `libqt6core6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6core6.txt` |
| `libqt6dbus6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6dbus6.txt` |
| `libqt6gui6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6gui6.txt` |
| `libqt6network6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6network6.txt` |
| `libqt6opengl6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6opengl6.txt` |
| `libqt6openglwidgets6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6openglwidgets6.txt` |
| `libqt6positioning6` | 6.4.2-1 | qt6-positioning 6.4.2-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6positioning6.txt` |
| `libqt6printsupport6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6printsupport6.txt` |
| `libqt6qml6` | 6.4.2+dfsg-1 | qt6-declarative 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6qml6.txt` |
| `libqt6qmlmodels6` | 6.4.2+dfsg-1 | qt6-declarative 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6qmlmodels6.txt` |
| `libqt6quick6` | 6.4.2+dfsg-1 | qt6-declarative 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6quick6.txt` |
| `libqt6quickwidgets6` | 6.4.2+dfsg-1 | qt6-declarative 6.4.2+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6quickwidgets6.txt` |
| `libqt6sql6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6sql6.txt` |
| `libqt6sql6-sqlite` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6sql6-sqlite.txt` |
| `libqt6test6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6test6.txt` |
| `libqt6webchannel6` | 6.4.2-1 | qt6-webchannel 6.4.2-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6webchannel6.txt` |
| `libqt6webengine6-data` | 6.4.2-final+dfsg-1 | qt6-webengine 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6webengine6-data.txt` |
| `libqt6webenginecore6` | 6.4.2-final+dfsg-1 | qt6-webengine 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6webenginecore6.txt` |
| `libqt6webenginecore6-bin` | 6.4.2-final+dfsg-1 | qt6-webengine 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6webenginecore6-bin.txt` |
| `libqt6webenginequick6` | 6.4.2-final+dfsg-1 | qt6-webengine 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6webenginequick6.txt` |
| `libqt6webenginewidgets6` | 6.4.2-final+dfsg-1 | qt6-webengine 6.4.2-final+dfsg-1 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6webenginewidgets6.txt` |
| `libqt6widgets6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6widgets6.txt` |
| `libqt6xml6` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/libqt6xml6.txt` |
| `libquadmath0` | 12.2.0-14+deb12u1 | gcc-12 12.2.0-14+deb12u1 | GPL-3.0-or-later WITH GCC-exception-3.1 | `app/vendor-licenses/debian/libquadmath0.txt` |
| `librabbitmq4` | 0.11.0-1+deb12u1 | librabbitmq 0.11.0-1+deb12u1 | MIT | `app/vendor-licenses/debian/librabbitmq4.txt` |
| `librav1e0` | 0.5.1-6 | rust-rav1e 0.5.1-6 | BSD-2-Clause | `app/vendor-licenses/debian/librav1e0.txt` |
| `libraw1394-11` | 2.1.2-2 | libraw1394 2.1.2-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libraw1394-11.txt` |
| `libre2-9` | 20220601+dfsg-1+b1 | re2 20220601+dfsg-1 | BSD-3-Clause | `app/vendor-licenses/debian/libre2-9.txt` |
| `librist4` | 0.2.7+dfsg-1 | librist 0.2.7+dfsg-1 | BSD-2-Clause | `app/vendor-licenses/debian/librist4.txt` |
| `librsvg2-2` | 2.54.7+dfsg-1~deb12u1 | librsvg 2.54.7+dfsg-1~deb12u1 | LGPL-2.0-or-later | `app/vendor-licenses/debian/librsvg2-2.txt` |
| `librubberband2` | 3.1.2+dfsg0-1 | rubberband 3.1.2+dfsg0-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/librubberband2.txt` |
| `libsamplerate0` | 0.2.2-3 | libsamplerate 0.2.2-3 | BSD-2-Clause | `app/vendor-licenses/debian/libsamplerate0.txt` |
| `libsdl2-2.0-0` | 2.26.5+dfsg-1 | libsdl2 2.26.5+dfsg-1 | Zlib | `app/vendor-licenses/debian/libsdl2-2.0-0.txt` |
| `libseat1` | 0.7.0-6 | seatd 0.7.0-6 | MIT | `app/vendor-licenses/debian/libseat1.txt` |
| `libselinux1` | 3.4-1+b6 | libselinux 3.4-1 | LicenseRef-Public-Domain | `app/vendor-licenses/debian/libselinux1.txt` |
| `libserd-0-0` | 0.30.16-1 | serd 0.30.16-1 | ISC | `app/vendor-licenses/debian/libserd-0-0.txt` |
| `libshine3` | 3.1.1-2 | shine 3.1.1-2 | LGPL-2.0-only | `app/vendor-licenses/debian/libshine3.txt` |
| `libsixel1` | 1.10.3-3 | libsixel 1.10.3-3 | MIT | `app/vendor-licenses/debian/libsixel1.txt` |
| `libslang2` | 2.3.3-3 | slang2 2.3.3-3 | GPL-2.0-or-later | `app/vendor-licenses/debian/libslang2.txt` |
| `libsm6` | 2:1.2.3-1 | libsm 2:1.2.3-1 | MIT | `app/vendor-licenses/debian/libsm6.txt` |
| `libsnappy1v5` | 1.1.9-3 | snappy 1.1.9-3 | BSD-3-Clause | `app/vendor-licenses/debian/libsnappy1v5.txt` |
| `libsndfile1` | 1.2.0-1+deb12u1 | libsndfile 1.2.0-1+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libsndfile1.txt` |
| `libsndio7.0` | 1.9.0-0.3+b2 | sndio 1.9.0-0.3 | ISC | `app/vendor-licenses/debian/libsndio7.0.txt` |
| `libsonic0` | 0.2.0-12 | sonic 0.2.0-12 | Apache-2.0 | `app/vendor-licenses/debian/libsonic0.txt` |
| `libsord-0-0` | 0.16.14+git221008-1 | sord 0.16.14+git221008-1 | ISC | `app/vendor-licenses/debian/libsord-0-0.txt` |
| `libsoxr0` | 0.1.3-4 | libsoxr 0.1.3-4 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libsoxr0.txt` |
| `libspeex1` | 1.2.1-2 | speex 1.2.1-2 | BSD-3-Clause | `app/vendor-licenses/debian/libspeex1.txt` |
| `libspeexdsp1` | 1.2.1-1 | speexdsp 1.2.1-1 | BSD-3-Clause | `app/vendor-licenses/debian/libspeexdsp1.txt` |
| `libsphinxbase3` | 0.8+5prealpha+1-16 | sphinxbase 0.8+5prealpha+1-16 | BSD-2-Clause | `app/vendor-licenses/debian/libsphinxbase3.txt` |
| `libsqlite3-0` | 3.40.1-2+deb12u2 | sqlite3 3.40.1-2+deb12u2 | LicenseRef-Public-Domain | `app/vendor-licenses/debian/libsqlite3-0.txt` |
| `libsratom-0-0` | 0.6.14-1 | sratom 0.6.14-1 | ISC | `app/vendor-licenses/debian/libsratom-0-0.txt` |
| `libsrt1.5-gnutls` | 1.5.1-1+deb12u1 | srt 1.5.1-1+deb12u1 | MPL-2.0 | `app/vendor-licenses/debian/libsrt1.5-gnutls.txt` |
| `libssh-gcrypt-4` | 0.10.6-0+deb12u2 | libssh 0.10.6-0+deb12u2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libssh-gcrypt-4.txt` |
| `libssl3` | 3.0.20-1~deb12u2 | openssl 3.0.20-1~deb12u2 | Apache-2.0 | `app/vendor-licenses/debian/libssl3.txt` |
| `libstdc++6` | 12.2.0-14+deb12u1 | gcc-12 12.2.0-14+deb12u1 | GPL-3.0-or-later WITH GCC-exception-3.1 | `app/vendor-licenses/debian/libstdc++6.txt` |
| `libsvtav1enc1` | 1.4.1+dfsg-1 | svt-av1 1.4.1+dfsg-1 | BSD-3-Clause-Clear | `app/vendor-licenses/debian/libsvtav1enc1.txt` |
| `libswresample4` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libswresample4.txt` |
| `libswscale6` | 7:5.1.9-0+deb12u1 | ffmpeg 7:5.1.9-0+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libswscale6.txt` |
| `libsystemd0` | 252.39-1~deb12u2 | systemd 252.39-1~deb12u2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libsystemd0.txt` |
| `libtasn1-6` | 4.19.0-2+deb12u1 | libtasn1-6 4.19.0-2+deb12u1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libtasn1-6.txt` |
| `libtdb1` | 2:1.4.13+samba4.22.8+dfsg-0+deb13u1~bpo12+trim.0+b20261023.57 | samba 4:4.22.8+dfsg-0+deb13u1~bpo12+trim.0+b20261023.57 | GPL-3.0-or-later | `app/vendor-licenses/debian/libtdb1.txt` |
| `libthai0` | 0.1.29-1 | libthai 0.1.29-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libthai0.txt` |
| `libtheora0` | 1.1.1+dfsg.1-16.1+deb12u1 | libtheora 1.1.1+dfsg.1-16.1+deb12u1 | BSD-3-Clause | `app/vendor-licenses/debian/libtheora0.txt` |
| `libtinfo6` | 6.4-4 | ncurses 6.4-4 | MIT | `app/vendor-licenses/debian/libtinfo6.txt` |
| `libtirpc3` | 1.3.3+ds-1 | libtirpc 1.3.3+ds-1 | BSD-3-Clause | `app/vendor-licenses/debian/libtirpc3.txt` |
| `libts0` | 1.22-1+b1 | tslib 1.22-1 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libts0.txt` |
| `libtwolame0` | 0.4.0-2 | twolame 0.4.0-2 | LGPL-2.0-or-later | `app/vendor-licenses/debian/libtwolame0.txt` |
| `libuchardet0` | 0.0.7-1 | uchardet 0.0.7-1 | MPL-1.1 OR GPL-2.0-or-later OR LGPL-2.1-or-later | `app/vendor-licenses/debian/libuchardet0.txt` |
| `libudev1` | 252.39-1~deb12u2 | systemd 252.39-1~deb12u2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libudev1.txt` |
| `libudfread0` | 1.1.2-1 | libudfread 1.1.2-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libudfread0.txt` |
| `libunistring2` | 1.0-2 | libunistring 1.0-2 | LGPL-3.0-or-later OR GPL-2.0-or-later | `app/vendor-licenses/debian/libunistring2.txt` |
| `libunwind8` | 1.6.2-3 | libunwind 1.6.2-3 | MIT | `app/vendor-licenses/debian/libunwind8.txt` |
| `libusb-1.0-0` | 2:1.0.26-1 | libusb-1.0 2:1.0.26-1 | LGPL-2.1-or-later | `app/vendor-licenses/debian/libusb-1.0-0.txt` |
| `libuuid1` | 2.38.1-5+deb12u4 | util-linux 2.38.1-5+deb12u4 | GPL-2.0-or-later | `app/vendor-licenses/debian/libuuid1.txt` |
| `libva-drm2` | 2.17.0-1 | libva 2.17.0-1 | MIT | `app/vendor-licenses/debian/libva-drm2.txt` |
| `libva-wayland2` | 2.17.0-1 | libva 2.17.0-1 | MIT | `app/vendor-licenses/debian/libva-wayland2.txt` |
| `libva-x11-2` | 2.17.0-1 | libva 2.17.0-1 | MIT | `app/vendor-licenses/debian/libva-x11-2.txt` |
| `libva2` | 2.17.0-1 | libva 2.17.0-1 | MIT | `app/vendor-licenses/debian/libva2.txt` |
| `libvdpau1` | 1.5-2 | libvdpau 1.5-2 | MIT | `app/vendor-licenses/debian/libvdpau1.txt` |
| `libvidstab1.1` | 1.1.0-2+b1 | libvidstab 1.1.0-2 | GPL-2.0-or-later | `app/vendor-licenses/debian/libvidstab1.1.txt` |
| `libvorbis0a` | 1.3.7-1 | libvorbis 1.3.7-1 | BSD-3-Clause | `app/vendor-licenses/debian/libvorbis0a.txt` |
| `libvorbisenc2` | 1.3.7-1 | libvorbis 1.3.7-1 | BSD-3-Clause | `app/vendor-licenses/debian/libvorbisenc2.txt` |
| `libvorbisfile3` | 1.3.7-1 | libvorbis 1.3.7-1 | BSD-3-Clause | `app/vendor-licenses/debian/libvorbisfile3.txt` |
| `libvpx7` | 1.12.0-1+deb12u4 | libvpx 1.12.0-1+deb12u4 | BSD-3-Clause | `app/vendor-licenses/debian/libvpx7.txt` |
| `libvulkan1` | 1.4.341.0-1 | vulkan-loader 1.4.341.0-1 | Apache-2.0 | `app/vendor-licenses/debian/libvulkan1.txt` |
| `libwacom9` | 2.6.0-1 | libwacom 2.6.0-1 | MIT | `app/vendor-licenses/debian/libwacom9.txt` |
| `libwayland-client0` | 1.23.0-1~bpo12+1 | wayland 1.23.0-1~bpo12+1 | MIT | `app/vendor-licenses/debian/libwayland-client0.txt` |
| `libwayland-cursor0` | 1.23.0-1~bpo12+1 | wayland 1.23.0-1~bpo12+1 | MIT | `app/vendor-licenses/debian/libwayland-cursor0.txt` |
| `libwayland-egl1` | 1.23.0-1~bpo12+1 | wayland 1.23.0-1~bpo12+1 | MIT | `app/vendor-licenses/debian/libwayland-egl1.txt` |
| `libwayland-server0` | 1.23.0-1~bpo12+1 | wayland 1.23.0-1~bpo12+1 | MIT | `app/vendor-licenses/debian/libwayland-server0.txt` |
| `libwebp7` | 1.2.4-0.2+deb12u1 | libwebp 1.2.4-0.2+deb12u1 | BSD-3-Clause | `app/vendor-licenses/debian/libwebp7.txt` |
| `libwebpdemux2` | 1.2.4-0.2+deb12u1 | libwebp 1.2.4-0.2+deb12u1 | BSD-3-Clause | `app/vendor-licenses/debian/libwebpdemux2.txt` |
| `libwebpmux3` | 1.2.4-0.2+deb12u1 | libwebp 1.2.4-0.2+deb12u1 | BSD-3-Clause | `app/vendor-licenses/debian/libwebpmux3.txt` |
| `libwebrtc-audio-processing1` | 0.3-1+b1 | webrtc-audio-processing 0.3-1 | BSD-3-Clause | `app/vendor-licenses/debian/libwebrtc-audio-processing1.txt` |
| `libwlroots10` | 0.15.1-6 | wlroots 0.15.1-6 | MIT | `app/vendor-licenses/debian/libwlroots10.txt` |
| `libwrap0` | 7.6.q-32 | tcp-wrappers 7.6.q-32 | LicenseRef-TCP-wrappers | `app/vendor-licenses/debian/libwrap0.txt` |
| `libx11-6` | 2:1.8.4-2+deb12u2 | libx11 2:1.8.4-2+deb12u2 | MIT | `app/vendor-licenses/debian/libx11-6.txt` |
| `libx11-xcb1` | 2:1.8.4-2+deb12u2 | libx11 2:1.8.4-2+deb12u2 | MIT | `app/vendor-licenses/debian/libx11-xcb1.txt` |
| `libx264-164` | 2:0.164.3095+gitbaee400-3 | x264 2:0.164.3095+gitbaee400-3 | GPL-2.0-or-later | `app/vendor-licenses/debian/libx264-164.txt` |
| `libx265-199` | 3.5-2+b1 | x265 3.5-2 | GPL-2.0-or-later | `app/vendor-licenses/debian/libx265-199.txt` |
| `libxau6` | 1:1.0.9-1 | libxau 1:1.0.9-1 | MIT | `app/vendor-licenses/debian/libxau6.txt` |
| `libxcb-composite0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-composite0.txt` |
| `libxcb-dri3-0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-dri3-0.txt` |
| `libxcb-glx0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-glx0.txt` |
| `libxcb-icccm4` | 0.4.1-1.1 | xcb-util-wm 0.4.1-1.1 | MIT | `app/vendor-licenses/debian/libxcb-icccm4.txt` |
| `libxcb-image0` | 0.4.0-2 | xcb-util-image 0.4.0-2 | MIT | `app/vendor-licenses/debian/libxcb-image0.txt` |
| `libxcb-keysyms1` | 0.4.0-1+b2 | xcb-util-keysyms 0.4.0-1 | MIT | `app/vendor-licenses/debian/libxcb-keysyms1.txt` |
| `libxcb-present0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-present0.txt` |
| `libxcb-randr0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-randr0.txt` |
| `libxcb-render-util0` | 0.3.9-1+b1 | xcb-util-renderutil 0.3.9-1 | MIT | `app/vendor-licenses/debian/libxcb-render-util0.txt` |
| `libxcb-render0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-render0.txt` |
| `libxcb-res0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-res0.txt` |
| `libxcb-shape0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-shape0.txt` |
| `libxcb-shm0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-shm0.txt` |
| `libxcb-sync1` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-sync1.txt` |
| `libxcb-util1` | 0.4.0-1+b1 | xcb-util 0.4.0-1 | MIT | `app/vendor-licenses/debian/libxcb-util1.txt` |
| `libxcb-xfixes0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-xfixes0.txt` |
| `libxcb-xinput0` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-xinput0.txt` |
| `libxcb-xkb1` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb-xkb1.txt` |
| `libxcb1` | 1.15-1 | libxcb 1.15-1 | MIT | `app/vendor-licenses/debian/libxcb1.txt` |
| `libxcomposite1` | 1:0.4.5-1 | libxcomposite 1:0.4.5-1 | MIT | `app/vendor-licenses/debian/libxcomposite1.txt` |
| `libxcursor1` | 1:1.2.1-1 | libxcursor 1:1.2.1-1 | MIT | `app/vendor-licenses/debian/libxcursor1.txt` |
| `libxcvt0` | 0.1.2-1 | libxcvt 0.1.2-1 | MIT | `app/vendor-licenses/debian/libxcvt0.txt` |
| `libxdamage1` | 1:1.1.6-1 | libxdamage 1:1.1.6-1 | MIT | `app/vendor-licenses/debian/libxdamage1.txt` |
| `libxdmcp6` | 1:1.1.2-3 | libxdmcp 1:1.1.2-3 | MIT | `app/vendor-licenses/debian/libxdmcp6.txt` |
| `libxdo3` | 1:3.20160805.1-5 | xdotool 1:3.20160805.1-5 | BSD-3-Clause | `app/vendor-licenses/debian/libxdo3.txt` |
| `libxext6` | 2:1.3.4-1+b1 | libxext 2:1.3.4-1 | MIT | `app/vendor-licenses/debian/libxext6.txt` |
| `libxfixes3` | 1:6.0.0-2 | libxfixes 1:6.0.0-2 | MIT | `app/vendor-licenses/debian/libxfixes3.txt` |
| `libxfont2` | 1:2.0.6-1 | libxfont 1:2.0.6-1 | MIT | `app/vendor-licenses/debian/libxfont2.txt` |
| `libxi6` | 2:1.8-1+b1 | libxi 2:1.8-1 | MIT | `app/vendor-licenses/debian/libxi6.txt` |
| `libxinerama1` | 2:1.1.4-3 | libxinerama 2:1.1.4-3 | MIT | `app/vendor-licenses/debian/libxinerama1.txt` |
| `libxkbcommon-x11-0` | 1.5.0-1 | libxkbcommon 1.5.0-1 | MIT | `app/vendor-licenses/debian/libxkbcommon-x11-0.txt` |
| `libxkbcommon0` | 1.5.0-1 | libxkbcommon 1.5.0-1 | MIT | `app/vendor-licenses/debian/libxkbcommon0.txt` |
| `libxkbfile1` | 1:1.1.0-1 | libxkbfile 1:1.1.0-1 | MIT | `app/vendor-licenses/debian/libxkbfile1.txt` |
| `libxml2` | 2.9.14+dfsg-1.3~deb12u5 | libxml2 2.9.14+dfsg-1.3~deb12u5 | MIT | `app/vendor-licenses/debian/libxml2.txt` |
| `libxmuu1` | 2:1.1.3-3 | libxmu 2:1.1.3-3 | MIT | `app/vendor-licenses/debian/libxmuu1.txt` |
| `libxpresent1` | 1.0.0-2+b10 | libxpresent 1.0.0-2 | MIT | `app/vendor-licenses/debian/libxpresent1.txt` |
| `libxrandr2` | 2:1.5.2-2+b1 | libxrandr 2:1.5.2-2 | MIT | `app/vendor-licenses/debian/libxrandr2.txt` |
| `libxrender1` | 1:0.9.10-1.1 | libxrender 1:0.9.10-1.1 | MIT | `app/vendor-licenses/debian/libxrender1.txt` |
| `libxshmfence1` | 1.3-1 | libxshmfence 1.3-1 | MIT | `app/vendor-licenses/debian/libxshmfence1.txt` |
| `libxslt1.1` | 1.1.35-1+deb12u3 | libxslt 1.1.35-1+deb12u3 | MIT | `app/vendor-licenses/debian/libxslt1.1.txt` |
| `libxss1` | 1:1.2.3-1 | libxss 1:1.2.3-1 | MIT | `app/vendor-licenses/debian/libxss1.txt` |
| `libxtst6` | 2:1.2.3-1.1 | libxtst 2:1.2.3-1.1 | MIT | `app/vendor-licenses/debian/libxtst6.txt` |
| `libxv1` | 2:1.0.11-1.1 | libxv 2:1.0.11-1.1 | MIT | `app/vendor-licenses/debian/libxv1.txt` |
| `libxvidcore4` | 2:1.3.7-1 | xvidcore 2:1.3.7-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libxvidcore4.txt` |
| `libxxf86dga1` | 2:1.1.5-1 | libxxf86dga 2:1.1.5-1 | MIT | `app/vendor-licenses/debian/libxxf86dga1.txt` |
| `libxxf86vm1` | 1:1.1.4-1+b2 | libxxf86vm 1:1.1.4-1 | MIT | `app/vendor-licenses/debian/libxxf86vm1.txt` |
| `libzimg2` | 3.0.4+ds1-1 | zimg 3.0.4+ds1-1 | WTFPL | `app/vendor-licenses/debian/libzimg2.txt` |
| `libzmq5` | 4.3.4-6 | zeromq3 4.3.4-6 | LGPL-3.0-or-later WITH LicenseRef-ZMQ-exception | `app/vendor-licenses/debian/libzmq5.txt` |
| `libzstd1` | 1.5.4+dfsg2-5 | libzstd 1.5.4+dfsg2-5 | BSD-3-Clause OR GPL-2.0-only | `app/vendor-licenses/debian/libzstd1.txt` |
| `libzvbi0` | 0.2.41-1 | zvbi 0.2.41-1 | GPL-2.0-or-later | `app/vendor-licenses/debian/libzvbi0.txt` |
| `mpv` | 0.35.1-4 | mpv 0.35.1-4 | LGPL-2.1-or-later | `app/vendor-licenses/debian/mpv.txt` |
| `ocl-icd-libopencl1` | 2.3.1-1 | ocl-icd 2.3.1-1 | BSD-2-Clause | `app/vendor-licenses/debian/ocl-icd-libopencl1.txt` |
| `pulseaudio` | 16.1+dfsg1-2+b1 | pulseaudio 16.1+dfsg1-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/pulseaudio.txt` |
| `pulseaudio-utils` | 16.1+dfsg1-2+b1 | pulseaudio 16.1+dfsg1-2 | LGPL-2.1-or-later | `app/vendor-licenses/debian/pulseaudio-utils.txt` |
| `python3-pyqt6` | 6.4.2-1 | pyqt6 6.4.2-1 | GPL-3.0-only | `app/vendor-licenses/debian/python3-pyqt6.txt` |
| `python3-pyqt6.qtqml` | 6.4.2-1 | pyqt6 6.4.2-1 | GPL-3.0-only | `app/vendor-licenses/debian/python3-pyqt6.qtqml.txt` |
| `python3-pyqt6.qtwebchannel` | 6.4.2-1 | pyqt6 6.4.2-1 | GPL-3.0-only | `app/vendor-licenses/debian/python3-pyqt6.qtwebchannel.txt` |
| `python3-pyqt6.qtwebengine` | 6.4.0-1 | pyqt6-webengine 6.4.0-1 | GPL-3.0-only | `app/vendor-licenses/debian/python3-pyqt6.qtwebengine.txt` |
| `python3-pyqt6.sip` | 13.4.1-1 | pyqt6-sip 13.4.1-1 | LicenseRef-SIP OR GPL-2.0-only OR GPL-3.0-only | `app/vendor-licenses/debian/python3-pyqt6.sip.txt` |
| `python3-websockets` | 10.4-1 | python-websockets 10.4-1 | BSD-3-Clause | `app/vendor-licenses/debian/python3-websockets.txt` |
| `qt6-gtk-platformtheme` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/qt6-gtk-platformtheme.txt` |
| `qt6-qpa-plugins` | 6.4.2+dfsg-10 | qt6-base 6.4.2+dfsg-10 | LGPL-3.0-only OR GPL-2.0-only | `app/vendor-licenses/debian/qt6-qpa-plugins.txt` |
| `unclutter` | 8-25 | unclutter 8-25 | LicenseRef-Public-Domain | `app/vendor-licenses/debian/unclutter.txt` |
| `x11-utils` | 7.7+5 | x11-utils 7.7+5 | MIT | `app/vendor-licenses/debian/x11-utils.txt` |
| `x11-xserver-utils` | 7.7+9+b1 | x11-xserver-utils 7.7+9 | MIT | `app/vendor-licenses/debian/x11-xserver-utils.txt` |
| `xdotool` | 1:3.20160805.1-5 | xdotool 1:3.20160805.1-5 | BSD-3-Clause | `app/vendor-licenses/debian/xdotool.txt` |
| `xwayland` | 2:22.1.9-1 | xwayland 2:22.1.9-1 | MIT | `app/vendor-licenses/debian/xwayland.txt` |
| `zlib1g` | 1:1.2.13.dfsg-1+deb12u1 | zlib 1:1.2.13.dfsg-1+deb12u1 | Zlib | `app/vendor-licenses/debian/zlib1g.txt` |

## 项目自建组件

- **cage（fnos-tv 自建版）**：版本 0.1.4+fntv.1；许可证 MIT；源码：tools/cage-src/cage-0.1.4（仓库内源码；上游 https://github.com/Hjdskes/cage tag 0.1.4，本地增加 ctl.c 息屏控制 socket）；说明：按 tools/build_cage.sh 由仓内修改版源码构建；对应源码随仓库提供；许可证原文 `app/vendor-licenses/custom/fnos-tv-cage-LICENSE.txt`
- **libva（fnOS mediasrv 副本）**：版本 2.25.0；许可证 MIT；源码：上游 https://github.com/intel/libva（2.25.0 系列）；二进制副本来自 fnOS trim 1.2.1202 系统包 /usr/trim/lib/mediasrv/lib/；说明：取自 fnOS trim 1.2.1202 的 /usr/trim/lib/mediasrv/lib/libva.so.2.2500.0（Intel libva 2.25.0，MIT/Expat）；固定用于匹配 iHD 驱动的 1_20/1_25 入口点，源码对应上游 intel/libva 2.25.0 系列；许可证原文 `app/vendor-licenses/debian/libva.txt`
  - 二进制来源：fnOS trim 1.2.1202 /usr/trim/lib/mediasrv/lib/libva.so.2.2500.0（libva-drm.so.2.2500.0 同包），sha256 见 VENDOR_MANIFEST.json / vendor_baseline.json

## 源码获取

- Debian 12 bookworm 组件的精确源码版本见上表及 `tools/vendor_baseline.json`，
  可从 `https://sources.debian.org/` 或 Debian 源码镜像获取；许可证全文见各包的
  `app/vendor-licenses/debian/<包名>.txt`。
- cage 对应的修改版源码随仓库提供：`tools/cage-src/cage-0.1.4/`（MIT），
  构建脚本 `tools/build_cage.sh`。
- FFmpeg 与 Xwayland 使用 Debian 12 官方包内的二进制（哈希见基线 `deb_blobs`），
  不使用 fnOS `trim` 包的 mediasrv 版本（其构建启用了 `--enable-nonfree`，
  不适合随本 MIT 项目再分发）。

## 说明

- 上述 Debian 二进制均未修改（按原样复制）；许可证文本取自各包随附的
  `/usr/share/doc/<包名>/copyright` 与 `/usr/share/common-licenses/`。
- 随包 Python 文件（PyQt6 / websockets）同样来自对应 Debian 包，未修改。
- 本应用自身以 MIT 发布，不改变第三方组件各自的许可证。
