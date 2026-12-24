#!/usr/bin/env python3
# coding: utf-8
"""2.7.140 特权面：systemd socket 按需激活，不再有 root 常驻守护。

  fntv-privd.socket（systemd 持有监听，0600，属主=面板用户）
    → 每个连接拉起短命 fntv-privd@.service（fntv serve）
    → SO_PEERCRED 复核 uid → 一个固定动词 → 返回后退出
面板经 unix socket 发 {verb,args}，拿不到 socket 就 fail-closed，不退回 sudo。
"""

import pytest

pytest.skip('历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写', allow_module_level=True)
import importlib.machinery
import importlib.util
import json
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER_PATH = os.path.join(ROOT, "app", "privileged", "fntv")
PKG_DIR = os.path.join(ROOT, "app", "packaging")
SETUP = os.path.join(ROOT, "cmd", "privileged_setup.sh")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _helper():
    loader = importlib.machinery.SourceFileLoader("fntv_privd_test", HELPER_PATH)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_socket_activated_entry_and_shared_validation():
    mod = _helper()
    assert callable(mod.panel_identity), "面板身份解析函数必须在（2.7.141 曾误删导致 NameError）"
    try:
        mod.panel_identity({})
        raise AssertionError("缺少 PANEL_USER 必须拒绝")
    except mod.UsageError:
        pass
    src = _read(HELPER_PATH)
    assert "def serve_stdio()" in src
    assert "def privd_main()" not in src, "不再有常驻守护主循环"
    assert 'argv[1] in ("serve", "serve-conn")' in src
    assert "def validate_verb(" in src and src.count("def dispatch(") == 1
    for bad in ("shell=True", "os.system", "eval("):
        assert bad not in src
    assert "sys.stdout.write" not in src


def test_validation_rules_and_gateway_verbs_removed():
    mod = _helper()
    assert mod.validate_verb("shell", []) != ""
    assert mod.validate_verb("desktop", ["start", "stop"]) != ""
    assert mod.validate_verb("desktop", ["st;art"]) != ""
    assert mod.validate_verb("status", []) == ""
    assert mod.validate_verb("rekick", []) != ""
    assert mod.validate_verb("gateway-restart", []) != ""


def test_dispatcher_refuses_non_root():
    mod = _helper()
    if os.geteuid() == 0:
        return
    rc, out = mod.dispatch("status", [])
    assert rc == 2 and out == ""


def test_socket_and_service_units():
    sock = _read(os.path.join(PKG_DIR, "fntv-privd.socket"))
    assert "ListenStream=/run/fntv-privd/privd.sock" in sock
    assert "SocketMode=0600" in sock
    assert "RuntimeDirectory=fntv-privd" in sock
    assert "RuntimeDirectoryMode=0755" in sock
    assert "SocketUser=@@PANEL_USER@@" in sock
    unit = _read(os.path.join(PKG_DIR, "fntv-privd@.service"))
    body = "\n".join(ln for ln in unit.splitlines()
                      if not ln.lstrip().startswith("#"))
    assert "fntv serve" in body
    assert "StandardInput=socket" in body
    # 不常驻：没有 Restart，也不做 daemon
    assert "Restart=" not in body and "Type=forking" not in body
    assert "ProtectHome=yes" not in body
    assert "NoNewPrivileges=yes" not in body
    assert "ReadWritePaths=" in unit and "/var/lib/fnos-tv" in unit


def test_reply_framing_is_json_line():
    mod = _helper()
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        mod._reply(a, 0, "hello")
        line = b.makefile("rb").readline()
        assert line.endswith(b"\n")
        assert json.loads(line.decode("utf-8")) == {"rc": 0, "out": "hello"}
    finally:
        a.close()
        b.close()


def test_client_fails_closed_without_socket(tmp_path):
    mod = _helper()
    mod.PRIVD_SOCK = str(tmp_path / "nope.sock")
    rc, out = mod.privd_call("status", [])
    assert rc == 127 and "特权服务不可用" in out


def test_panel_uses_socket_client_only():
    src = _read(os.path.join(ROOT, "app", "server", "panel.py"))
    fn = src[src.index("def helper(*args, timeout=60):"):]
    fn = fn[:fn.index("\ndef helper_json")]
    assert "privd_call" in fn
    assert '"sudo"' not in fn and "'sudo'" not in fn


def test_installer_manages_socket_not_daemon():
    setup = _read(SETUP)
    assert "fntv-privd.socket" in setup
    assert "fntv-privd@.service" in setup
    assert "systemctl enable fntv-privd.socket" in setup
    assert "systemctl restart fntv-privd.service" not in setup
    assert "fntv-gwfix.service" not in setup.split("systemctl daemon-reload")[0].split("rm -f")[0]
    assert "ALL=(root) NOPASSWD" not in setup
    units = _read(os.path.join(ROOT, "app", "server", "panel.py"))
    units = units[units.index("PRIV_UNITS = ["):]
    units = units[:units.index("]")]
    assert "fntv-privd.socket" in units and "fntv-privd@.service" in units


def test_helper_conf_points_at_panel():
    setup = _read(SETUP)
    assert "PANEL=${PANEL}" in setup
    assert "PANEL_USER=${PANEL_USER}" in setup
    assert 'SRC_UNITS}/fnos-desktop-panel.service' in setup
    assert "s/^User=//p" in setup


def test_panel_identity_comes_from_config_not_file_owner():
    mod = _helper()
    me = __import__("pwd").getpwuid(os.geteuid()).pw_name
    if os.geteuid() == 0:
        return
    try:
        mod.panel_identity({"PANEL": "/bin/true"})
        raise AssertionError("没有 PANEL_USER 时必须拒绝")
    except mod.UsageError:
        pass
    uid, gid, name = mod.panel_identity({"PANEL_USER": me})
    assert uid == os.geteuid() and name == me
    if me != "root":
        try:
            mod.panel_identity({"PANEL_USER": "root"})
            raise AssertionError("PANEL_USER=root 必须拒绝")
        except mod.UsageError:
            pass
