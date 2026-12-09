"""返回键不许把用户丢出应用：相册返回落到飞牛 web UI 的回归测试。

真机 2026-12-08：桌面打开「相册」，按返回，屏幕直接变成飞牛的网页桌面。
两个原因叠在一起：

1. 相册页只挂了 window.__albumBack，而启动器的返回探针（BACK_PROBE_JS）
   问的是 window.__fnosTvBack / window.__fnosTvRoot，名字对不上，探针永远
   问不到人，返回键落到「照网页历史 back()」那条兜底上。
2. 相册登录会走一遍 NAS 登录页再跳回来，Chromium 历史里留着 NAS web UI
   （另一个端口）。照 canGoBack() 直接 back()，就退到那个页面去了。

所以两头都钉：页面要声明钩子，启动器也不许跨出应用边界。
"""
import importlib.util
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")
ALBUM_JS = os.path.join(ROOT, "app", "www", "album", "static", "js", "app.js")

sys.path.insert(0, os.path.join(ROOT, "app", "server"))
_spec = importlib.util.spec_from_file_location("launcher_back_scope", SRC)
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


# ---------------------------------------------------------------- 来源判定

def test_same_origin_inside_app():
    assert launcher.same_app_origin(
        "http://127.0.0.1:8766/", "http://127.0.0.1:8766/detail?id=3")
    assert launcher.same_app_origin(
        "http://127.0.0.1:8766/album", "http://127.0.0.1:8766/")


def test_nas_web_ui_is_another_app():
    """相册（8766）退到飞牛网页桌面（5666）是跨应用，必须拦住。"""
    assert not launcher.same_app_origin(
        "http://127.0.0.1:8766/", "http://127.0.0.1:5666/")
    # 同一台 NAS 的不同第三方应用端口同样不许互相串
    assert not launcher.same_app_origin(
        "http://192.168.1.9:18600/", "http://192.168.1.9:5666/")


def test_scheme_and_host_matter():
    assert not launcher.same_app_origin(
        "https://nas.local:5666/", "http://nas.local:5666/")
    assert not launcher.same_app_origin(
        "http://127.0.0.1:8766/", "http://nas.local:8766/")


def test_default_ports_normalized():
    assert launcher.same_app_origin("http://a.test/x", "http://a.test:80/y")
    assert launcher.same_app_origin("https://a.test/x", "https://a.test:443/y")


def test_bad_urls_are_not_back_targets():
    assert not launcher.same_app_origin("", "http://127.0.0.1:5666/")
    assert not launcher.same_app_origin("http://127.0.0.1:8766/", "")
    assert not launcher.same_app_origin("about:blank", "about:blank")


# ---------------------------------------------------------------- 页面契约

def test_album_speaks_launcher_probe_names():
    """相册必须用启动器认的名字声明返回钩子和「我是首页」。"""
    body = open(ALBUM_JS, encoding="utf-8").read()
    assert "window.__fnosTvBack" in body, "启动器问不到相册的返回钩子"
    assert re.search(r"window\.__fnosTvRoot\s*=\s*true", body), \
        "相册没声明自己是首页，返回键只能去退历史"


def test_album_back_still_closes_viewer_first():
    """大图还开着时，返回只关大图，不许直接回桌面。"""
    body = open(ALBUM_JS, encoding="utf-8").read()
    start = body.index("window.__albumBack = function")
    end = body.index("};", start)
    fn = body[start:end]
    assert "if (inViewer) { closeViewer(); return true; }" in fn


def test_index_html_bumps_asset_version():
    """改了 app.js 就要换缓存戳，否则电视上还在跑旧脚本。"""
    html = open(os.path.join(os.path.dirname(ALBUM_JS), "..", "index.html"),
                encoding="utf-8").read()
    m = re.search(r"/js/app\.js\?v=(\d+)", html)
    assert m and int(m.group(1)) >= 9
