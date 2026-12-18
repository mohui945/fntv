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