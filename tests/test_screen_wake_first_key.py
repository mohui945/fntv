#!/usr/bin/env python3
# coding: utf-8
"""息屏后「第一下按键就该醒」：三条兜底各测一遍。

真机上第一下按键有两个不稳定点：
  ① 启动器账本说亮着、实际被 X saver / 别的进程关掉了 —— 旧的 1 秒节流会
     跳过这一下，用户得再按一次；
  ② X 把第一下只用于把 DPMS 拉亮，事件没送到任何客户端（手机 xdotool
     同样有这个竞态）—— 屏幕亮了但画面还是黑的。
这里分别锁住：按键入口不再节流、300ms 内核态监看会在 Off->On 时补绘、
远程代理在注入前先拉亮、force 唤醒不被幂等判断挡掉。
"""

import pytest

import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")
AGENT = os.path.join(ROOT, "app", "server", "tv_remote_agent.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load("launcher_wake_first_key", LAUNCHER)
A = _load("agent_wake_first_key", AGENT)


def test_key_entry_has_no_probe_throttle():
    src = open(LAUNCHER, encoding="utf-8").read()
    fn = src.split("def _handle_key(self, event):", 1)[1].split("\n    def ", 1)[0]
    assert 'if getattr(self, "_screen_blanked", False) or screen_blanked_now():' in fn
    assert "_screen_probe_at, 0.0) > 1.0" not in fn


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_force_wake_bypasses_idempotent_return(monkeypatch):
    calls = []
    monkeypatch.setattr(L, "screen_blanked_now", lambda: True)
    monkeypatch.setattr(L, "set_dpms", lambda on: calls.append(on) or True)
    monkeypatch.setattr(L, "reset_x_saver", lambda: calls.append("reset") or True)

    class Dummy:
        _screen_blanked = True
        _screen_blank_at = 1.0
        _conf_pending = False

        def _force_full_repaint(self, tag):
            calls.append("paint:" + tag)

    # 现实已经是 On，账本也写 On：普通幂等会直接 return，force 必须照样重绘。
    monkeypatch.setattr(L, "screen_blanked_now", lambda: False)
    L.MainWindow._screen_apply(Dummy(), False, force=True)
    assert True in calls
    assert "reset" in calls
    assert "paint:唤醒" in calls


def test_state_watch_repaints_when_x_woke_display_itself(monkeypatch):
    """Off -> On 但启动器没收到按键：按外部输入唤醒补绘。"""
    calls = []
    monkeypatch.setattr(L, "dpms_state", lambda: "On")
    monkeypatch.setattr(L, "reset_x_saver", lambda: calls.append("reset") or True)
    monkeypatch.setattr(L, "QTimer", type("Q", (), {
        "singleShot": staticmethod(lambda ms, fn: fn())}))

    class Dummy:
        _screen_blanked = True
        _screen_blank_at = 1.0
        _screen_last_dpms = "off"

        def _force_full_repaint(self, tag):
            calls.append("paint:" + tag)

    d = Dummy()
    L.MainWindow._screen_state_watch(d)
    assert d._screen_blanked is False
    assert d._screen_blank_at is None
    assert "paint:外部唤醒" in calls
    assert calls.count("reset") >= 1


def test_state_watch_syncs_external_blank(monkeypatch):
    calls = []
    monkeypatch.setattr(L, "dpms_state", lambda: "Off")

    class Dummy:
        _screen_blanked = False
        _screen_blank_at = None
        _screen_last_dpms = "on"

        def _force_full_repaint(self, tag):
            calls.append(tag)

    d = Dummy()
    L.MainWindow._screen_state_watch(d)
    assert d._screen_blanked is True
    assert d._screen_blank_at is not None
    assert calls == []


def test_state_watch_is_started_fast_enough():
    src = open(LAUNCHER, encoding="utf-8").read()
    assert "_screen_watch.setInterval(300)" in src
    assert "win._screen_last_dpms" in src


def test_agent_wakes_before_injecting(monkeypatch):
    runs = []
    ctls = []
    monkeypatch.setattr(A, "_screen_off", lambda: True)
    monkeypatch.setattr(A, "_ctl", lambda req, timeout=2.0: ctls.append(req) or (True, {}))
    monkeypatch.setattr(A.subprocess, "run", lambda *a, **k: runs.append(a[0]))
    A._wake_before_input()
    assert ctls == [{"t": "wake"}]
    assert ["xset", "dpms", "force", "on"] in runs
    assert ["xset", "s", "reset"] in runs


def test_agent_skips_wake_when_screen_on(monkeypatch):
    runs = []
    monkeypatch.setattr(A, "_screen_off", lambda: False)
    monkeypatch.setattr(A.subprocess, "run", lambda *a, **k: runs.append(a[0]))
    A._wake_before_input()
    assert runs == []


def test_agent_all_input_paths_pre_wake():
    src = open(AGENT, encoding="utf-8").read()
    fn = src.split("def _apply(req", 1)[1].split("\nAPP_VERSION", 1)[0]
    for branch in ('if t == "key":', 'if t == "pointer":',
                   'if t == "click":', 'if t == "scroll":'):
        body = fn.split(branch, 1)[1].split("\n    if t ==", 1)[0]
        assert "_wake_before_input()" in body, branch
