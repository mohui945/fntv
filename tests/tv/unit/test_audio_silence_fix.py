"""「整台电视突然没声音」的三个成因，各有一条回归。

真机（2026-12-10，laomi）现场：
  * 用 root 起过一次启动器，`restart_audio_server()` 里的
    `pkill -9 -x pulseaudio` 把普通用户那条声音服务器一起打死了，
    又在 root 名下起了一条，两条抢声卡；
  * 用户那条 daemon 把声卡挂成 output:hdmi-stereo，但 HDMI sink **没建出来**；
  * 于是只剩平台蜂鸣器，默认输出被设成 pcspkr → 屏幕上一切正常、就是没声音；
  * 另外默认输出一度是「回声消除自己造的那条 sink」，AEC 拿它当 master
    每次加载都失败，日志每 15 秒刷一行。
"""
import os

import pytest

import tv_audio_sources as tas
import fnos_tv_launcher_audio as _audio


@pytest.fixture()
def tvmod():
    """音频实现已拆到显式模块；本文件直接验证模块边界。"""
    return _audio


CARD_HDMI_ONLY = """Card #0
\tName: alsa_card.pci-0000_04_00.1
\tDriver: module-alsa-card.c
\tProperties:
\t\talsa.card = "0"
\tProfiles:
\t\toutput:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, sources: 0, priority: 38668, available: yes)
\t\toutput:analog-stereo: Analog Stereo Output (sinks: 1, sources: 0, priority: 39268, available: yes)
\tActive Profile: output:hdmi-stereo
\tPorts:
\t\thdmi-output-0: HDMI / DisplayPort (type: HDMI, priority: 5900, latency offset: 0 usec, available)
"""


HDMI_SINK_LINE = ("80\talsa_output.pci-0000_04_00.1.hdmi-stereo\t"
                  "module-alsa-card.c\ts16le 2ch 48000Hz\tIDLE\n")


def _mk_run(calls, cards_text=CARD_HDMI_ONLY, sinks="", fade_in=None):
    """假 subprocess.run：按命令行回不同的 stdout。

    fade_in=True 时模拟「重建之后 sink 真的建出来了」：一开始 list short sinks
    是空的，等 set-card-profile 被调过第二次之后才有那条 sink。
    """
    state = {"built": False}

    class _R:
        def __init__(self, out="", rc=0, err=""):
            self.stdout = out
            self.stderr = err
            self.returncode = rc

    def _run(cmd, *a, **k):
        calls.append(tuple(cmd))
        if cmd[:3] == ["pactl", "list", "cards"]:
            return _R(cards_text)
        if cmd[:4] == ["pactl", "list", "short", "sinks"]:
            if fade_in and state["built"]:
                return _R(HDMI_SINK_LINE)
            return _R(sinks)
        if cmd[:2] == ["pactl", "set-card-profile"] and cmd[-1] == "output:hdmi-stereo":
            state["built"] = True
            return _R("0")
        return _R("0")

    return _run


def test_expected_sink_follows_pulse_naming(tvmod):
    """alsa_card.X + output:hdmi-stereo → alsa_output.X.hdmi-stereo。"""
    assert (tvmod._expected_sink("alsa_card.pci-0000_04_00.1",
                                 "output:hdmi-stereo")
            == "alsa_output.pci-0000_04_00.1.hdmi-stereo")
    assert tvmod._expected_sink("alsa_card.x", "off") == ""


