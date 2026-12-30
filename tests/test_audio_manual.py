"""面板「音频输出」手动切换：解析、持久化、与启动器的优先级约定。

这块的用户可见事故是「点了保存，之后一直没声音」和「手动选完，一插 HDMI
又被抢回显示器」。所以锁三件事：

1. `pactl list sinks` 的解析必须认得出描述、端口可用性和本地化字段；
2. 手动值只存一处（/usr/local/share/fnos-tv/audio.json，0644 供桌面用户读），
   且「恢复自动」要把刚清掉的设备记进 last_manual，否则启动器的
   「保持上次默认输出」会把它黏住，永远回不到 HDMI；
3. 启动器里手动判断必须排在 3.5mm/HDMI 自动规则之前。

这里直接加载 panel_audio.py 并注入假 _P，而不是导入 panel.py：真机上
panel.py 会把 /usr/local/bin 的装机版 fntv_contracts 插到 sys.path 最前，
那样测到的是旧库，AUDIO 配置根本不存在。
"""
from __future__ import annotations

import importlib.util
import json
import os
import pwd
import re
import sys
import time
import types

import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "app", "lib")
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")

# conftest 已经清过一次；panel.py 之类的导入可能又把装机版拉回来，这里再钉一次
for _n in [n for n in list(sys.modules)
           if n == "fntv_contracts" or n.startswith("fntv_contracts.")]:
    del sys.modules[_n]
sys.path.insert(0, LIB)
from fntv_contracts import state as C_STATE  # noqa: E402

AUDIO_SRC = os.path.join(ROOT, "app", "server", "panel_audio.py")


def _load_audio_part():
    spec = importlib.util.spec_from_file_location("panel_audio_under_test", AUDIO_SRC)
    mod = importlib.util.module_from_spec(spec)
    fake = types.SimpleNamespace(
        json=json, os=os, re=re, time=time, pwd=pwd,
        C_STATE=C_STATE,
        run=lambda cmd, timeout=5, **kw: (0, ""),
        log=lambda _m: None,
        read_conf=lambda: {"user": "testuser"},
        detect_user=lambda: "testuser",
        user_home=lambda u: "/home/" + u,
        ctl_cmd=lambda _p, timeout=3: ({"ok": True}, ""),
        _group_members_cached=lambda: {},
    )
    mod._P = fake
    spec.loader.exec_module(mod)
    return mod, fake


panel_audio, _FAKE = _load_audio_part()

HDMI = "alsa_output.pci-0000_04_00.1.hdmi-stereo"
ANALOG = "alsa_output.pci-0000_04_00.6.analog-stereo"
SPKR = "alsa_output.platform-pcspkr.mono-fallback"

# 真机上 `pactl list sinks` 的裁剪版：HDMI 可用、3.5mm 两个端口都空着、
# 外加一条蜂鸣器。字段值故意用中文（本地化），这正是当初解析踩过的坑。
PACTL_SINKS = """
Sink #1
\tState: SUSPENDED
\tName: %s
\tDescription: Raven/Raven2 HDMI/DP Audio Controller Digital Stereo (HDMI)
\tMute: 否
\tVolume: front-left: 26214 /  40%% / -23.88 dB,   front-right: 26214 /  40%% / -23.88 dB
\t        balance 0.00
\tActive Port: hdmi-output-0
\tPorts:
\t\thdmi-output-0: HDMI / DisplayPort (type: HDMI, priority: 5900, available)
Sink #2
\tState: SUSPENDED
\tName: %s
\tDescription: 内置音频 模拟立体声
\tMute: 是
\tVolume: front-left: 26090 /  40%% / -24.00 dB,   front-right: 26090 /  40%% / -24.00 dB
\tActive Port: analog-output-lineout
\tPorts:
\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, not available)
\t\tanalog-output-headphones: Headphones (type: Headphones, priority: 9900, not available)
Sink #3
\tState: SUSPENDED
\tName: %s
\tDescription: 蜂鸣器
\tActive Port:
\tPorts:
""" % (HDMI, ANALOG, SPKR)


def _use_tmp_conf(tmp_path, monkeypatch):
    conf = C_STATE.ConfigFile("audio", str(tmp_path / "audio.json"),
                              writer="panel", mode=0o644)
    monkeypatch.setattr(C_STATE, "AUDIO", conf, raising=False)
    monkeypatch.setitem(C_STATE.CONFIGS, "audio", conf)
    monkeypatch.setattr(_FAKE, "C_STATE", C_STATE)
    return conf


