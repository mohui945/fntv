"""HDMI 出声：profile 必须先对，才谈得上挑 sink。

真机（2026-12-03，kankan）现场：
  * 显示器接在 Intel 核显 HDMI 口（/sys/class/drm/card1-HDMI-A-1 connected）；
  * 声卡是 ALC662 + Intel HDMI，PulseAudio 给 output:analog-stereo 的优先级
    39268，高于 output:hdmi-stereo 的 38668 → 声卡加载成模拟输出；
  * 于是 `pactl list sinks` 里**没有 HDMI sink**，只有
    alsa_output.pci-0000_00_0e.0.analog-stereo；
  * 电视桌面把这个「默认」当用户选择一直保留，声音全进了没插音箱的后置孔。
结果就是「放测试音 sink 是 RUNNING，可电视一点声都没有」。
"""
import os

import pytest

import fnos_tv_launcher_audio as _audio


@pytest.fixture()
def tvmod():
    """音频实现已拆到显式模块；本文件直接验证模块边界。"""
    return _audio


CARDS_C_TEXT = """Card #0
\tName: alsa_card.pci-0000_00_0e.0
\tDriver: module-alsa-card.c
\tProperties:
\t\talsa.card = "2"
\t\talsa.card_name = "HDA Intel PCH"
\tProfiles:
\t\tinput:analog-stereo: Analog Stereo Input (sinks: 0, sources: 1, priority: 65, available: no)
\t\toutput:analog-stereo: Analog Stereo Output (sinks: 1, sources: 0, priority: 39268, available: yes)
\t\toutput:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, sources: 0, priority: 38668, available: yes)
\t\toutput:hdmi-stereo-extra1: Digital Stereo (HDMI 2) Output (sinks: 1, sources: 0, priority: 5700, available: no)
\t\t\tpart of profile: output:analog-stereo
\tActive Profile: output:analog-stereo
\tPorts:
\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, latency offset: 0 usec, not available)
Card #1
\tName: alsa_card.pci-0000_02_00.1
\tDriver: module-alsa-card.c
\tProperties:
\t\talsa.card = "3"
\tProfiles:
\t\toutput:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, sources: 0, priority: 5900, available: no)
\tActive Profile: off
"""


def _mk_eld(root, card, dev, pin, present=1, valid=1):
    d = os.path.join(str(root), card)
    os.makedirs(d, exist_ok=True)
    body = ("monitor_present\t\t%d\neld_valid\t\t%d\n"
            "codec_pin_nid\t\t0x%x\nconnection_type\t\tHDMI\n"
            "monitor_name\t\tT270LG\n" % (present, valid, pin))
    with open(os.path.join(d, "eld#%s" % dev), "w", encoding="utf-8") as fh:
        fh.write(body)


def test_eld_connected_cards_only_counts_valid_monitor(tmp_path, tvmod):
    _mk_eld(tmp_path, "card2", "2.0", 0x5)
    _mk_eld(tmp_path, "card2", "2.1", 0x5, present=0, valid=0)
    _mk_eld(tmp_path, "card3", "0.0", 0x3, present=0, valid=0)
    assert tvmod._eld_connected_cards(str(tmp_path)) == {"2"}


def test_parse_cards_reads_backend_index_and_profiles(tvmod):
    cards = tvmod._parse_cards(CARDS_C_TEXT)
    assert set(cards) == {"alsa_card.pci-0000_00_0e.0", "alsa_card.pci-0000_02_00.1"}
    pch = cards["alsa_card.pci-0000_00_0e.0"]
    assert pch["alsa_card"] == "2"
    assert pch["active"] == "output:analog-stereo"
    assert pch["profiles"]["output:hdmi-stereo"] == (True, 38668)
    assert pch["profiles"]["output:hdmi-stereo-extra1"] == (False, 5700)
    # 「part of profile」这种次级行不能被当成 profile
    assert "part of profile" not in pch["profiles"]


