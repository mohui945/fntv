# -*- coding: utf-8 -*-
"""源码透传（IEC61937）判定：能不能直通由对端的 EDID 决定，不是看名字。

2.7.105 之前的判定是「sink 名里带 hdmi 就算支持」，于是 laomi + T270LG 这块
只声明 LPCM 2ch 的屏也会放行 —— 真开直通时 mpv 的 pulse AO 直接起不来
（`requested format ... spdif-eac3` → `Stream failed` → `Failed to initialize
audio driver 'pulse'`），整片静音。这里用真实输出样本钉住新判据。
"""
import ast
import io
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PLAYER = os.path.join(HERE, "..", "app", "native", "media-tv", "ui", "pages", "player.py")

HDMI = "alsa_output.pci-0000_04_00.1.hdmi-stereo"


def _load():
    """只把判定函数抠出来跑，不 import player.py（那边要拉起 PyQt）。"""
    src = io.open(PLAYER, encoding="utf-8").read()
    tree = ast.parse(src)
    picked = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "spdif_formats_in_sinks_text":
            picked.append(node)
    assert picked, "player.py 里找不到 spdif_formats_in_sinks_text"
    ns = {}
    mod = ast.Module(body=picked, type_ignores=[])
    exec(compile(mod, PLAYER, "exec"), ns)
    return ns["spdif_formats_in_sinks_text"]


spdif_ok = _load()

# laomi 真机 `pactl list sinks` 的裁剪版：T270LG 屏只声明 LPCM 2ch，
# 所以 Formats 段只有 pcm —— 名字里明明带 hdmi，但不能直通。
REAL_LAOMI = """
Sink #0
\tState: SUSPENDED
\tName: %s
\tDescription: Raven/Raven2 HDMI/DP Audio Controller Digital Stereo (HDMI)
\tFlags: HARDWARE DECIBEL_VOLUME LATENCY SET_FORMATS
\tProperties:
\t\talsa.name = "T270LG"
\tActive Port: hdmi-output-0
\tFormats:
\t\tpcm
\tPorts:
\t\thdmi-output-0: HDMI / DisplayPort (type: HDMI, priority: 5900, available)

Sink #1
\tState: SUSPENDED
\tName: alsa_output.pci-0000_04_00.6.analog-stereo
\tDescription: 模拟立体声
\tFormats:
\t\tpcm
""" % HDMI

# 接了功放/回音壁的机器：PA 会把 IEC61937 编码列出来
WITH_AMP = """
Sink #0
\tState: SUSPENDED
\tName: %s
\tFormats:
\t\tpcm
\t\tac3-iec61937
\t\teac3-iec61937
\t\tdts-iec61937
\tActive Port: hdmi-output-0
""" % HDMI

# 老 PulseAudio 没有 Formats 段
OLD_PA = """
Sink #0
\tName: %s
\tFlags: HARDWARE LATENCY
\tActive Port: hdmi-output-0
""" % HDMI


def test_hdmi_name_alone_is_not_enough():
    # 这条就是 2.7.105 修的那个洞：名字带 hdmi、Formats 只有 pcm → 不能直通
    assert spdif_ok(HDMI, REAL_LAOMI) is False


def test_amp_with_iec61937_formats_is_supported():
    assert spdif_ok(HDMI, WITH_AMP) is True


def test_legacy_pulseaudio_without_formats_falls_back_to_name():
    assert spdif_ok(HDMI, OLD_PA) is True
    assert spdif_ok("alsa_output.pci-0000_04_00.6.analog-stereo", OLD_PA) is False


def test_formats_of_other_sinks_do_not_leak():
    # 只有 analog（不支持）那条，但整份输出里另一条带了 iec61937：不能串味
    text = WITH_AMP.replace("Name: " + HDMI, "Name: alsa_output.other")
    assert spdif_ok(HDMI, text) is False


def test_unknown_or_empty_sink():
    assert spdif_ok("", REAL_LAOMI) is False
    assert spdif_ok("alsa_output.not-there", REAL_LAOMI) is False
    assert spdif_ok(HDMI, "") is False


def test_analog_with_iec958_is_supported():
    # 走 S/PDIF 同轴/光纤的机器，编码名是 iec958，不是 iec61937
    text = """
Sink #0
\tName: alsa_output.pci-0000_04_00.6.iec958-stereo
\tFormats:
\t\tpcm
\t\tac3-iec958
"""
    assert spdif_ok("alsa_output.pci-0000_04_00.6.iec958-stereo", text) is True