def _mock_panel(monkeypatch, sinks_text=PACTL_SINKS):
    calls = []

    def fake_panel_run(cmd, timeout=5, **kw):
        calls.append(list(cmd))
        if "list" in cmd and "sinks" in cmd:
            return 0, sinks_text
        return 0, ""

    monkeypatch.setattr(_FAKE, "run", fake_panel_run)
    monkeypatch.setattr(_FAKE, "log", lambda _m: None)
    monkeypatch.setattr(_FAKE, "ctl_cmd", lambda _p, timeout=3: ({"ok": True}, ""))
    return calls


def test_parse_sinks_reads_desc_port_and_localized_mute():
    rows = panel_audio.parse_sinks_text(PACTL_SINKS)
    assert [r["name"] for r in rows] == [HDMI, ANALOG, SPKR]
    hdmi, analog, spkr = rows
    assert hdmi["desc"].startswith("Raven/Raven2")
    assert hdmi["port"] == "hdmi-output-0"
    assert hdmi["available"] is True
    assert hdmi["mute"] is False            # “Mute: 否”不能当成静音
    assert hdmi["volume"] == 40
    assert analog["mute"] is True           # “Mute: 是”要认
    assert analog["available"] is False     # 3.5mm 没插设备
    assert analog["desc"] == "内置音频 模拟立体声"
    assert spkr["junk"] is True             # 蜂鸣器不该当喇叭
    # 回声消除自己造的那条也不是给人听的：选它等于声音绕一圈 AEC 再出来
    ec = panel_audio.parse_sinks_text(
        "Sink #9\n\tName: alsa_output.pci-0000_04_00.1.hdmi-stereo.echo-cancel\n"
        "\tDescription: Echo\n\tPorts:\n")
    assert ec and ec[0]["junk"] is True


def test_parse_sinks_ignores_error_text():
    # pactl 连不上时输出的是报错文本，不能被当成「两个输出设备」
    assert panel_audio.parse_sinks_text(
        "Connection failure: Connection refused\n"
        "pa_context_connect() failed: Connection refused") == []
    assert panel_audio.parse_sinks_text("") == []


def test_manual_sink_defaults_to_auto_when_conf_missing(tmp_path, monkeypatch):
    _use_tmp_conf(tmp_path, monkeypatch)
    assert panel_audio.audio_manual_sink() == ""


def test_set_audio_sink_rejects_unknown_device(tmp_path, monkeypatch):
    _use_tmp_conf(tmp_path, monkeypatch)
    _mock_panel(monkeypatch)
    ok, err = panel_audio.set_audio_sink("alsa_output.not-there")
    assert ok is False
    assert "没有这个输出设备" in err
    # 失败不能落盘：配置一旦写进不存在的设备，桌面会永久没声音
    assert panel_audio.audio_manual_sink() == ""


def test_set_audio_sink_rejects_junk_sink(tmp_path, monkeypatch):
    # 蜂鸣器能在设备列表里看到，但选它等于「保存成功、从此没声音」
    _use_tmp_conf(tmp_path, monkeypatch)
    _mock_panel(monkeypatch)
    ok, err = panel_audio.set_audio_sink(SPKR)
    assert ok is False
    assert "虚拟输出" in err
    assert panel_audio.audio_manual_sink() == ""


def test_set_audio_sink_persists_and_applies(tmp_path, monkeypatch):
    conf = _use_tmp_conf(tmp_path, monkeypatch)
    calls = _mock_panel(monkeypatch)
    ok, err = panel_audio.set_audio_sink(ANALOG)
    assert ok is True and err == ""
    assert panel_audio.audio_manual_sink() == ANALOG
    # 必须当场把默认输出也设过去，用户点了按钮就要立刻听到声音换地方
    assert any("set-default-sink" in " ".join(c) for c in calls)
    assert os.path.exists(conf.canonical)


