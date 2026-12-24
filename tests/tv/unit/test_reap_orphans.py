import pytest

import fnos_tv_launcher_processes as _processes


@pytest.fixture()
def tvmod():
    """进程监督实现已拆到显式模块；本文件直接验证模块边界。"""
    return _processes


"""收尸：孤儿 mpv 与第三方原生应用（红果TV 那条链）必须能被认出来。

背景（真机 2026-12-03）：桌面已经在前台，红果TV 的 sh / node / python main.py
和一个 mpv 还在后台跑，autoplay 继续下一集。根因三条，逐条钉住：

1. 红果的壳是 `./bin/fn-hongguo-tv-run` 起的，命令行里是相对路径，而
   orphan_native_app_pids 只认 `/` 开头的 token；
2. 它的 mpv socket 叫 fn-hongguo-tv-mpv-<pid>，不在内置应用的三条命名规则里；
3. 壳被杀后 node/python 被 init 收养，只 kill 单个 pid 收不干净。
"""


def test_mpv_window_id_parsed(tvmod):
    assert tvmod._mpv_window_id(
        "/usr/bin/mpv --no-config --wid=29360145 --idle=yes") == 29360145
    assert tvmod._mpv_window_id("/usr/bin/mpv --no-osc") == 0


def test_relative_app_cmd_recognised(tvmod, monkeypatch):
    """相对路径启动的第三方壳也要算孤儿（红果TV 现场形态）。"""
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["999"])
    monkeypatch.setattr(tvmod, "_proc_cmdline",
                        lambda pid: "/bin/sh ./bin/fn-hongguo-tv-run")
    monkeypatch.setattr(tvmod, "pid_alive", lambda pid: True)
    got = tvmod.orphan_native_app_pids(1, (), ("fn-hongguo-tv-run",))
    assert got == [999]


def test_absolute_app_cmd_still_recognised(tvmod, monkeypatch):
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["999"])
    monkeypatch.setattr(tvmod, "_proc_cmdline",
                        lambda pid: "/usr/local/bin/fnos-tv-media-run")
    monkeypatch.setattr(tvmod, "pid_alive", lambda pid: True)
    got = tvmod.orphan_native_app_pids(1, (), ("fnos-tv-media-run",))
    assert got == [999]


def test_unrelated_process_ignored(tvmod, monkeypatch):
    """系统进程不能被当成应用收掉。"""
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["999"])
    monkeypatch.setattr(tvmod, "_proc_cmdline",
                        lambda pid: "/usr/sbin/smbd -D")
    monkeypatch.setattr(tvmod, "pid_alive", lambda pid: True)
    assert tvmod.orphan_native_app_pids(1, (), ("fn-hongguo-tv-run",)) == []


def test_self_and_keep_excluded(tvmod, monkeypatch):
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["999", "1000", "1"])
    monkeypatch.setattr(tvmod, "_proc_cmdline",
                        lambda pid: "/usr/local/bin/fn-music-tv-run")
    monkeypatch.setattr(tvmod, "pid_alive", lambda pid: True)
    got = tvmod.orphan_native_app_pids(999, (1000,), ("fn-music-tv-run",))
    assert got == [1]


def test_tree_pids_expands_grandchildren(tvmod):
    kids = {10: [11, 12], 11: [13], 12: [], 13: []}
    assert sorted(tvmod.tree_pids(10, kids)) == [10, 11, 12, 13]


def test_orphan_mpv_by_dead_host_window(tvmod, monkeypatch):
    """宿主窗口不在可见列表里 → 这个 mpv 是孤儿，即使 socket 名字不认识。"""
    cmd = ("/usr/bin/mpv --idle=yes --wid=29360145 "
           "--input-ipc-server=/tmp/fn-hongguo-tv-mpv-1.sock")
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["777"])
    monkeypatch.setattr(tvmod, "_proc_cmdline", lambda pid: cmd)
    monkeypatch.setattr(tvmod, "x_visible_windows", lambda: ["4194304"])
    assert tvmod.orphan_mpv_pids() == [777]


def test_orphan_mpv_live_kept(tvmod, monkeypatch):
    """宿主窗口还在可见列表里（正在播）→ 绝不能收。"""
    cmd = "/usr/bin/mpv --idle=yes --wid=29360145"
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["777"])
    monkeypatch.setattr(tvmod, "_proc_cmdline", lambda pid: cmd)
    monkeypatch.setattr(tvmod, "x_visible_windows", lambda: ["29360145"])
    assert tvmod.orphan_mpv_pids() == []


def test_socket_marker_still_wins(tvmod, monkeypatch):
    """直播/影视/叠层那三条老判据不能因为新判据而失效。"""
    cmd = "/usr/bin/mpv --input-ipc-server=/tmp/native-live-1.sock"
    monkeypatch.setattr(tvmod.os, "listdir", lambda p: ["777"])
    monkeypatch.setattr(tvmod, "_proc_cmdline", lambda pid: cmd)
    monkeypatch.setattr(tvmod, "x_visible_windows", lambda: [])
    assert tvmod.orphan_mpv_pids() == [777]
