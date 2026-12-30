"""tv_audio_devices：设备事件解析与变化描述。

这套东西的价值全在「插拔后第一时间说清谁走了、声音改走哪」，所以解析错一行
事件就等于没监听；描述写错则日志里看不出所以然。都锁死。
"""
from __future__ import annotations

import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "app" / "server"
sys.path.insert(0, str(SERVER))

import tv_audio_devices as tad  # noqa: E402


def test_parse_event_keeps_device_level_events():
    assert tad.parse_event("Event 'new' on sink #12") == ("new", "sink")
    assert tad.parse_event("Event 'remove' on source #3") == ("remove", "source")
    assert tad.parse_event("Event 'change' on card #1") == ("change", "card")
    assert tad.parse_event("Event 'change' on server #4294967295") == ("change", "server")


def test_parse_event_ignores_stream_and_junk():
    # 流的起落跟「声音该走哪」无关，跟着重挑会在播到一半时抢路由
    assert tad.parse_event("Event 'new' on sink_input #40") is None
    assert tad.parse_event("Event 'remove' on source_output #9") is None
    assert tad.parse_event("") is None
    assert tad.parse_event("Connection failure: Connection refused") is None


def test_describe_change_names_both_sides():
    before = {"sinks": [{"name": "alsa_output.hdmi-stereo"}],
              "sources": [{"name": "alsa_input.usb-mic"}]}
    after = {"sinks": [{"name": "alsa_output.hdmi-stereo"},
                       {"name": "alsa_output.usb-speaker"}],
             "sources": []}
    text = tad.describe_change(before, after)
    assert "新增输出设备 alsa_output.usb-speaker" in text
    assert "移除输入设备 alsa_input.usb-mic" in text


def test_describe_change_falls_back_to_default_switch():
    before = {"sinks": [{"name": "a"}], "sources": [],
              "default_sink": "a", "default_source": ""}
    after = {"sinks": [{"name": "a"}], "sources": [],
             "default_sink": "b", "default_source": ""}
    assert "默认输出 a -> b" in tad.describe_change(before, after)


def test_parse_blocks_reads_pactl_output():
    text = """
Sink #0
	State: RUNNING
	Name: alsa_output.pci-0000_04_00.1.hdmi-stereo
	Description: HDMI Audio
	Properties:
		device.description = "HDMI Audio"
		port.type = "hdmi"
Sink #1
	State: SUSPENDED
	Name: alsa_output.pci-0000_04_00.6.analog-stereo
	Description: Analog
	Properties:
		device.description = "Analog"
"""
    items = tad._parse_blocks(text, "sink")
    assert [i["name"] for i in items] == [
        "alsa_output.pci-0000_04_00.1.hdmi-stereo",
        "alsa_output.pci-0000_04_00.6.analog-stereo"]
    assert items[0]["state"] == "RUNNING"
    assert items[0]["desc"] == "HDMI Audio"

def test_parse_blocks_reads_ports_and_active_port():
    text = """
Sink #2
	State: SUSPENDED
	Name: alsa_output.pci-0000_04_00.6.analog-stereo
	Description: Analog
	Ports:
		analog-output-lineout: Line Out (type: Line, priority: 9000, not available)
		analog-output-headphones: Headphones (type: Headphones, priority: 9900, available)
	Active Port: analog-output-headphones
	Formats:
		pcm
"""
    items = tad._parse_blocks(text, "sink")
    assert items[0]["active_port"] == "analog-output-headphones"
    assert items[0]["ports"]["analog-output-lineout"] is False
    assert items[0]["ports"]["analog-output-headphones"] is True


def test_describe_change_detects_jack_port_change_with_same_sink_name():
    before = {"sinks": [{"name": "alsa_output.pci.analog-stereo",
                         "active_port": "analog-output-lineout",
                         "ports": {"analog-output-lineout": True,
                                   "analog-output-headphones": False}}],
              "sources": [], "cards": []}
    after = {"sinks": [{"name": "alsa_output.pci.analog-stereo",
                        "active_port": "analog-output-headphones",
                        "ports": {"analog-output-lineout": False,
                                  "analog-output-headphones": True}}],
             "sources": [], "cards": []}
    text = tad.describe_change(before, after)
    assert "端口/插孔变化" in text


def test_parse_cards_reads_active_profile_and_ports():
    text = """
Card #0
	Name: alsa_card.pci-0000_04_00.1
	Profiles:
		output:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, sources: 0, priority: 5900, available: no)
	Active Profile: off
	Ports:
		hdmi-output-0: HDMI / DisplayPort (type: HDMI, priority: 5900, latency offset: 0 usec, not available)
			Part of profile(s): output:hdmi-stereo
"""
    cards = tad._parse_cards(text)
    assert cards[0]["name"] == "alsa_card.pci-0000_04_00.1"
    assert cards[0]["active"] == "off"
    assert cards[0]["ports"]["hdmi-output-0"] is False


def test_switch_device_paths_uses_generic_ev_sw_capability(tmp_path):
    cap = tmp_path / "event11" / "device" / "capabilities"
    cap.mkdir(parents=True)
    (cap / "sw").write_text("4\n")
    cap0 = tmp_path / "event12" / "device" / "capabilities"
    cap0.mkdir(parents=True)
    (cap0 / "sw").write_text("0\n")
    cap2 = tmp_path / "event13" / "device" / "capabilities"
    cap2.mkdir(parents=True)
    (cap2 / "sw").write_text("140\n")
    assert tad.switch_device_paths(str(tmp_path)) == [
        "/dev/input/event11", "/dev/input/event13"]


def test_launcher_has_no_audio_poll_timer():
    src = (SERVER / "fnos-tv-launcher.py").read_text(encoding="utf-8")
    assert "_audio_watch" not in src
    assert "QTimer.singleShot(5000, _audio_watch)" not in src


def test_is_audio_switch_only_audio_jack_codes():
    assert tad.is_audio_switch(tad.EV_SW, 2, 1) is True    # 耳机插孔插入
    assert tad.is_audio_switch(tad.EV_SW, 8, 0) is True    # HDMI/DP 拔出
    assert tad.is_audio_switch(tad.EV_SW, 2, 2) is False   # 重复态
    assert tad.is_audio_switch(1, 2, 1) is False           # EV_KEY 不是插孔
    assert tad.is_audio_switch(tad.EV_SW, 0, 1) is False   # 盖子等无关开关