def test_back_to_auto_remembers_last_manual(tmp_path, monkeypatch):
    _use_tmp_conf(tmp_path, monkeypatch)
    _mock_panel(monkeypatch)
    assert panel_audio.set_audio_sink(ANALOG)[0] is True
    assert panel_audio.set_audio_sink("")[0] is True
    assert panel_audio.audio_manual_sink() == ""
    # 启动器读这两项：sink 空 = 自动，last_manual 用来排除「保持上次默认」
    data = C_STATE.AUDIO.read() or {}
    assert data.get("sink") == ""
    assert data.get("last_manual") == ANALOG


def test_audio_conf_is_shared_readable():
    # 桌面用户（非 root）要能读，所以必须落在 0644 的共享目录，不能进 @appconf
    assert C_STATE.AUDIO.canonical == C_STATE.SHARED_DIR + "/audio.json"
    assert C_STATE.AUDIO.mode == 0o644
    assert "audio" in C_STATE.CONFIGS


def test_launcher_manual_wins_over_auto_rules():
    audio_path = os.path.join(ROOT, "app", "server", "fnos_tv_launcher_audio.py")
    with open(LAUNCHER, encoding="utf-8") as fh:
        launcher_src = fh.read()
    with open(audio_path, encoding="utf-8") as fh:
        audio_src = fh.read()
    assert "from fnos_tv_launcher_audio import" in launcher_src
    assert "def _manual_sink_conf()" in audio_src
    assert "manual_ok = bool(manual) and manual in sinks" in audio_src
    # 手动必须在 3.5mm(jack_wins) 和「保持上次默认」之前生效，否则点了按钮
    # 插上 HDMI 还是会被抢走
    i_manual = audio_src.index("if manual_ok:")
    i_jack = audio_src.index("elif jack_wins:")
    i_keep = audio_src.index("and cur != last_manual")
    assert i_manual < i_jack < i_keep


def test_launcher_has_audio_apply_ctl_command():
    with open(LAUNCHER, encoding="utf-8") as fh:
        src = fh.read()
    assert 't == "audio_apply"' in src
    assert "win._audio_apply_hook = _audio_apply" in src


def test_panel_page_has_audio_output_card():
    src = panel_source.read_all()
    assert "<h2>音频输出</h2>" in src
    assert "/api/audio/sink" in src
    assert "function renderAudio(" in src
    assert "function auSet(" in src

def test_audio_env_package_user_skips_runuser(monkeypatch):
    # 2.7.245 真机：包用户模式下面板 euid=fnos-desktop，再 runuser 会失败，
    # 导致 pactl 读不到两个真实输出，面板误报「声音未就绪」。
    monkeypatch.setattr(_FAKE, "pwd", types.SimpleNamespace(
        getpwnam=lambda _u: types.SimpleNamespace(pw_uid=947)))
    monkeypatch.setattr(_FAKE.os, "geteuid", lambda: 947)
    monkeypatch.setattr(_FAKE, "user_home", lambda _u: "/vol1/@apphome/fnos-desktop")
    cmd = panel_audio._audio_env("fnos-desktop")
    assert cmd == ["env", "LANG=C", "LC_ALL=C",
                   "XDG_RUNTIME_DIR=/run/user/947",
                   "HOME=/vol1/@apphome/fnos-desktop"]


def test_audio_env_root_still_uses_runuser(monkeypatch):
    monkeypatch.setattr(_FAKE, "pwd", types.SimpleNamespace(
        getpwnam=lambda _u: types.SimpleNamespace(pw_uid=947)))
    monkeypatch.setattr(_FAKE.os, "geteuid", lambda: 0)
    monkeypatch.setattr(_FAKE, "user_home", lambda _u: "/home/fnos-desktop")
    cmd = panel_audio._audio_env("fnos-desktop")
    assert cmd[:4] == ["runuser", "-u", "fnos-desktop", "--"]
    assert cmd[4:] == ["env", "LANG=C", "LC_ALL=C",
                       "XDG_RUNTIME_DIR=/run/user/947",
                       "HOME=/home/fnos-desktop"]


