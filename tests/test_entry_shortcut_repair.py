#!/usr/bin/env python3
# coding: utf-8
"""入口修复：统一网关 socket 式（/app/fnos-desktop/ + app.sock）回归。

2.7.126 之前的「裸端口 + url/iframe」方向已证实无效：飞牛 App 的 Web UI
本地代理会对独立端口入口按「应用子名 + FN Connect 基础域名」拼虚拟主机，
本机没有基础域名时拼出 fnos-desktop.，报 Failed host lookup。这里锁住
2.7.127 的统一网关式入口、app.sock 双栈监听、以及 app_shortcut 自愈。
"""
from __future__ import annotations

import json
import os
import socket
import stat
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))
import panel  # noqa: E402


def _appcenter_sqls():
    return [sql for db, sql in panel.GATEWAY_ENTRY_SQL if db == "appcenter"]


def test_gateway_entry_sql_repairs_app_shortcut_service_id():
    sqls = _appcenter_sqls()
    assert any("UPDATE app_shortcut" in s for s in sqls)
    repair = next(s for s in sqls if "UPDATE app_shortcut" in s)
    assert "service_id = a.id" in repair
    assert "FROM app_service a" in repair
    assert "a.service_name='fnos-desktop.Application'" in repair
    assert "s.app_id = a.app_id" in repair
    assert "IS DISTINCT FROM" in repair


def test_entry_diag_reads_back_shortcut_match():
    app_sql = dict(panel.ENTRY_READ_SQL)["appcenter"]
    assert "app_shortcut" in app_sql
    assert "shortcut=" in app_sql


def test_gateway_fix_script_repairs_shortcut():
    src = (ROOT / "cmd" / "gateway_fix.sh").read_text(encoding="utf-8")
    assert "UPDATE app_shortcut s SET" in src
    assert "service_id = a.id" in src
    assert "FROM app_service a" in src
    assert "a.service_name = 'fnos-desktop.Application'" in src


def test_db_setup_grants_shortcut_columns():
    src = (ROOT / "cmd" / "db_setup.sh").read_text(encoding="utf-8")
    assert "ON TABLE app_shortcut TO fntv_gw" in src
    assert "SELECT (id, app_id, service_id, type)" in src
    assert "UPDATE (service_id)" in src


def test_ui_config_declares_gateway_iframe_entry():
    """网关式入口：type=iframe + 同源 /app/fnos-desktop/ + app.sock。"""
    cfg = json.loads((ROOT / "app" / "ui" / "config").read_text(encoding="utf-8"))
    entry = cfg[".url"]["fnos-desktop.Application"]
    assert entry["type"] == "iframe"
    assert entry["protocol"] == ""
    assert entry["url"] == "/app/fnos-desktop/"
    assert entry["gatewaySocket"] == "app.sock"
    assert entry["gatewayPrefix"] == "/app/fnos-desktop"
    assert "port" not in entry


def test_gateway_entry_sql_writes_gateway_fields():
    app_sqls = [sql for db, sql in panel.GATEWAY_ENTRY_SQL if db == "appcenter"]
    update = next(s for s in app_sqls if "UPDATE app_service" in s)
    assert "type='iframe'" in update
    assert "url='://${host}/app/fnos-desktop/'" in update
    assert "default_url='://${host}/app/fnos-desktop/'" in update
    assert "gateway_socket='/var/apps/fnos-desktop/target/app.sock'" in update
    assert "gateway_prefix='/app/fnos-desktop'" in update
    sac = dict(panel.GATEWAY_ENTRY_SQL)["trim_sac"]
    assert "open_type='iframe'" in sac
    assert "gateway_socket='/var/apps/fnos-desktop/target/app.sock'" in sac
    assert "gateway_prefix='/app/fnos-desktop'" in sac
    assert '"path":"/app/fnos-desktop/"' in sac
    assert "open_type" in dict(panel.ENTRY_READ_SQL)["trim_sac"]
    assert "coalesce(type" in dict(panel.ENTRY_READ_SQL)["appcenter"]


def test_gateway_fix_and_db_setup_cover_gateway_entry():
    gw = (ROOT / "cmd" / "gateway_fix.sh").read_text(encoding="utf-8")
    assert "type = 'iframe'" in gw
    assert "open_type = 'iframe'" in gw
    assert "://\\${host}/app/fnos-desktop/" in gw
    assert "/app/fnos-desktop/" in gw
    assert "/var/apps/fnos-desktop/target/app.sock" in gw
    main = (ROOT / "cmd" / "main").read_text(encoding="utf-8")
    assert "ensure_gateway_entry" in main
    assert "type = 'iframe'" in main
    assert "/var/apps/fnos-desktop/target/app.sock" in main
    db = (ROOT / "cmd" / "db_setup.sh").read_text(encoding="utf-8")
    assert "service_name, type, url" in db
    assert "UPDATE (type, url" in db
    assert "service_name, open_type, state" in db
    assert "UPDATE (open_type, state" in db


def test_panel_unit_injects_gateway_socket_and_prefix():
    unit = (ROOT / "app" / "packaging" / "fnos-desktop-panel.service").read_text(
        encoding="utf-8")
    assert "Environment=FNOS_TV_PATH_PREFIX=/app/fnos-desktop" in unit
    assert "Environment=FNOS_TV_UNIX_SOCKET=@@DEST@@/app.sock" in unit
    rw = next(line for line in unit.splitlines() if line.startswith("ReadWritePaths="))
    assert "@@DEST@@" in rw


def test_cmd_serve_starts_gateway_socket():
    src = (ROOT / "app" / "server" / "panel_routes.py").read_text(encoding="utf-8")
    assert "_serve_gateway_socket()" in src
    assert "FNOS_TV_UNIX_SOCKET" in src


def test_gateway_socket_serves_prefixed_login(monkeypatch):
    """经 app.sock 进来的 /app/fnos-desktop/login 必须剥前缀并带回挂载前缀。"""
    tmp = tempfile.mkdtemp(prefix="fntv-gw-")
    path = os.path.join(tmp, "app.sock")
    monkeypatch.setenv("FNOS_TV_PATH_PREFIX", "/app/fnos-desktop")
    panel._serve_gateway_socket(path)
    for _ in range(50):
        if os.path.exists(path):
            break
        time.sleep(0.1)
    assert os.path.exists(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(path)
    try:
        s.sendall(b"GET /app/fnos-desktop/login HTTP/1.1\r\n"
                  b"Host: 100.66.1.13\r\nConnection: close\r\n\r\n")
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
    finally:
        s.close()
    assert b"200 OK" in data
    assert b'action="/app/fnos-desktop/login"' in data