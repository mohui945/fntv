"""后端兜底回收：启动器必须能收掉「别人拉起的」后端进程。

背景（真机实测）：原生直播为了「下次进直播不用重等后端」，用
`Popen(..., start_new_session=True)` 自己拉 8765 后端。启动器只知道它自己
Popen 的那几个（_spawned_backends），这类进程一杀前台就成了 ppid=1 的孤儿，
**首页闲置 5 分钟也回收不掉**（实测跑了 1h23m / 22MB）。
所以回收改成「Popen 句柄 + 按端口反查」两条路。

这里钉死四件事：
1. backend_pids_on 能按端口找到监听者（自己进程也算）；
2. is_own_backend 只认 cmdline 里带 <appdir>/<script> 的进程；
3. _stop_backends 能收掉没登记过的后端（子进程真的死、端口真的释放）；
4. **端口被别的程序占着时绝不误杀**——这条最关键，写错就是杀别人的服务。
"""
import os
import socket
import subprocess
import sys
import time

import pytest


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_listen(port, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def _wait_close(port, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                time.sleep(0.05)
        except OSError:
            return True
    return False


SERVER_SRC = """import socket, sys, time
port = int(sys.argv[1])
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", port))
s.listen(5)
time.sleep(120)
"""


def _spawn(script, port):
    proc = subprocess.Popen([sys.executable, str(script), str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert _wait_listen(port), "测试用监听进程没起来"
    return proc


@pytest.fixture()
def listener(tmp_path):
    """一个 cmdline 形如 python3 <tmp>/server.py <port> 的监听进程。"""
    script = tmp_path / "server.py"
    script.write_text(SERVER_SRC)
    port = _free_port()
    proc = _spawn(script, port)
    yield tmp_path, port, proc
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


@pytest.fixture()
def foreign(tmp_path):
    """端口被占，但占用者的 cmdline 与后端脚本无关（模拟别人的服务）。"""
    script = tmp_path / "unrelated.py"
    script.write_text(SERVER_SRC)
    port = _free_port()
    proc = _spawn(script, port)
    yield tmp_path, port, proc
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


class _FakeWin:
    """_stop_backends 只用到 _spawned_backends 一个属性，不必造整个窗口。"""

    def __init__(self):
        self._spawned_backends = {}


def test_backend_pids_on_finds_own_listener(tvmod):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(5)
    port = s.getsockname()[1]
    try:
        assert os.getpid() in tvmod.backend_pids_on(port)
    finally:
        s.close()


def test_backend_pids_on_closed_port_is_empty(tvmod):
    assert tvmod.backend_pids_on(_free_port()) == []


def test_is_own_backend_matches_script(tvmod, listener):
    tmp_path, _port, proc = listener
    assert tvmod.is_own_backend(proc.pid, str(tmp_path), "server.py") is True


def test_is_own_backend_rejects_other_script(tvmod, listener):
    """同一个目录、不同入口文件 —— 不能因为路径相近就算自己的。"""
    tmp_path, _port, proc = listener
    assert tvmod.is_own_backend(proc.pid, str(tmp_path), "other.py") is False


def test_is_own_backend_rejects_other_dir(tvmod, listener):
    tmp_path, _port, proc = listener
    assert tvmod.is_own_backend(proc.pid, str(tmp_path / "nope"), "server.py") is False


def test_is_own_backend_dead_pid(tvmod, tmp_path):
    assert tvmod.is_own_backend(999999, str(tmp_path), "server.py") is False


def test_stop_backends_reaps_unregistered(tvmod, listener, monkeypatch):
    """没登记进 _spawned_backends 的后端（= ppid=1 的孤儿）也要能收掉。"""
    tmp_path, port, proc = listener
    monkeypatch.setitem(tvmod.LOCAL_BACKENDS, port, (str(tmp_path), "server.py"))
    win = _FakeWin()
    assert proc.poll() is None

    tvmod.MainWindow._stop_backends(win)

    proc.wait(timeout=8)
    assert proc.poll() is not None
    assert _wait_close(port), "进程死了但端口还在监听"


def test_stop_backends_spares_foreign_listener(tvmod, foreign, monkeypatch):
    """端口被别人的程序占着：宁可留着不回收，也绝不能杀错。"""
    tmp_path, port, proc = foreign
    # 端口登记成「应该是 fnos 的后端」，但占用者是 unrelated.py
    monkeypatch.setitem(tvmod.LOCAL_BACKENDS, port, (str(tmp_path), "server.py"))
    win = _FakeWin()

    tvmod.MainWindow._stop_backends(win)

    time.sleep(0.5)
    assert proc.poll() is None, "误杀了非本后端的进程"
    assert _wait_listen(port, timeout=2.0)


def test_stop_backends_still_reaps_registered(tvmod, monkeypatch, tmp_path):
    """老路径（启动器自己 Popen 的）不能被兜底逻辑改坏。"""
    script = tmp_path / "server.py"
    script.write_text(SERVER_SRC)
    port = _free_port()
    proc = _spawn(script, port)
    monkeypatch.setitem(tvmod.LOCAL_BACKENDS, port, (str(tmp_path), "server.py"))
    win = _FakeWin()
    win._spawned_backends[port] = proc

    tvmod.MainWindow._stop_backends(win)

    proc.wait(timeout=8)
    assert proc.poll() is not None
    assert win._spawned_backends == {}
