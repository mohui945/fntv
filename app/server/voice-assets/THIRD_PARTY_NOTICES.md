# 随包第三方组件声明（Third-Party Notices）

本文件随老米TV桌面安装包分发，说明 `app/server/voice-assets/` 下随包携带的
第三方组件、版本、许可证与来源。机器可读清单位于 `fntv_contracts/deps.py`
的 `THIRD_PARTY`，两边新增/升级时必须同步。

安装时本目录会部署到 `/usr/local/share/fnos-tv/THIRD_PARTY_NOTICES.md`，
许可证全文部署到 `/usr/local/share/fnos-tv/licenses/`。

| 组件 | 版本 | 许可证 | 上游来源 | 随包位置 |
|---|---|---|---|---|
| pypinyin | 0.55.0 | MIT | https://github.com/mozillazg/python-pinyin | `pinyin/` |
| espeak-ng | 1.51+dfsg-10+deb12u2（Debian 12） | GPL-3.0-or-later | https://github.com/espeak-ng/espeak-ng | `tts/espeak-ng`、`tts/data/`、`tts/lib/libespeak-ng.so.1` |
| pcaudiolib（libpcaudio） | 1.2-2（Debian 12） | GPL-3.0-or-later（含 BSD-3-Clause 代码） | https://github.com/espeak-ng/pcaudiolib | `tts/lib/libpcaudio.so.0*` |
| sonic（libsonic） | 0.2.0-12（Debian 12） | Apache-2.0 | https://github.com/waywardgeek/sonic | `tts/lib/libsonic.so.0*` |
| cffi | 2.1.1 | MIT-0（MIT No Attribution） | https://github.com/python-cffi/cffi | `voice-py/cffi/`、`_cffi_backend.cpython-311-x86_64-linux-gnu.so` |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser | `voice-py/pycparser/` |
| srt | 3.5.3 | MIT | https://github.com/cdown/srt | `voice-py/srt.py` |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | https://github.com/tqdm/tqdm | `voice-py/tqdm/` |
| edge-tts 播音腔运行时 | 7.4.2（含 aiohttp 3.14.5 / certifi 2026.11.20 等依赖） | LGPL-3.0-only AND MIT；依赖分别见其许可证 | https://github.com/rany2/edge-tts | `edge-tts/` |

许可证与版权全文见 `licenses/`：

- pypinyin：`licenses/pypinyin-MIT.txt`
- espeak-ng：`licenses/espeak-ng-GPL-3.txt`、`licenses/espeak-ng-copyright.txt`
- pcaudiolib：`licenses/pcaudiolib-GPL-3.txt`
- sonic：`licenses/sonic-Apache-2.0.txt`
- cffi：`licenses/cffi-MIT-0.txt`
- pycparser：`licenses/pycparser-BSD-3-Clause.txt`
- srt：`licenses/srt-MIT.txt`
- tqdm：`licenses/tqdm-MPL-2.0.txt`
- edge-tts 运行时：`licenses/edge-tts-edge_tts-LICENSE.txt`、`licenses/edge-tts-edge_tts-gpl-3.0.txt`、`licenses/edge-tts-aiohttp-LICENSE.txt`、`licenses/edge-tts-aiohappyeyeballs-LICENSE.txt`、`licenses/edge-tts-aiosignal-LICENSE.txt`、`licenses/edge-tts-attrs-LICENSE.txt`、`licenses/edge-tts-certifi-LICENSE.txt`、`licenses/edge-tts-frozenlist-LICENSE.txt`、`licenses/edge-tts-idna-LICENSE.md`、`licenses/edge-tts-multidict-LICENSE.txt`、`licenses/edge-tts-propcache-LICENSE.txt`、`licenses/edge-tts-propcache-NOTICE.txt`、`licenses/edge-tts-tabulate-LICENSE.txt`、`licenses/edge-tts-typing_extensions-LICENSE.txt`、`licenses/edge-tts-yarl-LICENSE.txt`、`licenses/edge-tts-yarl-NOTICE.txt`

## 说明

- **espeak-ng / pcaudiolib（GPL-3.0-or-later）**：随包的二进制与数据取自
  Debian 12 对应版本（`espeak-ng 1.51+dfsg-10+deb12u2`、`libpcaudio0 1.2-2`），
  未修改二进制。对应源码可从上述上游仓库或 Debian 源码包
  （`deb.debian.org` 的 `espeak-ng` / `pcaudiolib` 同版本源码）获取；本应用
  自身以 MIT 许可证发布（见仓库根 `LICENSE`），不改变这些组件各自的许可证。
- **cffi 的 `_cffi_backend` 扩展**绑定 CPython 3.11 + x86_64 ABI；升级 Python
  或换架构必须重新获取/编译。
- **edge-tts 播音腔运行时**：`edge-tts/` 随包携带 `edge-tts 7.4.2` 及运行依赖（aiohttp、certifi、tabulate、typing_extensions 等），使用系统 `/usr/bin/python3.11` + 包内 site-packages，CPython 3.11/x86_64 ABI；安装时铺到 `/usr/local/share/fnos-tv-voice/edge-tts`，无需联网下载运行时。合成本身需访问微软在线 TTS 服务，失败时仍退回 espeak-ng 离线机械音。
- **vosk**：`voice-py/vosk-0.3.45.dist-info/` 只是元数据残留，**vosk 包代码与模型
  不随包**；安装后由面板下载（带 sha256 校验），其许可证与源码见上游
  https://github.com/alphacep/vosk-api 。
- 桌面运行环境（Qt6 / QtWebEngine / PyQt6、mpv、FFmpeg、PulseAudio、cage、Xwayland、
  bubblewrap、X11 工具、ALSA 等）随 FPK 放在包内 `vendor/`，不是运行时安装的系统包；
  其组件清单、许可证与源码来源见包内根目录 `THIRD_PARTY_NOTICES.md`、
  `vendor/VENDOR_MANIFEST.json`、`vendor/SBOM.cdx.json`，许可原文在 `vendor-licenses/`。
  本目录只列语音资源自身的第三方组件，不重复分发 vendor 许可。
- 根 `LICENSE` 的 MIT 只覆盖本项目原创源码，不覆盖上述随包第三方组件。