def test_profile_ok_but_sink_missing_gets_rebuilt(tvmod, monkeypatch):
    """profile 已经是 HDMI、但 sink 不在 → 拆装一次逼它重建。

    这正是真机哑掉的状态：只看 profile 会以为「什么都不用做」。
    """
    calls = []
    monkeypatch.setattr(tvmod.subprocess, "run", _mk_run(calls, fade_in=True))
    monkeypatch.setattr(tvmod, "_eld_connected_cards", lambda: {"0"})
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_plugged", lambda idx, settle=True: False)
    monkeypatch.setattr(tvmod.time, "time", lambda: 5000.0)
    monkeypatch.setattr(tvmod.time, "sleep", lambda s: None)
    tvmod._SINK_REBUILD.clear()
    tvmod._PROFILE_LOCK_UNTIL = 0.0

    assert tvmod.ensure_audio_profiles() == 1
    profiles = [c for c in calls if c[:2] == ("pactl", "set-card-profile")]
    assert profiles == [
        ("pactl", "set-card-profile", "alsa_card.pci-0000_04_00.1", "off"),
        ("pactl", "set-card-profile", "alsa_card.pci-0000_04_00.1",
         "output:hdmi-stereo"),
    ]


def test_sink_present_is_left_alone(tvmod, monkeypatch):
    """sink 好好在那儿 → 一个 set-card-profile 都不许调。"""
    calls = []
    monkeypatch.setattr(tvmod.subprocess, "run", _mk_run(calls, sinks=HDMI_SINK_LINE))
    monkeypatch.setattr(tvmod, "_eld_connected_cards", lambda: {"0"})
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_plugged", lambda idx, settle=True: False)
    monkeypatch.setattr(tvmod.time, "time", lambda: 5000.0)
    tvmod._SINK_REBUILD.clear()
    tvmod._PROFILE_LOCK_UNTIL = 0.0

    assert tvmod.ensure_audio_profiles() == 0
    assert not [c for c in calls if c[:2] == ("pactl", "set-card-profile")]


def test_rebuild_gives_up_after_three_tries(tvmod, monkeypatch):
    """重建三次仍不成 → 不再拆装（拔线时不许每 30 秒折腾一次声卡）。"""
    calls = []
    monkeypatch.setattr(tvmod.subprocess, "run", _mk_run(calls))
    monkeypatch.setattr(tvmod, "_eld_connected_cards", lambda: {"0"})
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_plugged", lambda idx, settle=True: False)
    monkeypatch.setattr(tvmod.time, "sleep", lambda s: None)
    now = {"t": 5000.0}
    monkeypatch.setattr(tvmod.time, "time", lambda: now["t"])
    tvmod._SINK_REBUILD.clear()
    tvmod._PROFILE_LOCK_UNTIL = 0.0

    for _ in range(5):
        now["t"] += tvmod.SINK_REBUILD_MIN_SEC + 1
        tvmod._PROFILE_LOCK_UNTIL = 0.0
        tvmod.ensure_audio_profiles()
    offs = [c for c in calls
            if c[:4] == ("pactl", "set-card-profile",
                         "alsa_card.pci-0000_04_00.1", "off")]
    assert len(offs) == tvmod.SINK_REBUILD_MAX


def test_restart_audio_server_refuses_as_root(tvmod, monkeypatch):
    """以 root 跑：不许 pkill 用户的声音服务器，也不许再起一条。"""
    calls = []
    monkeypatch.setattr(tvmod.os, "getuid", lambda: 0)
    monkeypatch.setattr(tvmod.subprocess, "run",
                        lambda *a, **k: calls.append(a))
    assert tvmod.restart_audio_server() is False
    assert not [c for c in calls if c and c[0][:4] == ["pkill", "-9", "-x", "pu"]]


def test_restart_audio_server_only_kills_own_user(tvmod, monkeypatch):
    """普通用户自查：pkill 必须带 -u <uid>。"""
    calls = []

    class _R:
        returncode = 0
        stdout = ""

    monkeypatch.setattr(tvmod.os, "getuid", lambda: 1000)
    monkeypatch.setattr(tvmod.subprocess, "run",
                        lambda *a, **k: calls.append(a) or _R())
    monkeypatch.setattr(tvmod, "_pactl_ok", lambda: True)
    monkeypatch.setattr(tvmod.time, "sleep", lambda s: None)
    tvmod.restart_audio_server()
    pk = [c[0] for c in calls if c and c[0] and c[0][0] == "pkill"]
    assert pk and pk[0][:3] == ["pkill", "-9", "-u"] and pk[0][3] == "1000"


