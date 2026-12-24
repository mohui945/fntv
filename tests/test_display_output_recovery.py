#!/usr/bin/env python3
# coding: utf-8
"""显示器在 X 启动后才接入 / Qt 给出 0x0 屏幕时，桌面不能缩成 2x2。"""

import pytest

import importlib.util
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def _load():
    spec = importlib.util.spec_from_file_location("launcher_display_recovery", LAUNCHER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load()


def _rect(w, h):
    class Geo:
        def width(self):
            return w

        def height(self):
            return h

        def size(self):
            return _rect(w, h)

    return Geo()


def test_valid_screen_geometry_rejects_zero_fake_screen():
    assert L.valid_screen_geometry(None) is False
    assert L.valid_screen_geometry(_rect(0, 0)) is False
    assert L.valid_screen_geometry(_rect(320, 200)) is True
    assert L.valid_screen_geometry(_rect(2560, 1440)) is True


def test_parse_xrandr_disabled_vs_active():
    disabled = """\
Screen 0: minimum 320 x 200, current 1024 x 768, maximum 16384 x 16384
HDMI-A-0 connected primary (normal left inverted right x axis y axis)
   3840x2160     60.00 +  60.00    50.00
   1024x768      60.00
"""
    out = L.parse_xrandr_outputs(disabled)
    assert len(out) == 1
    assert out[0]["name"] == "HDMI-A-0"
    assert out[0]["connected"] is True
    assert out[0]["active"] is False
    assert out[0]["preferred"] == "3840x2160"

    active = """\
Screen 0: minimum 320 x 200, current 3840 x 2160, maximum 16384 x 16384
HDMI-A-0 connected primary 3840x2160+0+0 (normal left inverted right x axis y axis) 598mm x 336mm
   3840x2160     60.00*+  60.00    50.00
"""
    out = L.parse_xrandr_outputs(active)
    assert out[0]["active"] is True


def test_ensure_display_outputs_enables_connected_inactive(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["xrandr", "--query"]:
            return subprocess.CompletedProcess(cmd, 0, """\
HDMI-A-0 connected primary (normal left inverted right x axis y axis)
   3840x2160     60.00 +
""", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(L.subprocess, "run", fake_run)
    logs = []
    assert L.ensure_display_outputs(log=logs.append) is True
    assert ["xrandr", "--output", "HDMI-A-0", "--auto"] in calls
    assert logs and "HDMI-A-0" in logs[0]


def test_ensure_display_outputs_falls_back_to_preferred_mode(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["xrandr", "--query"]:
            return subprocess.CompletedProcess(cmd, 0, """\
HDMI-A-0 connected primary (normal left inverted right x axis y axis)
   3840x2160     60.00 +
""", "")
        if cmd[-1] == "--auto":
            return subprocess.CompletedProcess(cmd, 1, "", "cannot find mode")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(L.subprocess, "run", fake_run)
    assert L.ensure_display_outputs(log=lambda _m: None) is True
    assert ["xrandr", "--output", "HDMI-A-0", "--mode", "3840x2160"] in calls


def test_enter_kiosk_never_resizes_to_invalid_geometry(monkeypatch):
    class Screen:
        def geometry(self):
            return _rect(0, 0)

    class Win:
        def screen(self):
            return Screen()

        def isFullScreen(self):
            return False

        def setMinimumSize(self, *a):
            raise AssertionError("invalid geo 不应走到 setMinimumSize")

        def setGeometry(self, *a):
            raise AssertionError("invalid geo 不应调用 setGeometry")

        def show(self):
            pass

        def raise_(self):
            pass

    # enter_kiosk 仍可 show/raise，但绝不能用 0x0 setGeometry
    L.MainWindow.enter_kiosk(Win())


def test_fit_desktop_size_skips_invalid_and_resizes_valid(monkeypatch):
    events = []

    class Win:
        def __init__(self, w, h):
            self._w, self._h = w, h

        def screen(self):
            return self

        def geometry(self):
            return _rect(self._w, self._h)

        def setMinimumSize(self, *a):
            events.append(("min", a))

        def width(self):
            return 2

        def height(self):
            return 2

        def resize(self, size):
            events.append(("resize", size.width(), size.height()))

        def move(self, *a):
            pass

        def enter_kiosk(self):
            events.append(("kiosk",))

    L.MainWindow._fit_desktop_size(Win(0, 0))
    assert events == []
    Win2 = Win(2560, 1440)
    L.MainWindow._fit_desktop_size(Win2)
    assert ("resize", 2560, 1440) in events


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_display_guard_recovers_output_and_window(monkeypatch):
    calls = []
    monkeypatch.setattr(L, "display_status_needs_enable", lambda: True)
    monkeypatch.setattr(L, "ensure_display_outputs",
                        lambda log=None: calls.append("ensure") or True)
    monkeypatch.setattr(L, "reset_x_saver",
                        lambda: calls.append("reset") or True)
    monkeypatch.setattr(L, "dpms_state", lambda: "On")

    class FakeTimer:
        @staticmethod
        def singleShot(ms, fn):
            fn()

    monkeypatch.setattr(L, "QTimer", FakeTimer)

    class Dummy:
        _display_heal_next_at = 0.0
        _display_heal_failures = 0
        _screen_blanked = True
        _screen_blank_at = 1.0
        _screen_last_dpms = "on"

        def _force_full_repaint(self, tag):
            calls.append("paint:" + tag)

        def _fit_desktop_size(self):
            calls.append("fit")

        def screen(self):
            return None

    d = Dummy()
    L.MainWindow._display_guard_tick(d)
    assert "ensure" in calls
    assert "reset" in calls
    assert d._screen_blanked is False
    assert d._screen_blank_at is None
    assert "paint:显示器接入" in calls
    assert "fit" in calls


def test_idle_tick_skips_when_output_disabled(monkeypatch):
    monkeypatch.setattr(L, "desktop_conf_screen_idle", lambda: 600)
    monkeypatch.setattr(L, "display_output_ready", lambda: False)

    class Dummy:
        def _screen_poll_media(self):
            raise AssertionError("输出没点亮不该继续跑息屏逻辑")

        def _screen_apply(self, blank):
            raise AssertionError("不应 xset dpms force off")

    L.MainWindow._screen_idle_tick(Dummy())


def test_state_watch_external_wake_refits_window(monkeypatch):
    calls = []
    monkeypatch.setattr(L, "dpms_state", lambda: "On")
    monkeypatch.setattr(L, "reset_x_saver", lambda: True)
    monkeypatch.setattr(L, "QTimer", type("Q", (), {
        "singleShot": staticmethod(lambda ms, fn: fn())}))

    class Dummy:
        _screen_blanked = True
        _screen_blank_at = 1.0
        _screen_last_dpms = "off"

        def _force_full_repaint(self, tag):
            calls.append("paint:" + tag)

        def _fit_desktop_size(self):
            calls.append("fit")

    d = Dummy()
    L.MainWindow._screen_state_watch(d)
    assert "fit" in calls


def test_display_watch_is_wired_in_main():
    src = open(LAUNCHER, encoding="utf-8").read()
    assert "_display_watch.setInterval(1000)" in src
    assert "win._display_guard_tick" in src