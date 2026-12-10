# -*- coding: utf-8 -*-
"""显示模式自动识别（2026-12-09）。

原来启动器把桌面写死 1920x1080：`ensure_widescreen()` 里一句
「PLAYBACK_MODE in modes 就切 1080p」把 EDID preferred 的逻辑整段短路了。
现在改成 tv_display.decide() 的规则：

  1. 只在 16:9 里选；
  2. 刷新率 ≥50Hz 的里取面积最大（4K60 屏上 4K，4K30 屏退回 1080p60）；
  3. 没有 ≥50Hz 的 16:9，才退到 16:9 里刷新最高的；
  4. 连 16:9 都没有（4:3 老屏），用显示器 preferred；
  5. 选不出来就保持现状。

这里用合成 xrandr 文本钉住这些分支，不需要真接显示器。
"""
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "app" / "server"))

import tv_display  # noqa: E402


def xr(*blocks):
    return "\n".join(blocks) + "\n"


# 真机这块屏（TCL 27" 4K）：4K 有 60/50/30 多档，当前在 1080p60
REAL_4K60 = xr(
    "Screen 0: minimum 320 x 200, current 1920 x 1080, maximum 16384 x 16384",
    "HDMI-A-0 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis) 598mm x 336mm",
    "   3840x2160     60.00 +  60.00    50.00    59.94    30.00    30.00    29.97",
    "   2560x1440     59.95",
    "   1920x1080     60.00*   50.00    59.94",
    "   1280x720      60.00    50.00",
    "   1024x768      60.00",
    "DisplayPort-0 disconnected (normal left inverted right x axis y axis)",
)

# 只支持 4K30 的机器（旧 HDMI 1.4 电视）
ONLY_4K30 = xr(
    "HDMI-1 connected primary 3840x2160+0+0",
    "   3840x2160     30.00*+  29.97",
    "   1920x1080     60.00    50.00    59.94",
    "   1280x720      60.00",
)

# 1080p 电视
ONLY_1080P = xr(
    "HDMI-1 connected primary 1920x1080+0+0",
    "   1920x1080     60.00*+  50.00    59.94",
    "   1280x720      60.00    50.00",
)

# 4:3 老屏
OLD_4_3 = xr(
    "VGA-1 connected primary 1024x768+0+0",
    "   1024x768      60.00*+",
    "   800x600       60.32",
)

# 21:9 带鱼屏：16:9 只有 1080p，原生 3440x1440
ULTRAWIDE = xr(
    "DP-1 connected primary 3440x1440+0+0",
    "   3440x1440     60.00*+",
    "   2560x1440     60.00",
    "   1920x1080     60.00",
)


def decide(text, want="auto"):
    return tv_display.decide(tv_display.parse_xrandr_modes(text), want)


# ---------------------------------------------------------------- 解析

def test_parse_rates_current_and_preferred():
    outs = tv_display.parse_xrandr_modes(REAL_4K60)
    name, info = tv_display.find_output(outs)
    assert name == "HDMI-A-0"
    assert info["current"] == ("1920x1080", 60.0)
    # preferred 标在 3840x2160 那一行（`60.00 +` 里的 + 是独立 token）
    assert info["preferred"] == "3840x2160"
    rates = dict((res, [r[0] for r in rs]) for res, rs in info["modes"])
    assert 60.0 in rates["3840x2160"] and 30.0 in rates["3840x2160"]


def test_parse_disconnected_output_is_not_used():
    outs = tv_display.parse_xrandr_modes(REAL_4K60)
    assert outs["DisplayPort-0"]["connected"] is False
    assert tv_display.find_output(outs)[0] == "HDMI-A-0"


def test_parse_garbage_returns_empty():
    assert tv_display.parse_xrandr_modes("") == {}
    assert tv_display.parse_xrandr_modes(None) == {}
    assert tv_display.find_output({}) == (None, None)


# ---------------------------------------------------------------- 自动选档

def test_4k60_panel_goes_4k60():
    d = decide(REAL_4K60)
    assert (d["res"], d["hz"]) == ("3840x2160", 60.0)
    assert d["switch"] is True


def test_4k30_panel_falls_back_to_1080p60():
    """4K 只有 30Hz 的屏不硬上 4K：光标/翻页会拖，播放只有 12fps（真机实测）。"""
    d = decide(ONLY_4K30)
    assert (d["res"], d["hz"]) == ("1920x1080", 60.0)
    assert "刷新 <50Hz" in d["why"], d["why"]


