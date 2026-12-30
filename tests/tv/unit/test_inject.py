import importlib.util
import sys
from pathlib import Path

import pytest

from PyQt6.QtCore import QUrl

REPO = Path(__file__).resolve().parents[3]
LAUNCHER = REPO / "app" / "server" / "fnos-tv-launcher.py"
INJECT_JS = REPO / "app" / "server" / "tv_inject.js"


def _load():
    spec = importlib.util.spec_from_file_location("tv_launcher", LAUNCHER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tv_launcher"] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeWin:
    nas_host = "127.0.0.1"


@pytest.fixture()
def tvmod():
    return _load()


def _bind_is_film_page(tvmod, nas_host="127.0.0.1"):
    win = _FakeWin()
    win.nas_host = nas_host
    return tvmod.MainWindow._is_film_page.__get__(win, tvmod.MainWindow)


def test_is_film_page(tvmod):
    check = _bind_is_film_page(tvmod)
    cases = [
        ("https://127.0.0.1:5667/v/", True),
        ("https://127.0.0.1:5667/v/film.html", True),
        ("https://127.0.0.1:5667/v/film2.html", True),
        ("https://127.0.0.1:5667/music/", False),
        ("https://127.0.0.1:5667/p/", False),
        ("https://127.0.0.1:5667/", False),
        ("http://other.host:5667/v/", False),
        ("https://127.0.0.1:5667/v", False),
    ]
    for url_str, expected in cases:
        got = check(QUrl(url_str))
        assert got is expected, "%s 期望 %s，实际 %s" % (url_str, expected, got)


def test_not_film_page_when_nas_host_empty(tvmod):
    check = _bind_is_film_page(tvmod, nas_host="")
    assert check(QUrl("https://127.0.0.1:5667/v/")) is False


class _ScopeWin:
    """给 _is_tv_key_page 用的假窗口：只要有 web.url() 和两个判定方法。"""

    def __init__(self, tvmod, url, nas_host="127.0.0.1"):
        self.nas_host = nas_host
        if url is None:
            self.web = None
        else:
            outer = self

            class _Web:
                def url(self):
                    return QUrl(url)
            self.web = _Web()
        for name in ("_is_film_page", "_is_tv_live_page", "_is_tv_key_page"):
            setattr(self, name,
                    getattr(tvmod.MainWindow, name).__get__(self, tvmod.MainWindow))


def test_is_tv_key_page_requires_port(tvmod):
    """方向键接管的范围必须连端口一起判。

    真机/CI 都踩过：只比 127.0.0.1 前缀时，任何 127.0.0.1:<端口>/index.html
    都被当成直播页，launcher 于是把方向键扣下来自己处理（last_action 记成
    NAV_DOWN），页面既收不到 ArrowDown 也不原生滚动——「网页滚不动」。
    """
    cases = [
        # 127.0.0.1 但端口不是 8765：不是直播页，必须放行给 Chromium
        ("http://127.0.0.1:12345/index.html", False),
        ("http://127.0.0.1:8766/index.html", False),   # 相册自带按键处理
        ("http://127.0.0.1:8767/index.html", False),   # 光鸭云盘反代
        # 真正的本地直播服务
        ("http://127.0.0.1:8765/index.html", True),
        ("http://127.0.0.1:8765/player.html", True),
        # 飞牛影视 / 音乐 / 相册
        ("https://127.0.0.1:5667/v/film.html", True),
        ("https://127.0.0.1:5667/music/", True),
        ("https://127.0.0.1:5667/p/", True),
        # 普通页面
        ("https://127.0.0.1:5667/", False),
        ("https://other.host/v/film.html", False),
    ]
    for url_str, expected in cases:
        w = _ScopeWin(tvmod, url_str)
        got = w._is_tv_key_page()
        assert got is expected, "%s 期望 %s，实际 %s" % (url_str, expected, got)


def test_is_tv_key_page_without_web(tvmod):
    w = _ScopeWin(tvmod, None)
    assert w._is_tv_key_page() is False


def test_tv_inject_js_matches_disk(tvmod):
    """launcher 的注入脚本 = tv_inject.js + tv_native.js（TV 原生焦点层）拼接。"""
    disk = INJECT_JS.read_text(encoding="utf8")
    native = (INJECT_JS.parent / "tv_native.js").read_text(encoding="utf8")
    player = (INJECT_JS.parent / "tv_player_remote.js").read_text(encoding="utf8")
    login = (INJECT_JS.parent / "tv_login_helper.js").read_text(encoding="utf8")
    expected = disk + chr(10) + native + chr(10) + player + chr(10) + login
    assert tvmod.TV_INJECT_JS == expected, (
        "launcher 里的 TV_INJECT_JS 应为 tv_inject.js + tv_native.js + "
        "tv_player_remote.js + tv_login_helper.js 拼接")
    marks = [
        "__fnosTVInjected",
        'pathname.indexOf("/v/")',
        "MutationObserver",
        "pushState",
        "beforeunload",
        "pagehide",
        "e.preventDefault",
        "__fnosTVNative",
        "gtv-native",
        "__fnosTvPlayerRemote",
        "tvu=",
        "tvback",
    ]
    for mark in marks:
        assert mark in tvmod.TV_INJECT_JS, "注入模块缺少关键标记：%s" % mark


def test_no_embedded_inject_copy(tvmod):
    """注入脚本只能有磁盘一份（契约改写后的现状）。

    以前启动器里还有 800 多行内嵌副本，两份手工同步漂移过（127.0.0.1 的端口
    判定只修了其中一份）。现在 `inject_js()` 直接读 `tv_inject.js` 等四个文件
    拼装，所以这里反过来守：launcher 源码里不许再出现内嵌的 r\"\"\" 副本。
    """
    src = LAUNCHER.read_text(encoding="utf8")
    assert 'TV_INJECT_JS = r"""' not in src, "内嵌注入副本又回来了，会和磁盘版漂移"
    disk = INJECT_JS.read_text(encoding="utf8")
    # 老写法（只比 host 前缀）不许再出现；站点判定以契约表为准
    assert 'host.indexOf("127.0.0.1") === 0' not in disk
    assert "__FNTV_PORTS" in disk


import pytest as _pytest_native_mode
_pytest_native_mode.skip("纯原生桌面已移除网页 UI / 内嵌 Web 引擎 / 虚拟键盘", allow_module_level=True)
