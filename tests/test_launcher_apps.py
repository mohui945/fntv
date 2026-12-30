#!/usr/bin/env python3
# coding: utf-8
"""启动器应用可用性与原生启动命令校验模块测试。"""

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
LIB = os.path.join(ROOT, "app", "lib")
for p in (SERVER, LIB):
    if p not in sys.path:
        sys.path.insert(0, p)

import fnos_tv_launcher_apps as apps


def test_apps_module_has_no_launcher_global_dependency():
    src = open(os.path.join(SERVER, "fnos_tv_launcher_apps.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    imports = "\n".join(line for line in src.splitlines()
                         if line.startswith(("import ", "from ")))
    assert "fnos-tv-launcher.py" not in imports
    top_imports = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            top_imports.append(node.module or "")
    allowed = {"glob", "json", "os", "re", "shlex", "subprocess", "time",
               "urllib.parse", "fntv_contracts"}
    assert set(top_imports) <= allowed, top_imports


def test_launcher_imports_apps_instead_of_redefining():
    src = open(os.path.join(SERVER, "fnos-tv-launcher.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    top_defs = {n.name for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    for name in ("nas_app_installed", "port_installed", "app_available",
                 "filter_available", "_native_path_ok", "_native_argv"):
        assert name not in top_defs, name
    assert "from fnos_tv_launcher_apps import (" in src
    assert "_native_argv, filter_available" in src


def test_nas_app_installed_uses_injected_dirs(tmp_path):
    pkg = "trim.photos"
    root = tmp_path / "root"
    (root / pkg).mkdir(parents=True)
    assert apps.nas_app_installed(pkg, check_dirs=(str(root),)) is True
    assert apps.nas_app_installed("trim.media", check_dirs=(str(root),)) is False


def test_port_installed_reads_ui_config_and_caches(tmp_path):
    cfg = tmp_path / "ui" / "config"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('{".url": {"app": {"port": 18888}}}', encoding="utf-8")
    cache = {}
    glob_pat = str(tmp_path / "ui" / "config")
    assert apps.port_installed(18888, owners=cache, config_glob=glob_pat) is True
    assert 18888 in cache
    # 缓存命中：配置被删掉也仍返回上次结果
    cfg.unlink()
    assert apps.port_installed(18888, owners=cache, config_glob=glob_pat) is True
    # 失效后重新扫描，配置已删 => False
    cache[18888] = (True, -1e9)
    assert apps.port_installed(18888, owners=cache, config_glob=glob_pat) is False
    assert apps.port_installed(0, owners={}, config_glob=glob_pat) is False


def test_app_available_uses_injected_dependencies():
    seen = []

    def installed(pkg):
        seen.append(pkg)
        return pkg == "guangyapan-tv"

    deps = {8767: "guangyapan-tv"}
    assert apps.app_available("http://127.0.0.1:8767/", local_proxy_deps=deps,
                              nas_check=installed) is True
    assert apps.app_available("http://localhost:8767/", local_proxy_deps=deps,
                              nas_check=installed) is True
    assert seen == ["guangyapan-tv", "guangyapan-tv"]
    # 8766 相册不依赖 NAS 相册包，恒可用
    assert apps.app_available("http://127.0.0.1:8766/", local_proxy_deps=deps,
                              nas_check=lambda pkg: False) is True
    assert apps.app_available("{nas}/p/album", nas_check=lambda pkg: pkg == "trim.photos") is True
    assert apps.app_available("{nas}/v/", nas_check=lambda pkg: False) is False
    assert apps.app_available("http://{nashost}:123/p", port_check=lambda port: port == 123) is True
    assert apps.app_available("http://{nashost}:456/p", port_check=lambda port: False) is False
    assert apps.app_available("https://example.com/x", nas_check=lambda pkg: False) is True


def test_filter_available_filters_and_dedupes_by_type():
    items = [
        {"name": "相册", "url": "http://127.0.0.1:8766/"},
        {"name": "相册重复", "url": "http://127.0.0.1:8766/", "icon": "album.png"},
        {"name": "未安装", "url": "http://127.0.0.1:8767/"},
        {"name": "直播", "type": "native", "cmd": "/usr/local/bin/a"},
        {"name": "直播", "type": "native", "cmd": "/usr/local/bin/b"},
        {"name": "插件A", "type": "plugin", "plugin": "a"},
        {"name": "插件A重复", "type": "plugin", "plugin": "a"},
        {"name": "插件B", "type": "plugin", "plugin": "b"},
        "bad",
    ]
    out = apps.filter_available(
        items, available_fn=lambda url: "8767" not in str(url))
    names = [x["name"] for x in out]
    # 纯原生模式：旧网页条目（相册 URL 等）一律不进桌面清单
    assert names == ["直播", "插件A", "插件B"]
    assert out[0]["cmd"] == "/usr/local/bin/a"


def test_native_path_rules_are_explicit_and_strict():
    assert apps._native_path_ok("/usr/local/bin/tool") is True
    assert apps._native_path_ok("/var/apps/foo/target/tool") is True
    assert apps._native_path_ok("/vol1/@appcenter/foo/tool") is True
    assert apps._native_path_ok("/tmp/tool") is False
    assert apps._native_path_ok("/usr/local/bin/../tmp/tool") is False
    assert apps._native_path_ok("/opt/tool", roots=("/opt/",)) is True


def test_native_argv_rejects_shell_and_traversal():
    assert apps._native_argv("/usr/local/bin/fnos-tv-live-native --fullscreen") == [
        "/usr/local/bin/fnos-tv-live-native", "--fullscreen"]
    assert apps._native_argv("") is None
    assert apps._native_argv("relative/tool") is None
    assert apps._native_argv("/usr/local/bin/tool;rm -rf /") is None
    assert apps._native_argv("/usr/local/bin/tool $(id)") is None
    assert apps._native_argv("/usr/local/bin/../tmp/tool") is None
    assert apps._native_argv("/tmp/tool") is None
    assert apps._native_argv("/usr/local/bin/tool " + " ".join(["a"] * 32)) is None
    assert apps._native_argv("/opt/tool -x", path_ok=lambda p: p.startswith("/opt/")) == [
        "/opt/tool", "-x"]


def test_tv_status_native_app_is_not_reported_as_home():
    class P:
        def page_name(self):
            return "home"
        _native_proc = object()
        _current_app_name = "音乐TV"
        _native_title = "算你狠 - 陈小春"
    st = apps.tv_status_snapshot(P())
    assert st == {"mode": "app", "page": "native", "app": "音乐TV",
                  "content": "算你狠 - 陈小春", "playing": True}

    class Home:
        def page_name(self):
            return "home"
        _native_proc = None
    assert apps.tv_status_snapshot(Home()) == {
        "mode": "home", "page": "home", "app": "", "content": "", "playing": False}


def test_tv_status_tick_keeps_voice_track_when_window_title_is_app_name(monkeypatch):
    class W:
        _native_proc = object()
        _current_app_name = "音乐TV"
        _native_title = "算你狠 - 陈小春"
    monkeypatch.setattr(apps, "_active_window_title", lambda w: "音乐tv")
    apps.tv_status_tick(W())
    assert W._native_title == "算你狠 - 陈小春"
    st = apps.tv_status_snapshot(W())
    assert st["app"] == "音乐TV" and st["content"] == "算你狠 - 陈小春"
    # 普通原生应用的真实窗口标题仍会覆盖
    class W2(W):
        _current_app_name = "影视TV"
        _native_title = ""
    monkeypatch.setattr(apps, "_active_window_title", lambda w: "流浪地球 - mpv")
    w2 = W2()
    apps.tv_status_tick(w2)
    assert w2._native_title == "流浪地球"


def test_native_display_name_and_music_voice_title():
    assert apps.native_display_name("语音启动",
                                    "/usr/local/bin/fnos-tv-voice-music.py --query x") == "音乐TV"
    assert apps.native_display_name("音乐TV", "/usr/local/bin/fn-music-tv") == "音乐TV"
    assert apps.native_display_name("影视TV", "/usr/local/bin/fnos-tv-media-run") == "影视TV"
    assert apps.clean_media_title("音乐tv", "音乐TV") == ""
    assert apps.parse_music_voice_title(
        "[music-voice] 算你狠 - 陈小春 (scanned 7540)\n") == "算你狠 - 陈小春"
    assert apps.parse_music_voice_title("other\n") == ""


def test_deployment_chain_lists_apps_module():
    panel = open(os.path.join(SERVER, "panel.py"), encoding="utf-8").read()
    display = open(os.path.join(SERVER, "panel_display.py"), encoding="utf-8").read()
    build = open(os.path.join(ROOT, "tools", "build_fpk.sh"), encoding="utf-8").read()
    release = open(os.path.join(ROOT, "tools", "release_check.sh"), encoding="utf-8").read()
    docs = open(os.path.join(ROOT, "docs", "panel-modules.md"), encoding="utf-8").read()
    assert 'TV_LAUNCHER_APPS = "/usr/local/bin/fnos_tv_launcher_apps.py"' in panel
    assert "TV_LAUNCHER_APPS" in panel.split("SHIP_PATHS = [", 1)[1].split("]", 1)[0]
    assert ('"fnos_tv_launcher_apps.py", "TV_LAUNCHER_APPS"' in display)
    assert "app/server/fnos_tv_launcher_apps.py" in build
    assert '"server/fnos_tv_launcher_apps.py"' in build
    assert "app/server/fnos_tv_launcher_apps.py" in release
    assert "启动器第五刀" in docs
