"""纯原生启动门控：启动过程不 import QtWebEngine，也不创建 Web 引擎对象。"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def _src():
    with open(LAUNCHER, encoding="utf-8") as fh:
        return fh.read()


def test_launcher_has_no_webengine_imports_or_scheme():
    src = _src()
    tree = ast.parse(src)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert not any("QtWebEngine" in n for n in imported)
    for bad in ("QWebEngineProfile(", "QWebEnginePage(", "QWebEngineView(",
                "register_scheme(", "fnosnative://", "win.web.", ".loadFinished"):
        assert bad not in src, bad


def test_launcher_import_and_window_startup_no_webengine_modules(tmp_path):
    """离屏启动主窗口，断言整个启动路径没有加载任何 QtWebEngine 模块。"""
    script = r"""
import importlib.util, json, os, sys
p = sys.argv[1]
spec = importlib.util.spec_from_file_location("launcher_native_under_test", p)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
app = m.QApplication([])
w = m.MainWindow({"apps": []}, "http://127.0.0.1:5666")
w._init_web_engine()
bad = sorted(k for k in sys.modules if "WebEngine" in k or "webengine" in k.lower())
print(json.dumps({
    "bad": bad,
    "page": w.page_name(),
    "profile": w.profile,
    "page_obj": w.page,
    "web": w.web,
}, ensure_ascii=False))
"""
    env = dict(os.environ)
    env.update({
        "QT_QPA_PLATFORM": "offscreen",
        "HOME": str(tmp_path / "home"),
        "XDG_RUNTIME_DIR": str(tmp_path / "run"),
        "FNOS_TV_TEST": "0",
    })
    os.makedirs(env["HOME"], exist_ok=True)
    os.makedirs(env["XDG_RUNTIME_DIR"], mode=0o700, exist_ok=True)
    os.chmod(env["XDG_RUNTIME_DIR"], 0o700)
    proc = subprocess.run([sys.executable, "-c", script, LAUNCHER],
                          capture_output=True, text=True, timeout=25, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    line = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")][-1]
    out = json.loads(line)
    assert out["bad"] == []
    assert out["page"] == "home"
    assert out["profile"] is None and out["page_obj"] is None and out["web"] is None