def test_audio_state_counts_only_real_sinks(tmp_path, monkeypatch):
    _use_tmp_conf(tmp_path, monkeypatch)
    monkeypatch.setattr(_FAKE, "pwd", types.SimpleNamespace(
        getpwnam=lambda _u: types.SimpleNamespace(pw_uid=947)))
    monkeypatch.setattr(_FAKE.os, "geteuid", lambda: 947)
    monkeypatch.setattr(_FAKE, "user_home", lambda _u: "/home/fnos-desktop")
    monkeypatch.setattr(_FAKE, "_group_members_cached", lambda: {})
    monkeypatch.setattr(panel_audio, "_AUDIO_STATE_CACHE",
                        {"at": 0.0, "key": "", "data": None})

    def fake_run(cmd, timeout=5, **kw):
        assert "runuser" not in cmd
        if "pactl" in cmd:
            if "sinks" in cmd:
                return 0, PACTL_SINKS
            if "sources" in cmd:
                return 0, ""
            if "get-default-sink" in cmd:
                return 0, ANALOG + "\n"
            if "get-default-source" in cmd:
                return 0, "\n"
            if "cards" in cmd:
                return 0, ""
        if "pgrep" in cmd:
            return 0, "123\n"
        return 0, ""

    monkeypatch.setattr(_FAKE, "run", fake_run)
    st = panel_audio.audio_state("fnos-desktop")
    assert st["sinks"] == [HDMI, ANALOG]
    assert [d["name"] for d in st["sink_detail"]] == [HDMI, ANALOG]
    assert "共 2 个输出设备" in st["note"]


def test_virtual_sink_detection_uses_generic_properties():
    # 不靠本机设备名：任意名字只要带虚拟模块/属性就过滤
    text = """Sink #10
\tName: alsa_output.vendor_card.analog-stereo
\tDescription: Generic USB Audio
\tDriver: module-alsa-card.c
\tProperties:
\t\tdevice.class = "sound"
\t\tdevice.bus = "usb"
\t\talsa.driver_name = "snd_usb_audio"
Sink #11
\tName: alsa_output.arbitrary.null.stereo
\tDescription: Null
\tDriver: module-null-sink.c
\tProperties:
\t\tdevice.class = "abstract"
Sink #12
\tName: alsa_output.arbitrary.filter.stereo
\tDescription: Filter
\tDriver: module-echo-cancel.c
\tProperties:
\t\tdevice.class = "filter"
\t\tdevice.master_device = "alsa_output.vendor_card.analog-stereo"
Sink #13
\tName: bluez_output.AA_BB_CC.a2dp-sink
\tDescription: Bluetooth Speaker
\tDriver: module-bluez5-device.c
\tProperties:
\t\tdevice.class = "sound"
\t\tdevice.bus = "bluetooth"
"""
    rows = panel_audio.parse_sinks_text(text)
    assert [r["junk"] for r in rows] == [False, True, True, False]


def test_pulse_runtime_alive_requires_live_pid_and_native_socket(tmp_path, monkeypatch):
    pulse_dir = tmp_path / "pulse"
    pulse_dir.mkdir()
    monkeypatch.setattr(panel_audio, "_pulse_dir", lambda _u: str(pulse_dir))
    assert panel_audio._pulse_runtime_alive("fnos-desktop") is False
    (pulse_dir / "native").write_text("", encoding="utf-8")
    (pulse_dir / "pid").write_text(str(os.getpid()), encoding="utf-8")
    assert panel_audio._pulse_runtime_alive("fnos-desktop") is True
    (pulse_dir / "pid").write_text("99999999", encoding="utf-8")
    assert panel_audio._pulse_runtime_alive("fnos-desktop") is False
    (pulse_dir / "pid").write_text(str(os.getpid()), encoding="utf-8")
    (pulse_dir / "native").unlink()
    assert panel_audio._pulse_runtime_alive("fnos-desktop") is False
    # 子进程退出/被杀后必须 wait 回收，不能在面板下留 [pactl] <defunct>
    src = open(AUDIO_SRC, encoding="utf-8").read()
    assert "proc.wait(timeout=2)" in src


def test_parse_sources_text_returns_mic_names_and_descriptions():
    text = """Source #0
\tName: alsa_input.usb-Vendor_Mic-00.mono-fallback
\tDescription: USB Mic Mono
Source #1
\tName: alsa_output.x.monitor
\tDescription: Monitor of Speaker
"""
    rows = panel_audio.parse_sources_text(text)
    assert [r["name"] for r in rows] == [
        "alsa_input.usb-Vendor_Mic-00.mono-fallback", "alsa_output.x.monitor"]
    assert rows[0]["desc"] == "USB Mic Mono"
