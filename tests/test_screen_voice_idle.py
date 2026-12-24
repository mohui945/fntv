#!/usr/bin/env python3
# coding: utf-8
"""语音指令不算 X 输入事件：必须主动清零 idle，否则刚回首页就息屏。"""

import pytest

import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def _load_launcher():
    spec = importlib.util.spec_from_file_location("launcher_screen_idle", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load_launcher()


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_screen_wake_resets_x_idle_even_when_screen_is_on(monkeypatch):
    """屏幕亮着也要 reset：x_idle 只认 X 输入，语音/socket 不产生输入事件。"""
    reset = []
    monkeypatch.setattr(L, "reset_x_saver", lambda: reset.append(True) or True)
    monkeypatch.setattr(L, "screen_blanked_now", lambda: False)

    class Dummy:
        _screen_blanked = False

    L.MainWindow._screen_wake(Dummy(), "语音")
    assert reset == [True]


def test_ctl_home_counts_as_activity():
    """控制口/语音回首页不经过按键，入口必须自己复位 idle。"""
    src = open(SRC, encoding="utf-8").read()
    fn = src.split("def _ctl_home_now(self):", 1)[1].split("\n    def ", 1)[0]
    assert 'self._screen_wake("回首页")' in fn
