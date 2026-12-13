#!/usr/bin/env python3
# coding: utf-8
"""2.7.83 特权面：特权 helper 改成 root 常驻服务（fntv-privd）。

原来的形状：面板（fnos-desktop 用户）对每个动作 `sudo -n /usr/lib/fntv/
privileged/fntv <verb> <arg>` 一次。sudoers 里逐条列 30 多条 NOPASSWD，看起来
「最小权限」，实际有三处硬伤（对应报告第 1、6 条）：
  * 提权点散在用户会话里：面板用户自己就能调名单上的命令，面板进程被攻破
    等于拿到那张名单；
  * 每次动作 fork 一个 root python，pid/退出码语义还被人拿去做「任务是否在
    跑」的判据（真机踩过「sudo 的 pid 已退出 → 误判任务结束」）；
  * 面板一旦被停掉，sudo 路径还留着，属于典型 fail-open。

现在：
  fntv-privd.service（root 常驻） → /run/fntv-privd/privd.sock
  面板 → socket 发 {verb,args} → 同一份 validate/dispatch 执行 → 回 {rc,out}
  守护进程只认 SO_PEERCRED 里的面板 uid；socket 0600 + 目录 root 0755。
  面板拿不到 socket 就直接失败（fail-closed），不再退回 sudo。
"""

import os
import socket
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER_PATH = os.path.join(ROOT, "app", "privileged", "fntv")
PKG_DIR = os.path.join(ROOT, "app", "packaging")
PANEL_PATH = os.path.join(ROOT, "app", "server", "panel.py")
SETUP = os.path.join(ROOT, "cmd", "privileged_setup.sh")


def _strip_comments(text):
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("#"))


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _helper():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("fntv_privd_test", HELPER_PATH)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- 1. 入口与校验

def test_privd_entry_and_shared_validation():
    src = _read(HELPER_PATH)
    # 单元入口：fntv-privd.service 跑 `fntv privd`
    assert 'argv[1] == "privd"' in src
    assert "def privd_main()" in src
    # 一个校验处：CLI 与守护进程都用 validate_verb/dispatch
    assert "def validate_verb(" in src and "def dispatch(" in src
    assert src.count("def dispatch(") == 1
    # 不再有 shell
    for bad in ("shell=True", "os.system", "eval("):
        assert bad not in src


def test_validation_rules():
    mod = _helper()
    assert mod.validate_verb("", []) != ""
    assert mod.validate_verb("shell", []) != ""
    assert mod.validate_verb("desktop", ["start", "stop"]) != ""
    assert mod.validate_verb("desktop", ["st;art"]) != ""
    assert mod.validate_verb("desktop", ["$(id)"]) != ""
    assert mod.validate_verb("desktop", ["x" * 40]) != ""
    assert mod.validate_verb("desktop", ["start"]) == ""
    assert mod.validate_verb("status", []) == ""


def test_dispatcher_refuses_non_root():
    mod = _helper()
    if os.geteuid() == 0:
        return                      # root 环境里这条不适用（真机装包时才是 root）
    rc, out = mod.dispatch("status", [])
    assert rc == 2 and out == ""     # 拒绝，但不泄漏细节


# ---------------------------------------------------------------- 2. socket 协议

def test_socket_permissions_and_peer_check():
    src = _read(HELPER_PATH)
    assert "SO_PEERCRED" in src
    assert "os.chmod(PRIVD_SOCK, 0o600)" in src
    assert "os.chown(PRIVD_SOCK, panel_uid" in src
    assert "if uid != panel_uid:" in src
    # socket 目录由 systemd 建（root），进程只负责 socket 本身
    unit = _read(os.path.join(PKG_DIR, "fntv-privd.service"))
    assert "RuntimeDirectory=fntv-privd" in unit
    assert "RuntimeDirectoryMode=0755" in unit


def test_reply_framing_is_json_line():
    mod = _helper()
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        mod._reply(a, 0, "hello")
        line = b.makefile("rb").readline()
        assert line.endswith(b"\n")
        reply = __import__("json").loads(line.decode("utf-8"))
        assert reply == {"rc": 0, "out": "hello"}
    finally:
        a.close()
        b.close()


def test_peer_uid_is_checked():
    """对端 uid 不是面板用户时，连接直接拿到 rc=2，不执行任何动词。"""
    mod = _helper()
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    sem = __import__("threading").BoundedSemaphore(2)
    sem.acquire()

    class FakeSem(object):
        def release(self):
            pass

    import threading
    t = threading.Thread(target=mod._serve_conn, args=(b, 12345, sem), daemon=True)
    t.start()
    try:
        line = a.makefile("rb").readline()
        assert b"rc" in line
        assert b"2" in line
    finally:
        a.close()
        b.close()
        t.join(3)


def test_client_fails_closed_without_daemon(tmp_path):
    mod = _helper()
    mod.PRIVD_SOCK = str(tmp_path / "nope.sock")
    rc, out = mod.privd_call("status", [])
    assert rc == 127
    assert "特权服务不可用" in out


# ---------------------------------------------------------------- 3. 面板侧

def test_panel_no_longer_sudos_helper():
    src = _read(PANEL_PATH)
    helper_fn = src[src.index("def helper(*args, timeout=60):"):]
    helper_fn = helper_fn[:helper_fn.index("\ndef helper_json")]
    assert "privd_call" in helper_fn
    assert '"sudo"' not in helper_fn and "'sudo'" not in helper_fn
    # 加载的是 helper 源码本身（动词表/校验/协议只有一份）
    assert "spec_from_file_location(\"fntv_privd_client\", HELPER)" in src
    bg = src[src.index("def _spawn_priv_task"):]
    bg = bg[:bg.index("\ndef desktop_action_async")]
    assert '"sudo", "-n", HELPER' not in bg
    assert "cmd = [HELPER] + list(helper_args)" in bg


def test_uninstall_stops_privd():
    src = _read(PANEL_PATH)
    units = src[src.index("PRIV_UNITS = ["):]
    units = units[:units.index("]")]
    assert "fntv-privd.service" in units


# ---------------------------------------------------------------- 4. 安装与加固

def test_privd_unit_is_installer_managed():
    unit = _read(os.path.join(PKG_DIR, "fntv-privd.service"))
    body = _strip_comments(unit)
    assert "fntv privd" in body
    assert "Restart=on-failure" in body
    # 不能藏 /home（user-files 要写桌面用户 ~/.cache），也不能开 NoNewPrivileges
    assert "ProtectHome=yes" not in body
    assert "NoNewPrivileges=yes" not in body
    assert "ReadWritePaths=" in unit and "/var/lib/fnos-tv" in unit

    setup = _read(SETUP)
    assert "fntv-privd.service" in setup
    assert "systemctl enable fntv-privd.service" in setup
    assert "systemctl restart fntv-privd.service" in setup
    assert "ALL=(root) NOPASSWD" not in setup


def test_helper_conf_points_at_panel():
    """守护进程认面板 uid 的依据是 fntv.conf 里的 PANEL，安装器必须写对。"""
    setup = _read(SETUP)
    assert "PANEL=${PANEL}" in setup
