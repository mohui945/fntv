# -*- coding: utf-8 -*-
"""大屏 UI 缩放：网页按「逻辑屏高 / 1080」换算。

历史：4K 上网页变小，当时的修法是 zoomFactor = 物理屏高/1080。
2026-12-09 换成显示模式自动识别时发现 Qt 报的是**逻辑**尺寸：这台机器
Xft.dpi=144 → dpr 恒 1.5，1080p 下 geometry.height()=720、4K 下 1440，
而 Chromium 渲染 CSS px 时还会再乘一次 dpr。所以正确倍数是 逻辑高/1080：
1080p→0.667、4K→1.333，物理像素正好等于「1080p 设计稿 × 物理高/1080」。
按老的「物理高/1080 取 0.25 倍数」算，dpr=1.5 时会大 12.5% / 小 6%。

这里钉住换算规则与边界。
"""
import pytest


@pytest.fixture(scope="module")
def L(tvmod):
    return tvmod


@pytest.mark.parametrize("height,expected", [
    (720, 0.667),    # 1080p 屏在 dpr=1.5 下的逻辑高（真机 Xft.dpi=144）
    (1080, 1.0),     # 设计基准：逻辑高正好 1080
    (1440, 1.333),   # 4K 屏在 dpr=1.5 下的逻辑高
    (2160, 2.0),     # dpr=1 的 4K 屏
    (0, 1.0),        # 拿不到屏幕尺寸时保持原样
])
def test_zoom_by_screen_height(L, height, expected):
    assert L.ui_zoom_factor(height) == pytest.approx(expected, abs=0.002)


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
    """边界由公共字号契约统一钳制：0.6 ~ 4.0。"""
    assert L.ui_zoom_factor(10000) == 4.0
    assert L.ui_zoom_factor(2160, "99") == 4.0
    assert L.ui_zoom_factor(100) == 0.6


def test_zoom_applied_on_every_load(L):
    """缩放必须挂在 loadFinished 上：换页/重载后 Qt 不保证还保留 zoomFactor。"""
    src = (L.__file__ and open(L.__file__, encoding="utf-8").read()) or ""
    body = src[src.index("def _app_focus"):]
    assert "_apply_ui_zoom()" in body[:600], "_app_focus 里没有重新应用缩放"
    # 视图刚建好也要设一次，否则首个 loadFinished 之前会先按 1:1 渲染一屏
    assert src.count("self._apply_ui_zoom()") >= 3


import pytest as _pytest_native_mode
_pytest_native_mode.skip("纯原生桌面已移除网页 UI / 内嵌 Web 引擎 / 虚拟键盘", allow_module_level=True)
