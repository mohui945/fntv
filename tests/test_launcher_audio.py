"""启动器音频辅助模块的显式边界与行为测试。"""
import ast
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
LIB = os.path.join(ROOT, "app", "lib")
for _p in (LIB, SERVER):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import fnos_tv_launcher_audio as A


def test_module_has_no_launcher_globals():
    path = os.path.join(SERVER, "fnos_tv_launcher_audio.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    loaded = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
              and isinstance(n.ctx, ast.Load)}
    assert "_P" not in loaded
    assert "LOCAL_BACKENDS" not in loaded
    assert "MainWindow" not in loaded


def test_launcher_imports_audio_module_and_no_longer_defines_audio_funcs():
    path = os.path.join(SERVER, "fnos-tv-launcher.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    top_funcs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for moved in ("_pactl_ok", "restart_audio_server", "_parse_cards",
                  "_parse_sinks", "_is_junk_sink", "_manual_sink_conf",
                  "_profile_target", "_expected_sink", "ensure_audio_profiles",
                  "ensure_audio"):
        assert moved not in top_funcs, moved
    assert "from fnos_tv_launcher_audio import" in src


def test_expected_sink_from_card_and_profile():
    assert A._expected_sink(
        "alsa_card.pci-0000_04_00.1", "output:hdmi-stereo"
    ) == "alsa_output.pci-0000_04_00.1.hdmi-stereo"
    assert A._expected_sink("custom_card", "output:analog-stereo") == \
        "custom_card.analog-stereo"
    assert A._expected_sink("alsa_card.x", "off") == ""
    assert A._expected_sink("", "output:hdmi-stereo") == ""


def test_parse_cards_extracts_profile_and_port():
    text = """Card #0
\tName: alsa_card.pci-0000_04_00.1
\talsa.card = "1"
\tProfiles:
\t\toutput:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, sources: 0, priority: 38668, available: yes)
\t\toutput:analog-stereo: Analog Stereo Output (sinks: 1, sources: 0, priority: 39268, available: yes)
\tActive Profile: output:analog-stereo
\tPorts:
\t\tanalog-output-lineout: Line Out (type: Line, priority: 9000, available)
"""
    cards = A._parse_cards(text)
    card = cards["alsa_card.pci-0000_04_00.1"]
    assert card["alsa_card"] == "1"
    assert card["active"] == "output:analog-stereo"
    assert card["profiles"][A.HDMI_PROFILE] == (True, 38668)
    assert card["ports"][0][0] == "analog-output-lineout"


def test_parse_sinks_localized_mute_and_ports():
    text = """Sink #1
\tName: alsa_output.pci-0000_04_00.1.hdmi-stereo
\tMute: 否
\tVolume: front-left: 26214 /  40% / -23.88 dB
\tActive Port: hdmi-output-0
\tPorts:
\t\thdmi-output-0: HDMI / DisplayPort (type: HDMI, priority: 5900, available)
"""
    sinks = A._parse_sinks(text)
    s = sinks["alsa_output.pci-0000_04_00.1.hdmi-stereo"]
    assert s["mute"] is False and s["volume"] == 40
    assert s["port"] == "hdmi-output-0"
    assert s["ports"] == [("hdmi-output-0", "HDMI", 5900, True)]


def test_is_junk_sink_filters_beep_echo_and_auto_null():
    assert A._is_junk_sink("auto_null")
    assert A._is_junk_sink("auto_null.monitor")
    assert A._is_junk_sink("alsa_output.platform-pcspkr.mono-fallback")
    assert A._is_junk_sink("alsa_output.x.echo-cancel")
    assert A._is_junk_sink("alsa_output.arbitrary.null.stereo",
                           {"driver": "module-null-sink.c",
                            "props": {"device.class": "abstract"}})
    assert A._is_junk_sink("alsa_output.arbitrary.filter.stereo",
                           {"driver": "module-echo-cancel.c",
                            "props": {"device.class": "filter",
                                      "device.master_device": "alsa_output.x"}})
    assert not A._is_junk_sink("alsa_output.pci.hdmi-stereo")
    assert not A._is_junk_sink("alsa_output.arbitrary.usb.stereo",
                               {"driver": "module-alsa-card.c",
                                "props": {"device.class": "sound",
                                          "device.bus": "usb"}})


def test_best_sink_by_priority_prefers_available_hdmi():
    sinks = {
        "alsa_output.pci.analog-stereo": {
            "index": "1", "port": "analog-output-lineout",
            "ports": [("analog-output-lineout", "Line", 9000, True)],
            "mute": False, "volume": 50,
        },
        "alsa_output.pci.hdmi-stereo": {
            "index": "2", "port": "hdmi-output-0",
            "ports": [("hdmi-output-0", "HDMI", 5900, True)],
            "mute": False, "volume": 50,
        },
    }
    assert A._best_sink_by_priority(sinks) == "alsa_output.pci.hdmi-stereo"


def test_manual_sink_conf_reads_state(monkeypatch):
    monkeypatch.setattr(A.C_STATE, "AUDIO", types.SimpleNamespace(
        read=lambda: {"sink": "alsa_output.hdmi", "last_manual": "alsa_output.analog"}))
    assert A._manual_sink_conf() == ("alsa_output.hdmi", "alsa_output.analog")
    monkeypatch.setattr(A.C_STATE, "AUDIO", types.SimpleNamespace(read=lambda: None))
    assert A._manual_sink_conf() == ("", "")
