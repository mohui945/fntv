"""安装进度状态回归：root 安装进程不能被面板用户误判为「已退出」。

真机（2.7.90，干净 fnOS 虚拟机）：点「开始安装」后进度条一直 0%
+「安装进程已退出」，实际安装在跑并在几分钟后 100% 完成。
根因：install.lock 里是 root 进程的 pid，面板用户 os.kill(pid, 0)
抛 PermissionError，旧代码把它当成进程不存在。
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import panel  # noqa: E402


def _set_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(panel, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(panel, "LOCK_PATH", str(tmp_path / "install.lock"))


def _write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def test_running_state_with_root_pid_survives_eperm(monkeypatch, tmp_path):
    _set_paths(monkeypatch, tmp_path)
    _write(panel.STATE_PATH, json.dumps({
        "state": "running", "step": "步骤 5/18", "progress": 30,
        "error": "", "ts": int(time.time())}))
    _write(panel.LOCK_PATH, "12345")

    def _deny(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(panel.os, "kill", _deny)
    st = panel.get_state()
    assert st["state"] == "running"
    assert st["progress"] == 30


def test_running_state_with_dead_pid_is_failed(monkeypatch, tmp_path):
    _set_paths(monkeypatch, tmp_path)
    _write(panel.STATE_PATH, json.dumps({
        "state": "running", "step": "准备中", "progress": 2,
        "error": "", "ts": int(time.time())}))
    _write(panel.LOCK_PATH, "999999")

    def _gone(pid, sig):
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(panel.os, "kill", _gone)
    st = panel.get_state()
    assert st["state"] == "failed"
    assert st["progress"] == 0


def test_running_state_fresh_lock_missing_keeps_running(monkeypatch, tmp_path):
    _set_paths(monkeypatch, tmp_path)
    _write(panel.STATE_PATH, json.dumps({
        "state": "running", "step": "已排队", "progress": 1,
        "error": "", "ts": int(time.time())}))
    # 锁还没写上的窗口
    st = panel.get_state()
    assert st["state"] == "running"


def test_running_state_old_lock_missing_fails(monkeypatch, tmp_path):
    _set_paths(monkeypatch, tmp_path)
    _write(panel.STATE_PATH, json.dumps({
        "state": "running", "step": "已排队", "progress": 1,
        "error": "", "ts": int(time.time()) - 600}))
    st = panel.get_state()
    assert st["state"] == "failed"
