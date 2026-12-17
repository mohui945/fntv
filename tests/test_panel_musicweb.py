#!/usr/bin/env python3
# coding: utf-8
"""音乐TV 设置并入面板的接入单测（panel_musicweb + contracts 路由表）。

验证四件事：
1. contracts ROUTES 里六条 /api/music/* 都登记为 session；
2. panel 装载 panel_musicweb part 后 music_web_invoke 挂进了全局；
3. 音乐TV 未部署时 invoke 优雅返回 503（开发机没有
   /usr/local/bin/fnos-tv-music，正好当这个分支的用例）；
4. webconfig.py 真在部署形态时（用仓库内 app/native/music-tv 当部署目录）
   state 能产出带 settings 的完整结构。

跑法：
    python3 tests/test_panel_musicweb.py
    或 pytest tests/test_panel_musicweb.py
"""

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="panel-musicweb-")
    old = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    try:
        import panel
        return panel, tmp, old
    except Exception:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
        raise


panel, _TMP, _OLD = _load_panel()


def test_routes_registered():
    # 注意：panel 在开发机上会优先 import /usr/local/bin/fntv_contracts（装机
    # 副本），所以这里用 importlib 直接加载仓库版 api.py 断言结构；装机副本
    # 是否同步由部署流程保证（见 docs 部署步骤，copy 到 /usr/local/bin/fntv_contracts）。
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "fntv_contracts_repo_api", os.path.join(ROOT, "app", "lib",
                                                "fntv_contracts", "api.py"))
    repo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(repo)
    for path in ("/api/music/state", "/api/music/test", "/api/music/save",
                 "/api/music/settings", "/api/music/cache-clear",
                 "/api/music/restart"):
        assert repo.route_class("GET" if path.endswith("state") else "POST",
                                path) == "session", path


def test_part_loaded_into_panel():
    assert hasattr(panel, "music_web_invoke")
    assert hasattr(panel, "music_web_available")
    assert hasattr(panel, "music_web_root_execute")
    # 原生卡方案：面板单页里有音乐TV 三张卡的元素，不再托管 /music 独立页
    src = open(os.path.join(ROOT, "app", "server", "panel_static.py"),
               encoding="utf-8").read()
    for frag in ("id=\"muServer\"", "id=\"muMode\"", "id=\"muEq\"",
                 "id=\"muCacheBtn\"", "/api/music/state"):
        assert frag in src, frag
    assert "'/music'" not in open(os.path.join(ROOT, "app", "server",
                                               "panel_routes.py"),
                                  encoding="utf-8").read()


def test_undeployed_returns_503():
    # 开发机上 /usr/local/bin/fnos-tv-music 通常真装着，所以把目录指到不存在
    # 的位置并清缓存，走「未部署」分支。part 模块对象从 panel._PARTS 取。
    pmw = panel._PARTS["panel_musicweb"]
    panel.MUSIC_TV_DIR = "/nonexistent/fnos-tv-music"
    pmw.music_web_reset()
    try:
        code, payload = panel.music_web_invoke("state")
        assert code == 503
        assert payload["ok"] is False
        assert "未部署" in payload["error"]
    finally:
        pmw.music_web_reset()


def test_state_with_repo_deploy_shape():
    # 用仓库里的音乐TV 源码目录模拟部署形态，验证复用 webconfig 逻辑层
    src = os.path.join(ROOT, "app", "native", "music-tv")
    if not os.path.isfile(os.path.join(src, "webconfig.py")):
        return
    panel.MUSIC_TV_DIR = src
    panel._PARTS["panel_musicweb"].music_web_reset()
    code, payload = panel.music_web_invoke("state")
    assert code == 200, payload
    assert payload["ok"] is True
    assert "settings" in payload and "cache" in payload
    # webconfig 插的路径用完必须摘干净，不能污染 panel 的 import 空间
    assert src not in sys.path


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print("OK: %d tests passed" % len(fns))