def test_echo_cancel_strips_its_own_sink_from_master(monkeypatch):
    """默认输出是 …echo-cancel 时，master 要还原成真实设备。"""
    loaded = []

    class _R:
        returncode = 0
        stdout = ""

    def _pactl(*args, **k):
        loaded.append(args)
        if args[:2] == ("list", "short"):
            return type("R", (), {"stdout": "", "returncode": 0})()
        return _R()

    monkeypatch.setattr(tas, "_pactl", _pactl)
    monkeypatch.setattr(tas, "pick_mic", lambda: "alsa_input.usb.mic")
    monkeypatch.setattr(tas, "list_sources", lambda: ["fnos_tv_ec"])
    monkeypatch.setattr(tas, "default_sink",
                        lambda: "alsa_output.pci-0000_04_00.1.hdmi-stereo.echo-cancel")
    monkeypatch.setattr(tas, "unload_echo_cancel", lambda: [])
    monkeypatch.setattr(tas.time, "monotonic", lambda: 0.0)

    tas.echo_cancel_source(None, force=True)
    load = [a for a in loaded if a[0] == "load-module"][0]
    assert ("sink_master=alsa_output.pci-0000_04_00.1.hdmi-stereo" in load), load
    assert not [a for a in load if a.endswith(".echo-cancel")]


def test_ensure_audio_will_not_park_on_the_buzzer(tvmod, monkeypatch):
    """只剩蜂鸣器时不许把它设成默认输出（否则「没声音」会被写死）。"""
    sinks = (
        "Sink #1\n\tName: alsa_output.platform-pcspkr.mono-fallback\n"
        "\tMute: no\n\tVolume: mono: 32768 / 50%\n"
        "\tActive Port: analog-output\n"
    )
    calls = []

    class _R:
        returncode = 0

        def __init__(self, out=""):
            self.stdout = out

    def _run(cmd, *a, **k):
        calls.append(tuple(cmd))
        if cmd[:2] == ["pactl", "list"] and cmd[-1] == "sinks":
            return _R(sinks)
        if cmd[:3] == ["pactl", "list", "short"]:
            return _R("")
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return _R("")
        return _R("")

    monkeypatch.setattr(tvmod.subprocess, "run", _run)
    monkeypatch.setattr(tvmod, "_pactl_ok", lambda: True)
    monkeypatch.setattr(tvmod, "ensure_audio_profiles", lambda verbose=False: 0)
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")

    tvmod.ensure_audio()
    assert not [c for c in calls if c[:2] == ("pactl", "set-default-sink")]


SINKS_TWO = """Sink #0
\tName: alsa_output.pci-0000_04_00.1.hdmi-stereo
\tMute: no
\tVolume: front-left: 32768 / 50%
\tActive Port: hdmi-output-0
\tPorts:
\t\thdmi-output-0: HDMI / DisplayPort (type: HDMI, priority: 5900, available)
Sink #1
\tName: alsa_output.pci-0000_04_00.6.analog-stereo
\tMute: no
\tVolume: front-left: 32768 / 50%
\tActive Port: analog-output-headphones
\tPorts:
\t\tanalog-output-headphones: Headphones (type: Headphones, priority: 9900, available)
"""


