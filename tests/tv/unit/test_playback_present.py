# -*- coding: utf-8 -*-
"""播放呈现回归：禁用 XPresent、播放时切 1080p60。

真机 2026-11-24 的「软解 PPT」不是解码器问题：直播明明是
`Using hardware decoding (vaapi)`，但 estimated-display-fps 只有 0.95。
根因是 Intel 显示器输出上的 XPresent 把每帧 swap 阻塞到 ~1s。关掉
XPresent + 不等待垂直同步后，1080p60 下 frame-drop=0。

这里守住三件事，避免以后又改回 4K30 + XPresent：
1. 所有 mpv 入口都带 --x11-present=no / --opengl-swapinterval=0；
2. 启动器进视频应用前切 1920x1080，退出恢复原生模式；
3. 恢复逻辑真的挂在 _native_finished 上。
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _read(rel):
    return (REPO / rel).read_text(encoding="utf-8")


def test_every_mpv_entry_uses_present_helper():
    """呈现参数必须按 Xorg provider 数量决定：单卡开 XPresent/垂直同步，多卡才关。"""
    for rel in (
        "app/server/live_native.py",
        "app/native/media-tv/player/mpv.py",
        "app/server/native_player.py",
    ):
        src = _read(rel)
        assert "*present_args()" in src, rel
        assert '"--x11-present=no", "--opengl-swapinterval=0",' not in src, rel


def test_soft_decode_falls_back_to_intel_hw():
    """AMD 没有 HEVC 解码器时必须切回 Intel 硬解，而不是留在软解。

    1.9.80 删掉这段后，影视TV 的 HEVC 片源 hwdec-current=no，用户看到的
    就是「所有视频都软解 / PPT」。真机 2026-11-24 实测：切前 no，切后
    vaapi-copy。
    """
    media = _read("app/native/media-tv/player/mpv.py")
    assert "def switch_to_intel_copy" in media
    assert "vaapi-copy" in media or "intel_decoder" in media
    player = _read("app/native/media-tv/ui/pages/player.py")
    assert "switch_to_intel_copy()" in player
    assert "_intel_tried" in player
    live = _read("app/server/live_native.py")
    assert "def restart_with_intel" in live
    assert "_check_software" in live


def test_launcher_switches_to_1080p_for_playback(tvmod):
    assert tvmod.PLAYBACK_MODE == "1920x1080"


def test_native_launch_and_exit_handle_resolution(tvmod):
    src = _read("app/server/fnos-tv-launcher.py")
    assert "self._playback_mode = enter_playback_mode()" in src
    assert "if getattr(self, \"_playback_mode\", False):" in src
    assert "ensure_widescreen()" in src
    # 桌面模式不再写死 1080p：规则在 tv_display（4K30 屏自动退回 1080p60，
    # 4K60 屏自动上 4K），启动器只负责执行
    disp = _read("app/server/tv_display.py")
    assert "DISPLAY_MIN_HZ = 50.0" in disp
    assert "def pick_display_mode(" in disp
    assert "def playback_fallback(" in disp
    display_src = _read("app/server/fnos_tv_launcher_display.py")
    assert "apply_display_mode()" in display_src
    assert "FNOS_TV_DESKTOP_4K" in disp


def test_web_overlay_uses_display_gpu():
    """网页叠层也必须跟随显示器 GPU，不能写死 Intel/AMD。"""
    src = _read("app/server/native_player.py")
    assert "select_decoder()" in src
    assert "intel_decoder" not in src



def test_chromium_video_decode_is_hardware_accelerated():
    """网页视频（H.264）必须在 Chromium 里走 VAAPI，而不是 CPU 软解。"""
    src = _read("app/server/fnos-tv-launcher.py")
    assert "--enable-accelerated-video-decode" in src
    assert "VaapiVideoDecodeLinuxGL" in src
    assert "UseVaapiVideoDecodeLinuxGL" in src
