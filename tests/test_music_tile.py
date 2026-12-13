"""音乐TV 的磁贴必须起客户端，不能打开它的配置页。

真机 laomi 2026-12-08：首页点「音乐TV」，打开的是一整屏「音乐 tv · 设置」
（服务器地址、用户名、密码、音效、外观、维护）——那是 fn-music-tv 的
webconfig（18631），并不是在放音乐。

原因在面板生成候选的逻辑：第三方应用一律按 ui/config 的 protocol+port
拼成网页入口，于是 18631 被当成「音乐TV 的电视入口」。可这个应用自带
target/bin/fn-music-tv-run（它自己的 tv_tile.py 示例就是
`--cmd /usr/local/bin/fn-music-tv-run`），电视端本该起客户端。

这里锁住：候选生成优先认 <包名>-run；老清单里指向配置页端口的条目，
启动时就地改回 native，别把用户的磁贴弄没。
"""
import importlib.util
import json
import os
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_music", PANEL)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)


def _fake_app(tmp_path, pkg="fn-music-tv", port="18631", runner=True):
    base = tmp_path / "apps" / pkg
    (base / "target" / "ui").mkdir(parents=True)
    (base / "target" / "ui" / "config").write_text(json.dumps({
        ".url": {pkg + ".Application": {
            "title": "音乐TV", "icon": "images/icon_{0}.png",
            "protocol": "http", "port": port, "url": "/"}}}), encoding="utf-8")
    (base / "target" / "bin").mkdir(parents=True)
    run = base / "target" / "bin" / (pkg + "-run")
    if runner:
        run.write_text("#!/bin/sh\n", encoding="utf-8")
        run.chmod(0o755)
    return str(base), str(run)


def test_discover_prefers_native_runner(tmp_path, monkeypatch):
    _, run = _fake_app(tmp_path)
    fake_glob = lambda pat, **kw: ([str(tmp_path / "apps" / "fn-music-tv")]
                                   if pat == "/var/apps/*" else [])
    monkeypatch.setattr(panel.glob, "glob", fake_glob)
    monkeypatch.setattr(panel, "BUILTIN_TV_APPS", [])       # 只测第三方那一段
    monkeypatch.setattr(panel, "OWN_APP_NAMES", set())
    monkeypatch.setattr(panel, "TV_APPS_SKIP_PKGS", set())
    monkeypatch.setattr(panel, "_native_tv_runner", lambda pkg: run)
    items = panel.discover_installed_apps()
    names = [i["name"] for i in items]
    assert "音乐TV" in names
    got = [i for i in items if i["name"] == "音乐TV"][0]
    assert got["type"] == "native" and got["cmd"] == run
    assert not any("18631" in str(i.get("url") or "") for i in items)


def test_discover_without_runner_stays_web(tmp_path, monkeypatch):
    _, _ = _fake_app(tmp_path, runner=False)
    monkeypatch.setattr(panel.glob, "glob", lambda pat, **kw: (
        [str(tmp_path / "apps" / "fn-music-tv")] if pat == "/var/apps/*" else []))
    monkeypatch.setattr(panel, "BUILTIN_TV_APPS", [])
    monkeypatch.setattr(panel, "OWN_APP_NAMES", set())
    monkeypatch.setattr(panel, "TV_APPS_SKIP_PKGS", set())
    monkeypatch.setattr(panel, "_native_tv_runner", lambda pkg: "")
    items = panel.discover_installed_apps()
    got = [i for i in items if i["name"] == "音乐TV"][0]
    assert "18631" in got["url"]


def test_fix_migrates_config_page_tile(monkeypatch):
    logs = []
    monkeypatch.setattr(panel, "log", lambda m, *a: logs.append(m))
    monkeypatch.setattr(panel, "_pkg_webconfig_ports", lambda: {18631: "fn-music-tv"})
    monkeypatch.setattr(panel, "_native_tv_runner",
                        lambda pkg: "/var/apps/%s/target/bin/%s-run" % (pkg, pkg))
    apps = [{"name": "音乐TV", "url": "http://{nashost}:18631/",
             "icon": "app_3a7602109e.png", "added_by": "user"},
            {"name": "相册", "url": "http://127.0.0.1:8766/", "icon": "photos.png"}]
    assert panel.fix_webconfig_tiles(apps) == 1
    assert apps[0].get("type") == "native"
    assert apps[0]["cmd"].endswith("fn-music-tv-run")
    assert "url" not in apps[0]
    assert apps[0]["name"] == "音乐TV" and apps[0]["icon"] == "app_3a7602109e.png"
    assert apps[1]["url"] == "http://127.0.0.1:8766/"
    assert any("音乐TV" in m and "改回客户端" in m for m in logs)


