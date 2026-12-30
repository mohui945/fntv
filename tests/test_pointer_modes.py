#!/usr/bin/env python3
# coding: utf-8
"""飞鼠/触控板：TV 端指针会话状态机与代理命令门控。

覆盖：air/pad/off 严格互斥、切换不隐藏箭头、sid 校验与迟到 stop 忽略、
租约超时自动收光标、代理转发 op/sid、不再假成功、pointer_batch 限幅、
文本/退格/右键命令与 stale_session 门控。
"""
import importlib.util
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PyQt6.QtWidgets import QApplication

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")
AGENT = os.path.join(ROOT, "app", "server", "tv_remote_agent.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_APP = None


@pytest.fixture(scope="module")
def L():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    assert _APP is not None
    return _load("launcher_pointer_modes", LAUNCHER)


@pytest.fixture(scope="module")
def A():
    return _load("agent_pointer_modes", AGENT)


class DummyOverlay:
    def __init__(self):
        self.shown = False
        self.shows = 0
        self.hides = 0
        self.feedback = []

    def show_cursor(self):
        self.shown = True
        self.shows += 1

    def hide(self):
        self.shown = False
        self.hides += 1

    def sync_position(self):
        pass

    def keep_on_top(self):
        pass

    def press_feedback(self, b=1):
        self.feedback.append(b)

    def close(self):
        self.shown = False

    def isVisible(self):
        return self.shown


class DummyHider:
    def __init__(self):
        self.active = False
        self.activates = 0
        self.deactivates = 0
        self.sweeps = 0

    def activate(self):
        self.active = True
        self.activates += 1
        return True

    def deactivate(self):
        self.active = False
        self.deactivates += 1

    def sweep(self):
        self.sweeps += 1


@pytest.fixture
def ctl(L, monkeypatch):
    unclutter = []
    monkeypatch.setattr(L, "set_unclutter", lambda on: unclutter.append(bool(on)) or bool(on))
    c = L._PointerSessionController(None)
    c.overlay = DummyOverlay()
    c.hider = DummyHider()
    c.unclutter = unclutter
    yield c
    c._timer.stop()
    c._lease.stop()


def test_air_start_state(ctl):
    st = ctl.apply({"t": "pointer_mode", "v": "air", "op": "start", "sid": "a1"})
    assert st["ok"] is True and st["mode"] == "air"
    assert st["cursor_visible"] is True and st["sid"] == "a1"
    assert ctl.overlay.shown and ctl.hider.active
    assert ctl.unclutter[-1] is False
    assert ctl._timer.isActive() and ctl._lease.isActive()


def test_heartbeat_sid_and_mode_validation(ctl):
    ctl.apply({"t": "pointer_mode", "v": "air", "op": "start", "sid": "a1"})
    assert ctl.apply({"t": "pointer_mode", "v": "air", "op": "heartbeat", "sid": "a1"})["ok"]
    bad = ctl.apply({"t": "pointer_mode", "v": "air", "op": "heartbeat", "sid": "old"})
    assert bad["ok"] is False and bad["error"] == "stale_session"
    conflict = ctl.apply({"t": "pointer_mode", "v": "pad", "op": "heartbeat", "sid": "a1"})
    assert conflict["ok"] is False and conflict["error"] == "mode_conflict"


def test_switch_air_to_pad_keeps_cursor_visible(ctl):
    ctl.apply({"t": "pointer_mode", "v": "air", "op": "start", "sid": "a1"})
    st = ctl.apply({"t": "pointer_mode", "v": "pad", "op": "start", "sid": "p1"})
    assert st["mode"] == "pad" and st["sid"] == "p1"
    # 切换互斥模式时箭头不闪、不隐藏
    assert ctl.overlay.shown and ctl.overlay.hides == 0
    assert ctl.hider.activates == 1 and ctl.hider.deactivates == 0


def test_late_stop_from_old_sid_ignored(ctl):
    ctl.apply({"t": "pointer_mode", "v": "air", "op": "start", "sid": "a1"})
    ctl.apply({"t": "pointer_mode", "v": "pad", "op": "start", "sid": "p1"})
    st = ctl.apply({"t": "pointer_mode", "v": "off", "op": "stop", "sid": "a1"})
    assert st["ok"] is True and st.get("ignored") is True
    assert ctl.mode == "pad" and ctl.overlay.shown
    st2 = ctl.apply({"t": "pointer_mode", "v": "off", "op": "stop", "sid": "p1"})
    assert st2["mode"] == "off" and st2["cursor_visible"] is False
    assert not ctl.overlay.shown and ctl.hider.deactivates == 1
    assert ctl.unclutter[-1] is True
    assert ctl.sid == ""


def test_parses_air_alias_and_rejects_bad_mode(ctl):
    st = ctl.apply({"t": "pointer_mode", "v": "飞鼠", "sid": "f1"})
    assert st["mode"] == "air" and st["sid"] == "f1"
    bad = ctl.apply({"t": "pointer_mode", "v": "bogus"})
    assert bad["ok"] is False and bad["error"] == "bad_pointer_mode"
    assert ctl.mode == "air"


def test_lease_timeout_hides_cursor(ctl, monkeypatch):
    ctl.apply({"t": "pointer_mode", "v": "pad", "sid": "p1"})
    assert ctl.overlay.shown
    ctl.last_seen = 0.0
    ctl._lease_tick()
    assert ctl.mode == "off" and not ctl.overlay.shown
    assert ctl.hider.active is False
    assert ctl.unclutter[-1] is True


def test_feedback_triggers_overlay(ctl):
    ctl.apply({"t": "pointer_mode", "v": "air", "sid": "a1"})
    r = ctl.feedback({"b": 3})
    assert r["ok"] is True and ctl.overlay.feedback == [3]


class DummyWorker:
    def __init__(self):
        self.calls = []

    def submit(self, kind, args=(), timeout=2.0):
        self.calls.append((kind, args))
        return True, {}


@pytest.fixture
def agent(A, monkeypatch):
    A._pointer_mark("off", "", active=False)
    w = DummyWorker()
    monkeypatch.setattr(A, "_INPUT", w)
    monkeypatch.setattr(A, "_wake_before_input", lambda: None)
    return A


def test_agent_pointer_mode_forwards_op_and_sid_without_fake_success(agent, monkeypatch):
    seen = []

    def fake_ctl(body, timeout=6.0):
        seen.append(body)
        if body.get("v") == "air" and body.get("op") == "start":
            return True, {"ok": True, "mode": "air", "cursor_visible": True,
                          "sid": body.get("sid")}
        if body.get("v") == "off":
            return True, {"ok": True, "mode": "off", "cursor_visible": False, "sid": ""}
        return True, {"ok": True, "mode": "air", "cursor_visible": True, "sid": "x"}

    monkeypatch.setattr(agent, "_ctl", fake_ctl)
    ok, p = agent._apply({"t": "pointer_mode", "v": "飞鼠", "op": "start", "sid": "s1"})
    assert ok and p["mode"] == "air"
    assert seen[-1] == {"t": "pointer_mode", "v": "air", "op": "start", "sid": "s1"}
    assert agent._POINTER["mode"] == "air" and agent._POINTER["sid"] == "s1"
    ok2, p2 = agent._apply({"t": "pointer_mode", "v": "off", "op": "stop", "sid": "s1"})
    assert ok2 and p2["mode"] == "off"
    assert agent._POINTER["mode"] == "off"

    # 启动器不可达时必须如实报错，不能像老代码那样假成功
    monkeypatch.setattr(agent, "_ctl", lambda body, timeout=6.0: (False, {"error": "launcher_unreachable"}))
    ok3, p3 = agent._apply({"t": "pointer_mode", "v": "air", "op": "start", "sid": "s2"})
    assert ok3 is False and p3["error"] == "launcher_unreachable"


def test_agent_pointer_batch_sid_gate_and_clamp(agent):
    ok, p = agent._apply({"t": "pointer_batch", "sid": "nope", "pts": [[10, 10]]})
    assert ok is False and p["error"] == "stale_session"
    assert agent._INPUT.calls == []

    agent._pointer_mark("air", "s1", active=True)
    ok, p = agent._apply({"t": "pointer_batch", "sid": "s1",
                          "pts": [[900, 900], [900, 900], [50, -10]]})
    assert ok is True and p["dx"] == 1200 and p["dy"] == 1200
    assert agent._INPUT.calls[-1][0] == "batch"
    assert sum(x for x, _ in agent._INPUT.calls[-1][1][0]) == 1200


def test_agent_click_button_text_key_commands(agent):
    agent._pointer_mark("pad", "p1", active=True)
    ok, p = agent._apply({"t": "click", "b": 3, "n": 1, "sid": "p1"})
    assert ok and p["b"] == 3 and agent._INPUT.calls[-1] == ("click", (3, 1))
    ok, p = agent._apply({"t": "button", "b": 1, "action": "down", "sid": "p1"})
    assert ok and agent._INPUT.calls[-1] == ("button", (1, True))
    ok, p = agent._apply({"t": "text", "s": "你好", "sid": "p1"})
    assert ok and p["len"] == 2 and agent._INPUT.calls[-1] == ("text", ("你好",))
    ok, p = agent._apply({"t": "key", "k": "backspace", "sid": "p1"})
    assert ok and p["sym"] == "BackSpace" and agent._INPUT.calls[-1][0] == "key"
    ok, p = agent._apply({"t": "text", "s": "x" * 513, "sid": "p1"})
    assert ok is False and p["error"] == "text_too_long"
    # 文本按键在指针会话中不允许裸奔（不带 sid）
    ok, p = agent._apply({"t": "key", "k": "backspace"})
    assert ok is False and p["error"] == "stale_session"


def test_agent_features_advertise_pointer_v2(A):
    src = open(AGENT, encoding="utf-8").read()
    for feat in ("pointer_air", "pointer_batch", "text_input", "pointer_lease"):
        assert '"%s"' % feat in src
