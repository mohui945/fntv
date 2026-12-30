#!/usr/bin/env python3
# coding: utf-8
"""原生应用退出（退出键属于用户操作）必须重置息屏空闲计时。

背景：原生应用独占前台期间按键不经过启动器 notify()，_last_activity_at
不会刷新；播放期间 _screen_media_playing 又因 _native_proc 存在而不会关屏。
退出回首页时若不重新计时，下一拍 _screen_idle_tick 会用播放期间累积的旧
空闲值立即息屏。
"""

import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")
_SERVER = os.path.join(ROOT, "app", "server")
if _SERVER not in sys.path:
    sys.path.insert(0, _SERVER)


def _load():
    spec = importlib.util.spec_from_file_location("launcher_native_exit", LAUNCHER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load()


class _Proc:
    def exitCode(self):
        return 0

    def deleteLater(self):
        pass


class _Stack:
    def setCurrentWidget(self, w):
        pass


def test_native_exit_resets_screen_idle_before_returning_home():
    calls = []

    class Dummy:
        _native_proc = _Proc()
        _music_watchdog = None
        _playback_mode = False
        tile_btns = []
        stack = _Stack()
        home = object()

        def _native_pump(self, proc):
            pass

        def _hide_curtain(self):
            pass

        def _guard_input(self, seconds, why="", nav_seconds=None):
            pass

        def _screen_wake(self, why=""):
            calls.append(why)

        def show(self):
            pass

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

    d = Dummy()
    proc = d._native_proc
    L.MainWindow._native_finished(d, proc)
    assert d._native_proc is None
    assert calls == ["原生应用退出"]
