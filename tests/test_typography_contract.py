# -*- coding: utf-8 -*-
"""公共字号契约：全系统共用一套角色字号与屏高缩放。

守三件事：
1. 角色/缩放/CSS 变量/注入载荷由 typography.py 唯一定义；
2. 主题、启动器、直播、音量 OSD、网页和注入脚本都接同一份契约，
   不允许再各写一套缩放公式或裸字号；
3. 打包必须带上 typography.py。
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

from fntv_contracts import typography as T  # noqa: E402


def test_role_ladder_is_ordered_and_complete():
    assert list(T.ROLES) == ["caption", "label", "body", "subtitle", "title", "heading", "display"]
    assert list(T.ROLES.values()) == sorted(T.ROLES.values())
    assert T.ROLES["caption"] >= 16
    assert T.BASE_WIDTH == 1920 and T.BASE_HEIGHT == 1080


@pytest.mark.parametrize("height,want", [
    (1080, 1.0), (2160, 2.0), (1440, 4 / 3), (720, 2 / 3),
    (100, 0.6), (10000, 4.0), (0, 1.0), (-5, 1.0), (None, 1.0), ("bad", 1.0),
])
def test_scale_for_height(height, want):
    assert T.scale_for_height(height) == pytest.approx(want)


def test_clamp_scale():
    assert T.clamp_scale(0) == 1.0
    assert T.clamp_scale(-1) == 1.0
    assert T.clamp_scale(0.2) == 0.6
    assert T.clamp_scale(5) == 4.0


def test_unknown_role_is_rejected():
    with pytest.raises(KeyError):
        T.role_size("giant")


def test_px_and_role_px_round():
    assert T.px(22, 2.0) == 44
    assert T.px(22, 1.5) == 33
    assert T.px(1, 0.1, 0) == 0
    assert T.px(2, 1.0, 8) == 8
    assert T.role_px("body", 2.0) == T.ROLES["body"] * 2


def test_css_variables_and_payload():
    css = T.css_variables(2.0)
    for role, name in T._CSS_ROLE_NAMES.items():
        assert name in css
        assert "%dpx" % (T.ROLES[role] * 2) in css
    p = T.payload()
    assert p["roles"] == T.ROLES
    assert p["baseHeight"] == 1080
    assert p["minScale"] == 0.6 and p["maxScale"] == 4.0


def test_consumers_use_contract():
    for rel in (
        "app/native/media-tv/ui/theme.py",
        "app/native/music-tv/ui/theme.py",
        "app/server/live_native.py",
        "app/server/tv_volume_osd.py",
        "app/server/fnos-tv-launcher.py",
    ):
        src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        assert "fntv_contracts" in src and "typography" in src, rel
        assert "C_TYPO" in src or "T.role" in src, rel


def test_legacy_local_scaling_removed():
    media = open(os.path.join(ROOT, "app/native/media-tv/ui/theme.py"), encoding="utf-8").read()
    music = open(os.path.join(ROOT, "app/native/music-tv/ui/theme.py"), encoding="utf-8").read()
    osd = open(os.path.join(ROOT, "app/server/tv_volume_osd.py"), encoding="utf-8").read()
    assert "height / BASE_H" not in media and "height / BASE_H" not in music
    assert "MAX_SCALE = 2.0" not in music and "FN_MUSIC_TV_MAX_SCALE" not in music
    assert "def scale_for_width" not in osd


def test_inject_script_receives_typography():
    launcher = open(os.path.join(ROOT, "app/server/fnos-tv-launcher.py"), encoding="utf-8").read()
    assert "window.__FNTV_TYPO" in launcher
    for rel in ("app/server/tv_inject.js", "app/server/tv_native.js",
                "app/server/tv_player_remote.js"):
        js = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        assert "window.__FNTV_TYPO" in js, rel
        assert "tpx(" in js, rel
    assert "rowTitleSize: 28" not in open(os.path.join(ROOT, "app/server/tv_inject.js"), encoding="utf-8").read()


def test_web_apps_use_typography_css_variables():
    for app in ("album", "files"):
        html = open(os.path.join(ROOT, "app/www", app, "static/index.html"), encoding="utf-8").read()
        assert "/css/typography.css" in html, app
        server = open(os.path.join(ROOT, "app/www", app, "server.py"), encoding="utf-8").read()
        assert "C_TYPO.css_variables()" in server, app
        css = open(os.path.join(ROOT, "app/www", app, "static/css/app.css"), encoding="utf-8").read()
        assert "var(--fn-body)" in css, app
        leftovers = [ln for ln in css.splitlines()
                     if re.search(r"font-size:\s*\d+px", ln) and "icon" not in ln]
        assert not leftovers, "%s 仍有裸字号：%s" % (app, leftovers[:3])


def test_build_package_includes_typography_contract():
    build = open(os.path.join(ROOT, "tools/build_fpk.sh"), encoding="utf-8").read()
    assert build.count("lib/fntv_contracts/typography.py") >= 2
