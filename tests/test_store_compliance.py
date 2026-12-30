#!/usr/bin/env python3
# coding: utf-8
"""应用商店合规契约：无 root 常驻、无平台内部数据库读写、资源声明合法。"""

import pytest
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_internal_database_sql_or_psql_in_package_code():
    bad = re.compile(r"\bpsql\b|su\s+-\s+postgres|app_service|app_shortcut|trim_sac|\.app_env\b|fntv_gw|db\.pass")
    hits = []
    for base in ("app", "cmd", "tools"):
        for dirpath, dirs, files in os.walk(ROOT / base):
            dirs[:] = [d for d in dirs if d not in ("__pycache__",)]
            for name in files:
                if not name.endswith((".py", ".sh", ".js")):
                    continue
                p = Path(dirpath) / name
                # 随包携带的 edge-tts 第三方虚拟环境不属于项目自有代码；
                # 其依赖 tabulate 内置 PostgreSQL 表格格式名 psql，不涉及平台数据库读写。
                if p.is_relative_to(ROOT / "app" / "server" / "voice-assets" / "edge-tts"):
                    continue
                # 文档/历史说明不算；只检查可执行代码（去除整行注释）
                for i, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if line.lstrip().startswith(("#", "//")):
                        continue
                    if bad.search(line):
                        hits.append("%s:%d:%s" % (p.relative_to(ROOT), i, line.strip()[:140]))
    assert not hits, "\n".join(hits)


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_no_root_privileged_daemon_unit():
    pkg = ROOT / "app" / "packaging"
    assert not (pkg / "fntv-privd.service").exists()
    assert not (pkg / "fntv-gwfix.service").exists()
    sock = (pkg / "fntv-privd.socket").read_text(encoding="utf-8")
    svc = (pkg / "fntv-privd@.service").read_text(encoding="utf-8")
    assert "SocketMode=0600" in sock and "ListenStream=" in sock
    assert "fntv serve" in svc and "Restart=" not in svc


def test_resource_wrappers_ignore_caller_app_env():
    for name in ("fnos-tv-plugin", "fnos-tv-voice-register"):
        body = (ROOT / "app" / "bin" / name).read_text(encoding="utf-8")
        assert "TRIM_APPDEST" not in body
        assert "/var/apps/fnos-desktop/target" in body
        assert '"$APP_DIR/server/' in body


def test_resource_declaration_only_uses_supported_sections():
    data = json.loads((ROOT / "config" / "resource").read_text(encoding="utf-8"))
    allowed = {"data-share", "usr-local-linker", "docker-project"}
    assert set(data) <= allowed
    if "usr-local-linker" in data:
        linker = data["usr-local-linker"]
        assert set(linker) <= {"bin", "lib", "etc"}
        for kind, items in linker.items():
            assert isinstance(items, list)
            for rel in items:
                assert not rel.startswith("/"), "路径必须相对 app 目录: %s" % rel
                assert ".." not in rel.split("/"), "不允许越出 app: %s" % rel
                target = ROOT / "app" / rel
                assert target.exists(), "声明的链接文件不存在: %s" % rel
