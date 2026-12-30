#!/usr/bin/env python3
# coding: utf-8 -*-
"""原生应用（音乐TV等）在前台时，语音/遥控打开网页应用必须先收掉原生窗口。

真机现象：音乐TV 正在前台，说「打开相册」后相册后端已启动、启动器 stack
也切到了 web，但启动器仍被 hide() 在原生窗口下面，屏幕继续停在音乐TV。
"""

import importlib.util
import os
import signal
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")
_SERVER = os.path.join(ROOT, "app", "server")
if _SERVER not in sys.path:
    sys.path.insert(0, _SERVER)


def _load():
    spec = importlib.util.spec_from_file_location("launcher_native_to_web", LAUNCHER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load()


class _Proc:
    def __init__(self, pid=4321, code=15):
        self._pid = pid
        self._code = code

    def processId(self):
        return self._pid

    def exitCode(self):
        return self._code

    def deleteLater(self):
        pass

    def terminate(self):
        pass

    def kill(self):
        pass


def test_open_web_app_while_native_runs_defers_until_native_stops(monkeypatch):
    switched = []

    class Dummy:
        urls = ["http://127.0.0.1:18080/album", "http://127.0.0.1:18081/music"]
        catalog = [
            {"name": "相册", "type": "web"},
            {"name": "音乐TV", "type": "native", "cmd": "/usr/local/bin/music"},
        ]
        _native_proc = object()

        def _switch_from_native(self, idx, app):
            switched.append((idx, app.get("name"), app.get("type")))

    d = Dummy()
    L.NativeAppMixin.open_app(d, 0)
    assert switched == [(0, "相册", "web")]


def test_switch_from_native_raises_launcher_curtain_and_terminates_tree(monkeypatch):
    events = []
    timers = []

    class Dummy:
        _native_proc = _Proc(4321)

        def _show_curtain(self, name):
            events.append(("curtain", name))

        def show(self):
            events.append(("show",))

        def raise_(self):
            events.append(("raise",))

        def activateWindow(self):
            events.append(("activate",))

        def enter_kiosk(self):
            events.append(("kiosk",))

        def _guard_input(self, seconds, why="", nav_seconds=None):
            events.append(("guard", seconds, why))

        def _kill_tree(self, pid, sig):
            events.append(("kill_tree", pid, sig))

    monkeypatch.setattr(L.QTimer, "singleShot",
                        lambda ms, cb=None: timers.append((ms, cb)))
    d = Dummy()
    d._switch_from_native = L.NativeAppMixin._switch_from_native.__get__(d)
    ok = L.NativeAppMixin._switch_from_native(
        d, 3, {"name": "相册", "type": "web"})
    assert ok is True
    assert d._pending_open_idx == 3
    assert ("curtain", "相册") in events
    assert ("show",) in events and ("raise",) in events
    assert ("kill_tree", 4321, signal.SIGTERM) in events
    assert timers and timers[0][0] == 1800


def test_native_finished_continues_pending_web_app(monkeypatch):
    calls = []

    class _Stack:
        def setCurrentWidget(self, w):
            calls.append(("stack", w))

    class Dummy:
        _native_proc = _Proc()
        _music_watchdog = None
        _playback_mode = False
        tile_btns = []
        _pending_open_idx = 2
        urls = ["u0", "u1", "http://127.0.0.1:18080/album"]
        home = "home"
        stack = _Stack()

        def _native_pump(self, proc):
            pass

        def _hide_curtain(self):
            calls.append(("hide_curtain",))

        def _guard_input(self, seconds, why="", nav_seconds=None):
            pass

        def _screen_wake(self, why=""):
            pass

        def show(self):
            calls.append(("show",))

        def raise_(self):
            pass

        def activateWindow(self):
            pass

        def enter_kiosk(self):
            pass

        def _restore_desktop_focus(self, force=False):
            pass

        def _reap_stale_native(self, why=""):
            pass

        def _reap_orphan_mpv(self, why=""):
            pass

        def _restore_home_focus(self):
            pass

        def open_app(self, idx):
            calls.append(("open_app", idx))

    monkeypatch.setattr(L.QTimer, "singleShot", lambda *a, **k: None)
    d = Dummy()
    proc = d._native_proc
    L.MainWindow._native_finished(d, proc)
    assert d._native_proc is None
    assert d._pending_open_idx is None
    assert ("open_app", 2) in calls


def test_ctl_home_clears_pending_switch():
    events = []

    class Dummy:
        _pending_open_idx = 2
        _native_proc = _Proc(999)

        def _screen_wake(self, why=""):
            events.append(("wake", why))

        def _kill_tree(self, pid, sig):
            events.append(("kill", pid, sig))

    d = Dummy()
    d._native_proc.waitForFinished = lambda ms: True
    L.VoiceControlMixin._ctl_home_now(d)
    assert d._pending_open_idx is None
    assert ("kill", 999, signal.SIGTERM) in events


import pytest as _pytest_native_mode
_pytest_native_mode.skip("纯原生桌面已移除网页应用切换", allow_module_level=True)
