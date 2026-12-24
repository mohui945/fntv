# -*- coding: utf-8 -*-
"""原生应用收尸（用户反馈：进/退任何应用都闪一下红果TV 首页）。

根因不是「主页没画好」，是**上一轮的原生应用没退干净**：红果TV 这类应用退出后
进程/窗口还留在 X 上（升级重启启动器、应用崩溃、被 KILL 都会这样），它压在主页
后面继续放声音；启动器一 hide()（进别的原生应用）或某个应用窗口销毁时，这张
旧窗口就被露出来一瞬 —— 看起来就是「闪一下红果首页」。

所以启动器要在三个时机收尸。这里钉住判定逻辑本身：
1. 只认同装在 @appcenter 或 /usr/local/bin/{fn-,fnos-tv-}* 的原生入口；
2. 启动器自己、正在跑的那个应用、mpv 一律不碰；
3. 命中时连同它起的 mpv（--wid 指向该窗口）一起收；
4. 没残留时绝不动手。
"""
import os
import signal
import subprocess
import sys
import time

import pytest

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

import fnos_tv_launcher_processes as _processes


@pytest.fixture(scope="module")
def tvmod():
    """进程监督实现已拆到显式模块；本文件直接验证模块边界。"""
    return _processes


@pytest.fixture(scope="module")
def L(tvmod):
    return tvmod


def test_is_native_app_pid_accepts_appcenter_entry(L, monkeypatch):
    monkeypatch.setattr(L, "_proc_cmdline",
                        lambda pid: "/vol1/@appcenter/hongguotv/app/main.py")
    assert L.is_native_app_pid(1234, own_pid=999) is True


def test_is_native_app_pid_accepts_bundled_native(L, monkeypatch):
    for cmd in ("/usr/local/bin/fnos-tv-media/main.py",
                "/usr/local/bin/fnos-tv-live-native.py",
                "/usr/local/bin/fn-music-tv-run"):
        monkeypatch.setattr(L, "_proc_cmdline", lambda pid, c=cmd: c)
        assert L.is_native_app_pid(1234, own_pid=999) is True, cmd


def test_is_native_app_pid_rejects_self_and_helpers(L, monkeypatch):
    # 自家启动器
    monkeypatch.setattr(L, "_proc_cmdline",
                        lambda pid: "python3 /usr/local/bin/fnos-tv-launcher")
    assert L.is_native_app_pid(111, own_pid=111) is False
    # QtWebEngine 子进程（命令行里也带 @appcenter 字样的情况也要挡住）
    monkeypatch.setattr(L, "_proc_cmdline",
                        lambda pid: "/usr/lib/qt6/libexec/QtWebEngineProcess "
                                    "--application-name=fnos-tv-launcher")
    assert L.is_native_app_pid(222, own_pid=111) is False
    # mpv（应用自己的播放器，由 --wid 精确收，不能在这里宽匹配）
    monkeypatch.setattr(L, "_proc_cmdline",
                        lambda pid: "/usr/bin/mpv --wid=8388614 "
                                    "http://x/@appcenter/a.mp4")
    assert L.is_native_app_pid(333, own_pid=111) is False


def test_is_native_app_pid_rejects_unrelated(L, monkeypatch):
    monkeypatch.setattr(L, "_proc_cmdline", lambda pid: "/usr/bin/bash -l")
    assert L.is_native_app_pid(444, own_pid=111) is False
    monkeypatch.setattr(L, "_proc_cmdline", lambda pid: "")
    assert L.is_native_app_pid(555, own_pid=111) is False


def test_stale_windows_filters_self_and_current(L, monkeypatch):
    monkeypatch.setattr(L, "x_visible_windows", lambda: ["10", "20", "30"])
    monkeypatch.setattr(L, "x_window_pid", lambda w: {"10": 111, "20": 222,
                                                      "30": 333}[w])
    cmds = {111: "python3 /usr/local/bin/fnos-tv-launcher",
            222: "/vol1/@appcenter/hongguotv/app/main.py",
            333: "/usr/local/bin/fnos-tv-media/main.py"}
    monkeypatch.setattr(L, "_proc_cmdline", lambda pid: cmds.get(int(pid), ""))
    # 111 = 自己；333 = 正在跑的那个应用（keep）
    assert L.stale_native_windows(111, keep_pids=[333]) == [("20", 222)]


def test_reap_kills_stale_app_and_its_mpv(L, monkeypatch):
    monkeypatch.setattr(L, "x_visible_windows", lambda: ["8388614"])
    monkeypatch.setattr(L, "x_window_pid", lambda w: 222)
    monkeypatch.setattr(L, "_proc_cmdline",
                        lambda pid: "/vol1/@appcenter/hongguotv/app/main.py"
                        if int(pid) == 222 else "")
    monkeypatch.setattr(L, "_pids_with_arg",
                        lambda needle: [999] if needle == "--wid=8388614" else [])
    killed = []
    monkeypatch.setattr(L, "terminate_pids",
                        lambda pids, **kw: killed.extend(pids) or [])
    out = L.reap_stale_native_apps(111, keep_pids=[], log=None)
    assert sorted(out) == [222, 999], out
    assert sorted(killed) == [222, 999], killed


def test_reap_does_nothing_without_stale(L, monkeypatch):
    monkeypatch.setattr(L, "x_visible_windows", lambda: [])
    # 无窗口残留进程也要一起清空：否则测试会去扫真实的 /proc，
    # 在装了本应用的机器上捞到真进程，断言就成了「看这台机器装没装东西」。
    monkeypatch.setattr(L, "orphan_native_app_pids", lambda *a, **k: [])
    called = []
    monkeypatch.setattr(L, "terminate_pids",
                        lambda pids, **kw: called.append(pids) or [])
    assert L.reap_stale_native_apps(111) == []
    assert called == [], "没有残留就不许动手（误杀正在跑的应用是不可接受的）"


def test_reap_keeps_current_app(L, monkeypatch):
    """正在跑的应用（keep_pids）哪怕窗口在屏幕上也不许动。"""
    monkeypatch.setattr(L, "x_visible_windows", lambda: ["77"])
    monkeypatch.setattr(L, "x_window_pid", lambda w: 4242)
    monkeypatch.setattr(L, "_proc_cmdline",
                        lambda pid: "/usr/local/bin/fnos-tv-live-native.py")
    called = []
    monkeypatch.setattr(L, "terminate_pids",
                        lambda pids, **kw: called.append(pids) or [])
    assert L.reap_stale_native_apps(111, keep_pids=[4242]) == []
    assert called == []


def test_pid_alive_on_dead_pid(L):
    assert L.pid_alive(999999999) is False
    assert L.pid_alive(0) is False
    assert L.pid_alive(None) is False


def test_terminate_pids_terminates_polite_process(L):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        time.sleep(0.2)
        assert L.pid_alive(p.pid)
        left = L.terminate_pids([p.pid], grace=0.6, step=0.05)
        p.wait(timeout=5)
        assert p.returncode in (-signal.SIGTERM, -signal.SIGKILL)
        assert left == [], left
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=5)


def test_terminate_pids_escalates_when_sigterm_ignored(L):
    p = subprocess.Popen([sys.executable, "-c",
                          "import signal,time;"
                          "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                          "time.sleep(30)"])
    try:
        time.sleep(0.3)
        L.terminate_pids([p.pid], grace=0.4, step=0.05)
        p.wait(timeout=5)
        assert p.returncode == -signal.SIGKILL, p.returncode
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=5)
