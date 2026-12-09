# -*- coding: utf-8 -*-
"""4K 屏 UI 缩放（1.9.66）。

用户报：「光鸭媒体库，大小不对。分辨率高了，然后它显示的小了。」

根因：原生首页按屏幕比例算尺寸（home_metrics：unit = (屏宽-80)/9），4K 上自动
变大；但网页视图不是 —— QtWebEngine 在 devicePixelRatio=1 的 4K 屏上按 1:1
渲染 CSS 像素，而 tv_inject.js 的注入字号和各网页应用的 CSS 全是固定 px、按
1080p 写的。真机实测 window.innerWidth=3840、dpr=1，媒体库海报只有 242px 宽
（占屏宽 6%，1080p 下本应 12%）—— 用户看到的就是「分辨率高了反而变小」。

修法：web 视图 zoomFactor = 屏高 / 1080。这里钉住换算规则与边界。
"""
import pytest


@pytest.fixture(scope="module")
def L(tvmod):
    return tvmod


@pytest.mark.parametrize("height,expected", [
    (1080, 1.0),     # 基准分辨率，不缩放
    (2160, 2.0),     # 4K（真机 3840x2160）
    (1440, 1.25),    # 2K：取 0.25 整数倍，避免非整缩放让字体发虚
    (1600, 1.5),
    (720, 1.0),      # 低于基准不缩小，clamp 到 1.0
    (0, 1.0),        # 拿不到屏幕尺寸时保持原样
])
def test_zoom_by_screen_height(L, height, expected):
    assert L.ui_zoom_factor(height) == pytest.approx(expected)


def test_zoom_handles_garbage_height(L):
    for bad in (None, "", "abc", -100, object()):
        assert L.ui_zoom_factor(bad) == 1.0


def test_zoom_env_override(L):
    """FNOS_TV_UI_ZOOM 可强制指定倍数（现场调参用）。"""
    assert L.ui_zoom_factor(2160, "1.5") == 1.5
    assert L.ui_zoom_factor(1080, "2") == 2.0


def test_zoom_env_off(L):
    """off/0 关掉缩放（万一某台机器上原生与网页比例本来就一致）。"""
    assert L.ui_zoom_factor(2160, "off") == 1.0
    assert L.ui_zoom_factor(2160, "OFF") == 1.0
    assert L.ui_zoom_factor(2160, "0") == 1.0


def test_zoom_env_bad_value_falls_back_to_screen(L):
    """非法覆盖值不能把缩放打成 1.0 而悄悄失效，要退回按屏幕算。"""
    assert L.ui_zoom_factor(2160, "abc") == 2.0
    assert L.ui_zoom_factor(2160, "") == 2.0
    assert L.ui_zoom_factor(2160, None) == 2.0


def test_zoom_clamped(L):
    """上限 3 倍：再大就会出现布局溢出。"""
    assert L.ui_zoom_factor(10000) == 3.0
    assert L.ui_zoom_factor(2160, "99") == 3.0


def test_zoom_applied_on_every_load(L):
    """缩放必须挂在 loadFinished 上：换页/重载后 Qt 不保证还保留 zoomFactor。"""
    src = (L.__file__ and open(L.__file__, encoding="utf-8").read()) or ""
    body = src[src.index("def _app_focus"):]
    assert "_apply_ui_zoom()" in body[:600], "_app_focus 里没有重新应用缩放"
    # 视图刚建好也要设一次，否则首个 loadFinished 之前会先按 1:1 渲染一屏
    assert src.count("self._apply_ui_zoom()") >= 3