def test_plugged_jack_takes_over_from_hdmi(tvmod, monkeypatch):
    """3.5mm 上插着音响 → 立刻把默认输出从 HDMI 挪回模拟口。

    2026-12-10 laomi 真机（迷你主机，只有一路耳机孔、音响常年插着）：以前要求
    「本会话里先见过没插、之后才插上」才算人插的，开机就插着永远凑不出这个
    动作，规则一次也不触发 —— 息屏时 HDMI sink 消失才落到 3.5（有声），一亮屏
    就被 HDMI 抢走（没声），回声消除的参考信号跟着来回重建，语音唤醒一起失灵。
    """
    calls = []

    class _R:
        returncode = 0

        def __init__(self, out=""):
            self.stdout = out

    def _run(cmd, *a, **k):
        calls.append(tuple(cmd))
        if cmd[:2] == ["pactl", "list"] and cmd[-1] == "sinks":
            return _R(SINKS_TWO)
        if cmd[:3] == ["pactl", "list", "short"]:
            return _R("")
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return _R("alsa_output.pci-0000_04_00.1.hdmi-stereo")
        return _R("")

    monkeypatch.setattr(tvmod.subprocess, "run", _run)
    monkeypatch.setattr(tvmod, "_pactl_ok", lambda: True)
    monkeypatch.setattr(tvmod, "ensure_audio_profiles", lambda verbose=False: 0)
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_state", lambda: True)   # 音响插着

    tvmod.ensure_audio()
    sets = [c for c in calls if c[:2] == ("pactl", "set-default-sink")]
    assert sets and sets[0][2].endswith("analog-stereo"), sets


def test_unplugged_jack_lets_hdmi_back(tvmod, monkeypatch):
    """3.5mm 空着时不占着默认输出：HDMI 有 sink 就让回去，别把电视弄哑。"""
    calls = []

    class _R:
        returncode = 0

        def __init__(self, out=""):
            self.stdout = out

    def _run(cmd, *a, **k):
        calls.append(tuple(cmd))
        if cmd[:2] == ["pactl", "list"] and cmd[-1] == "sinks":
            return _R(SINKS_TWO)
        if cmd[:3] == ["pactl", "list", "short"]:
            return _R("")
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return _R("alsa_output.pci-0000_04_00.6.analog-stereo")
        return _R("")

    monkeypatch.setattr(tvmod.subprocess, "run", _run)
    monkeypatch.setattr(tvmod, "_pactl_ok", lambda: True)
    monkeypatch.setattr(tvmod, "ensure_audio_profiles", lambda verbose=False: 0)
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_state", lambda: False)  # 没插

    tvmod.ensure_audio()
    sets = [c for c in calls if c[:2] == ("pactl", "set-default-sink")]
    assert sets and sets[0][2].endswith("hdmi-stereo"), sets


def test_real_plug_still_wins(tvmod, monkeypatch):
    """本会话里真插过 → 模拟口仍然赢（别把用户的选择抢回去）。"""
    calls = []

    class _R:
        returncode = 0

        def __init__(self, out=""):
            self.stdout = out

    def _run(cmd, *a, **k):
        calls.append(tuple(cmd))
        if cmd[:2] == ["pactl", "list"] and cmd[-1] == "sinks":
            return _R(SINKS_TWO)
        if cmd[:3] == ["pactl", "list", "short"]:
            return _R("")
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return _R("alsa_output.pci-0000_04_00.1.hdmi-stereo")
        return _R("")

    monkeypatch.setattr(tvmod.subprocess, "run", _run)
    monkeypatch.setattr(tvmod, "_pactl_ok", lambda: True)
    monkeypatch.setattr(tvmod, "ensure_audio_profiles", lambda verbose=False: 0)
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_state", lambda: True)

    tvmod.ensure_audio()
    sets = [c for c in calls if c[:2] == ("pactl", "set-default-sink")]
    assert sets and sets[0][2].endswith("analog-stereo"), sets


def test_echo_cancel_sink_is_never_a_candidate(tvmod):
    """…echo-cancel 是录音参考用的假输出，不许当成喇叭。"""
    assert tvmod._is_junk_sink("alsa_output.pci-0000_04_00.6.analog-stereo.echo-cancel")
    assert not tvmod._is_junk_sink("alsa_output.pci-0000_04_00.1.hdmi-stereo")