def test_profile_target_switches_to_hdmi_when_display_connected(tvmod):
    card = tvmod._parse_cards(CARDS_C_TEXT)["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(card, {"2"}, jack=False) == tvmod.HDMI_PROFILE


def test_profile_target_already_hdmi_is_noop(tvmod):
    card = tvmod._parse_cards(CARDS_C_TEXT)["alsa_card.pci-0000_00_0e.0"]
    card["active"] = tvmod.HDMI_PROFILE
    assert tvmod._profile_target(card, {"2"}, jack=False) == ""


def test_profile_target_falls_back_to_analog_when_unplugged(tvmod):
    card = tvmod._parse_cards(CARDS_C_TEXT)["alsa_card.pci-0000_00_0e.0"]
    card["active"] = tvmod.HDMI_PROFILE
    assert tvmod._profile_target(card, set(), jack=False) == tvmod.ANALOG_PROFILE


def test_profile_target_keeps_hdmi_card_without_monitor_alone(tvmod):
    """HDMI 卡没接显示器（active=off）时不要硬切，避免造一条空 sink。"""
    card = tvmod._parse_cards(CARDS_C_TEXT)["alsa_card.pci-0000_02_00.1"]
    assert tvmod._profile_target(card, set(), jack=False) == ""


class _R:
    def __init__(self, out=""):
        self.stdout = out
        self.returncode = 0


def test_playing_sink_ignores_corked_streams(monkeypatch, tvmod):
    """暂停/挂起的流不算「正在出声」，否则永远切不到 HDMI。"""
    sink_inputs = """Sink Input #1
\tSink: 0
\tCorked: yes
Sink Input #2
\tSink: 2
\tCorked: no
"""
    sinks = """Sink #0
\tName: alsa_output.pci-0000_00_0e.0.analog-stereo
Sink #2
\tName: alsa_output.pci-0000_00_0e.0.hdmi-stereo
"""

    def fake_run(cmd, *a, **k):
        if "sink-inputs" in cmd:
            return _R(sink_inputs)
        if "sinks" in cmd:
            return _R(sinks)
        return _R()

    monkeypatch.setattr(tvmod.subprocess, "run", fake_run)
    assert tvmod._audio_playing_sink() == "alsa_output.pci-0000_00_0e.0.hdmi-stereo"


def test_pcspkr_is_not_an_audio_output(tvmod):
    """真正现场：PulseAudio 重启后默认输出是 platform-pcspkr，它永远「可用」，
    于是 ensure_audio 的「保持上次选择」把它当成用户选择，HDMI 一声都不出。"""
    assert tvmod._is_junk_sink("alsa_output.platform-pcspkr.mono-fallback")
    assert not tvmod._is_junk_sink("alsa_output.pci-0000_00_0e.0.hdmi-stereo")
    assert not tvmod._is_junk_sink("alsa_output.platform-snd_aloop.0.analog-stereo")


def test_ensure_audio_switches_away_from_pcspkr(monkeypatch, tvmod):
    sinks = """Sink #0
\tName: alsa_output.platform-pcspkr.mono-fallback
\tMute: no
\tVolume: front-left: 65536 / 100%
Sink #4
\tName: alsa_output.pci-0000_00_0e.0.hdmi-stereo
\tMute: no
\tVolume: front-left: 65536 / 100%
"""
    calls = []

    def fake_run(cmd, *a, **k):
        calls.append(cmd)
        if cmd[:2] == ["pactl", "list"] and "sinks" in cmd:
            return _R(sinks)
        if cmd[:2] == ["pactl", "list"] and "cards" in cmd:
            return _R("")
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return _R("alsa_output.platform-pcspkr.mono-fallback\n")
        if cmd[:2] == ["pactl", "list"] and "sink-inputs" in cmd:
            return _R("")
        if cmd[:2] == ["pactl", "get-sink-mute"]:
            return _R("Mute: no\n")
        return _R()

    monkeypatch.setattr(tvmod.subprocess, "run", fake_run)
    monkeypatch.setattr(tvmod, "_pactl_ok", lambda: True)
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    tvmod.ensure_audio()
    assert ["pactl", "set-default-sink",
            "alsa_output.pci-0000_00_0e.0.hdmi-stereo"] in calls


_CARDS_PLUGGED = CARDS_C_TEXT.replace(
    "\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, latency offset: 0 usec, not available)",
    "\t\tanalog-output-headphones: Headphones (type: Headphones, priority: 9900, available: yes)\n"
    "\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, latency offset: 0 usec, not available)")


def test_profile_target_keeps_analog_when_jack_plugged(tvmod, monkeypatch):
    """3.5mm 插上音箱后不许被抢回 HDMI —— 那是人刚做的选择。"""
    monkeypatch.setattr(tvmod, "_analog_jack_plugged", lambda idx: True)
    cards = tvmod._parse_cards(CARDS_C_TEXT)
    card = cards["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(card, {"2"}, jack=True) == ""


def test_profile_target_keeps_analog_while_it_is_playing(tvmod):
    """有声音正从模拟口放，切 profile 会当场把那条 sink 销毁。"""
    cards = tvmod._parse_cards(CARDS_C_TEXT)
    card = cards["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(
        card, {"2"}, "alsa_output.pci-0000_00_0e.0.analog-stereo") == ""


def test_profile_target_switches_when_nothing_plugged_or_playing(tvmod):
    cards = tvmod._parse_cards(CARDS_C_TEXT)
    card = cards["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(card, {"2"}, jack=False) == "output:hdmi-stereo"


def test_analog_jack_reads_codec_switch_not_port_availability(tvmod, monkeypatch):
    """真机 ALC662 上 Line Out 端口常年 available，只有 codec 的 jack switch 可信。"""
    contents = """numid=29,iface=CARD,name='Line Out Jack'
  ; type=BOOLEAN,access=r-------,values=1
  : values=on
numid=28,iface=CARD,name='Line Jack'
  ; type=BOOLEAN,access=r-------,values=1
  : values=off
numid=31,iface=CARD,name='Speaker Phantom Jack'
  ; type=BOOLEAN,access=r-------,values=1
  : values=on
"""

    class _R2:
        returncode = 0

        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(tvmod.subprocess, "run", lambda *a, **k: _R2(contents))
    assert tvmod._analog_jack_plugged("2") is True


def test_analog_jack_false_when_only_phantom_speaker_on(tvmod, monkeypatch):
    contents = """numid=29,iface=CARD,name='Line Out Jack'
  : values=off
numid=30,iface=CARD,name='Front Headphone Jack'
  : values=off
numid=31,iface=CARD,name='Speaker Phantom Jack'
  : values=on
"""

    class _R2:
        returncode = 0

        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(tvmod.subprocess, "run", lambda *a, **k: _R2(contents))
    assert tvmod._analog_jack_plugged("2") is False


def test_card_ports_skip_part_of_profile_lines(tvmod):
    """`part of profile(s): ...` 是附属说明行，不是端口，混进来会把端口判断带偏。"""
    cards = tvmod._parse_cards(CARDS_C_TEXT.replace(
        "\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, latency offset: 0 usec, not available)",
        "\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, not available)\n"
        "\t\t\tpart of profile(s): output:analog-stereo, output:analog-stereo+input:analog-stereo"))
    names = [p[0] for p in cards["alsa_card.pci-0000_00_0e.0"]["ports"]]
    assert names == ["analog-output-lineout"]


def test_profile_target_moves_to_analog_when_jack_plugged_under_hdmi(tvmod, monkeypatch):
    """已经在 HDMI 上，又往 3.5mm 插了音箱 → 让插孔赢。"""
    monkeypatch.setattr(tvmod, "_analog_jack_plugged", lambda idx: True)
    cards = tvmod._parse_cards(CARDS_C_TEXT.replace(
        "Active Profile: output:analog-stereo", "Active Profile: output:hdmi-stereo"))
    card = cards["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(card, {"2"}, jack=True) == "output:analog-stereo"


def test_profile_target_keeps_hdmi_while_it_is_playing_even_if_plugged(tvmod, monkeypatch):
    """正在从 HDMI 出声时插耳机，不当场切（会掐断播放），下一轮等空闲再切。"""
    monkeypatch.setattr(tvmod, "_analog_jack_plugged", lambda idx: True)
    cards = tvmod._parse_cards(CARDS_C_TEXT.replace(
        "Active Profile: output:analog-stereo", "Active Profile: output:hdmi-stereo"))
    card = cards["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(
        card, {"2"}, "alsa_output.pci-0000_00_0e.0.hdmi-stereo") == ""


# --- 插孔读数去抖 / 切换静默期 / 起播空档（2026-12-06 kankan 现场） ---------
# 用户插上 3.5mm 音响，响了约 5 秒又被切回 HDMI。原因是插头刚插上时 codec 的
# jack switch 还是旧值，巡检一次就把「没插」当真，判成「显示器接了 → 走 HDMI」，
# 切 profile 直接销毁了正在出声的模拟 sink。

def test_profile_target_does_nothing_when_jack_state_unsettled(tvmod, monkeypatch):
    """插孔这一拍读不准 → 什么都不做，绝不按旧值把声音抢走。"""
    monkeypatch.setattr(tvmod, "_analog_jack_plugged",
                        lambda idx, settle=True: None)
    cards = tvmod._parse_cards(CARDS_C_TEXT)
    card = cards["alsa_card.pci-0000_00_0e.0"]
    assert tvmod._profile_target(card, {"2"}, jack=None) == ""


def test_analog_jack_returns_none_when_reading_is_flapping(tvmod, monkeypatch):
    """两次读数不一致 = 正在翻转，返回 None，不采信任一侧。"""
    tvmod._JACK_CACHE.clear()
    tvmod._JACK_CACHE["2"] = False          # 上一次采信值 = 没插
    reads = iter([
        "numid=1,iface=CARD,name='Line Out Jack'\n  : values=on\n",
        "numid=2,iface=CARD,name='Line Out Jack'\n  : values=off\n",
    ])

    class _R:
        returncode = 0

        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(tvmod.subprocess, "run", lambda *a, **k: _R(next(reads)))
    monkeypatch.setattr(tvmod.time, "sleep", lambda s: None)
    assert tvmod._analog_jack_plugged("2") is None


def test_analog_jack_trusts_settled_reading(tvmod, monkeypatch):
    """两次复读一致 → 采信插着。"""
    tvmod._JACK_CACHE.clear()
    tvmod._JACK_CACHE["2"] = False
    on = "numid=1,iface=CARD,name='Line Out Jack'\n  : values=on\n"

    class _R:
        returncode = 0

        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(tvmod.subprocess, "run", lambda *a, **k: _R(on))
    monkeypatch.setattr(tvmod.time, "sleep", lambda s: None)
    assert tvmod._analog_jack_plugged("2") is True
    assert tvmod._JACK_CACHE["2"] is True


def test_ensure_audio_profiles_is_quiet_right_after_a_switch(tvmod, monkeypatch):
    """刚切完的静默期内不再调 pactl set-card-profile（避免来回抖）。"""
    calls = []

    class _R:
        returncode = 0
        stdout = CARDS_C_TEXT

    monkeypatch.setattr(tvmod.subprocess, "run",
                        lambda *a, **k: calls.append(a) or _R())
    monkeypatch.setattr(tvmod, "_eld_connected_cards", lambda: {"2"})
    monkeypatch.setattr(tvmod, "_audio_playing_sink", lambda: "")
    monkeypatch.setattr(tvmod, "_recently_playing", lambda: "")
    monkeypatch.setattr(tvmod, "_analog_jack_plugged",
                        lambda idx, settle=True: False)
    monkeypatch.setattr(tvmod.time, "time", lambda: 1000.0)
    tvmod._PROFILE_LOCK_UNTIL = 1002.0      # 静默到 1002
    assert tvmod.ensure_audio_profiles() == 0
    assert not [c for c in calls if c[:2] == ("pactl", "set-card-profile")]


def test_recently_playing_covers_the_gap_between_tracks(tvmod, monkeypatch):
    """流刚消失的几秒内仍算「在播」，别在这个空档把 sink 切走。"""
    tvmod._LAST_PLAY_SINK = "alsa_output.pci-0000_00_0e.0.analog-stereo"
    tvmod._LAST_PLAY_AT = 100.0
    monkeypatch.setattr(tvmod.time, "time", lambda: 103.0)
    assert tvmod._recently_playing() == "alsa_output.pci-0000_00_0e.0.analog-stereo"
    monkeypatch.setattr(tvmod.time, "time", lambda: 100.0 + tvmod.PLAY_GUARD_SEC + 1)
    assert tvmod._recently_playing() == ""