def test_1080p_panel_stays_1080p60():
    d = decide(ONLY_1080P)
    assert (d["res"], d["hz"]) == ("1920x1080", 60.0)


def test_4_3_panel_uses_preferred():
    d = decide(OLD_4_3)
    assert (d["res"], d["hz"]) == ("1024x768", 60.0)


def test_ultrawide_picks_16_9_not_native():
    """21:9 屏上不选原生 3440x1440：会拉伸变形，退到 16:9 的 2560x1080。"""
    d = decide(ULTRAWIDE)
    assert d["res"] == "2560x1440"
    assert tv_display.is_wide_16_9(d["res"])


def test_already_at_target_does_not_switch():
    d = decide(REAL_4K60, "1920x1080@60")
    assert d["res"] == "1920x1080" and d["switch"] is False


def test_prefers_60hz_over_50hz():
    text = xr(
        "HDMI-1 connected primary 1920x1080+0+0",
        "   3840x2160     50.00    60.00",
        "   1920x1080     60.00*",
    )
    assert decide(text)["hz"] == 60.0


def test_no_usable_mode_keeps_current():
    text = xr("HDMI-1 connected primary 800x600+0+0", "   800x600       60.00*")
    d = decide(text)
    assert d["res"] == "800x600" or d["res"] is None


# ---------------------------------------------------------------- 手动档位

@pytest.mark.parametrize("want,expect", [
    ("1920x1080@60", ("1920x1080", 60.0)),
    ("1920x1080", ("1920x1080", 60.0)),
    ("1080p", ("1920x1080", 60.0)),
    ("4k", ("3840x2160", 60.0)),
    ("max", ("3840x2160", 60.0)),
])
def test_manual_targets(want, expect):
    d = decide(REAL_4K60, want)
    assert (d["res"], d["hz"]) == expect


def test_manual_target_not_supported():
    d = decide(REAL_4K60, "7680x4320@60")
    assert d["res"] is None


@pytest.mark.parametrize("want", ["off", "keep", "none", "0"])
def test_manual_off_switches_nothing(want):
    """off 由调用方直接跳过，这里只保证决议不会给出别的档位。"""
    d = decide(REAL_4K60, want)
    assert d["res"] is None


# ---------------------------------------------------------------- 播放降档

def test_playback_fallback_skips_on_60hz():
    """4K60 上进应用不该先黑一下切 1080p —— 桌面和应用同一模式。"""
    outs = tv_display.parse_xrandr_modes(REAL_4K60.replace("1920x1080+0+0",
                                                           "3840x2160+0+0")
                                         .replace("1920x1080     60.00*",
                                                  "3840x2160     60.00*"))
    assert tv_display.playback_fallback(outs) is None


def test_playback_fallback_drops_4k30_to_1080p60():
    outs = tv_display.parse_xrandr_modes(ONLY_4K30)
    assert tv_display.playback_fallback(outs) == ("1920x1080", 60.0)


def test_playback_fallback_noop_on_1080p60():
    outs = tv_display.parse_xrandr_modes(ONLY_1080P)
    assert tv_display.playback_fallback(outs) is None


# ---------------------------------------------------------------- 配置优先级

def test_desired_mode_priority(tmp_path):
    assert tv_display.desired_mode({}, {}) == "auto"
    assert tv_display.desired_mode({}, {"FNOS_TV_DISPLAY_MODE": "1080p"}) == "1080p"
    # 旧开关等价于「最大分辨率」
    assert tv_display.desired_mode({}, {"FNOS_TV_DESKTOP_4K": "1"}) == "max"
    # 面板存的比环境变量优先级高
    assert tv_display.desired_mode({"mode": "1920x1080@60"},
                                   {"FNOS_TV_DISPLAY_MODE": "4k"}) == "1920x1080@60"


def test_read_conf_missing_file(tmp_path):
    p = tmp_path / "display.json"
    assert tv_display.read_conf(str(p)) == {}
    p.write_text("{bad json", encoding="utf-8")
    assert tv_display.read_conf(str(p)) == {}
    p.write_text('{"mode": "auto"}', encoding="utf-8")
    assert tv_display.read_conf(str(p)) == {"mode": "auto"}