def test_fix_ignores_unknown_port(monkeypatch):
    monkeypatch.setattr(panel, "log", lambda *a: None)
    monkeypatch.setattr(panel, "_pkg_webconfig_ports", lambda: {})
    apps = [{"name": "某应用", "url": "http://{nashost}:9999/"}]
    assert panel.fix_webconfig_tiles(apps) == 0
    assert apps[0]["url"] == "http://{nashost}:9999/"


def test_fix_keeps_native_untouched(monkeypatch):
    monkeypatch.setattr(panel, "log", lambda *a: None)
    monkeypatch.setattr(panel, "_pkg_webconfig_ports", lambda: {18631: "fn-music-tv"})
    monkeypatch.setattr(panel, "_native_tv_runner", lambda pkg: "/x/run")
    apps = [{"name": "音乐TV", "type": "native", "cmd": "/x/run", "url": "http://h:18631/"}]
    assert panel.fix_webconfig_tiles(apps) == 0


# 纯原生电视应用（红果TV 这类）没有网页面板，也就不写 target/ui/config。
# 2026-12-08 用户反馈：应用中心装过，面板「添加应用」里翻不到它。
def _fake_native_app(tmp_path, pkg="hongguotv", runner="fn-hongguo-tv-run",
                     display="红果短剧 TV"):
    base = tmp_path / "apps" / pkg
    (base / "target" / "bin").mkdir(parents=True)
    (base / "manifest").write_text(
        "appname               = %s\ndisplay_name          = %s\n" % (pkg, display),
        encoding="utf-8")
    (base / "ICON_256.PNG").write_bytes(b"\x89PNG\r\n\x1a\nx")
    run = base / "target" / "bin" / runner
    run.write_text("#!/bin/sh\n", encoding="utf-8")
    run.chmod(0o755)
    return str(base), str(run)


def test_native_runner_falls_back_to_any_run_in_bin(tmp_path):
    base, run = _fake_native_app(tmp_path)
    assert panel._native_tv_runner("hongguotv", str(tmp_path / "apps")) == run


def test_native_runner_prefers_pkg_name(tmp_path):
    base = tmp_path / "apps" / "fn-music-tv" / "target" / "bin"
    base.mkdir(parents=True)
    for name in ("a-run", "fn-music-tv-run"):
        (base / name).write_text("#!/bin/sh\n")
        (base / name).chmod(0o755)
    assert panel._native_tv_runner("fn-music-tv", str(tmp_path / "apps")).endswith("fn-music-tv-run")


def test_discover_lists_native_app_without_ui_config(tmp_path, monkeypatch):
    _, run = _fake_native_app(tmp_path)
    monkeypatch.setattr(panel.glob, "glob", lambda pat, **kw: (
        [str(tmp_path / "apps" / "hongguotv")] if pat == "/var/apps/*" else []))
    monkeypatch.setattr(panel, "BUILTIN_TV_APPS", [])
    monkeypatch.setattr(panel, "OWN_APP_NAMES", set())
    monkeypatch.setattr(panel, "TV_APPS_SKIP_PKGS", set())
    # 真实布局里 cmd 是 /var/apps/<包>/...，包根由 APP_PKG_ROOT 决定；
    # 单测里把包根指到 tmp，cmd 也跟着指过去即可。
    monkeypatch.setattr(panel, "APP_PKG_ROOT", str(tmp_path / "apps"))
    monkeypatch.setattr(panel, "_native_tv_runner", lambda pkg, base_root="/var/apps": run)
    monkeypatch.setattr(panel, "native_app_icon_source",
                        lambda e: str(tmp_path / "apps" / "hongguotv" / "ICON_256.PNG"))
    items = panel.discover_installed_apps()
    got = [i for i in items if i["cmd"] == run][0]
    assert got["name"] == "红果短剧 TV"
    assert got["type"] == "native"
    assert got["icon_src"].endswith("ICON_256.PNG")


def test_discover_skips_pkg_without_runner_and_ui(tmp_path, monkeypatch):
    base = tmp_path / "apps" / "python310"
    (base / "target" / "bin").mkdir(parents=True)
    (base / "target" / "bin" / "python3").write_text("")
    monkeypatch.setattr(panel.glob, "glob", lambda pat, **kw: (
        [str(base)] if pat == "/var/apps/*" else []))
    monkeypatch.setattr(panel, "BUILTIN_TV_APPS", [])
    monkeypatch.setattr(panel, "OWN_APP_NAMES", set())
    monkeypatch.setattr(panel, "TV_APPS_SKIP_PKGS", set())
    monkeypatch.setattr(panel, "_native_tv_runner", lambda pkg, base_root="/var/apps": "")
    assert panel.discover_installed_apps() == []
