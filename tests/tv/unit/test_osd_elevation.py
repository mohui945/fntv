# -*- coding: utf-8 -*-
"""音量/提示 OSD 必须压得住原生应用的全屏视频窗口。

用户报「影视TV 视频播放中按音量加减，音量能调，但没有『音量: N%』提示；
回首页按就正常」。根因是层级：

- 原生应用（影视TV / 直播）主窗口是 WM 管理的 fullscreen，openbox 把它放在
  最高层；
- 启动器的 ElevatedOsd 只有 WindowStaysOnTopHint（ABOVE 层），压不上去。
  首页时启动器自己是普通无边框窗口，所以提示看得见 —— 症状只在播放时出现。

修法是 X11BypassWindowManagerHint（override-redirect，绕过 WM 由我们自己叠层），
直播的 OSD 在 1.9.63 已经这么做过。这里把契约钉死，真正的视觉回归在
`tests/tv/e2e/test_osd_above_fullscreen.py`（Xvfb + openbox + 真代码 + 截图）。

媒体侧的兜底路径（启动器没抓走音量键时，影视TV 自己处理音量）同样必须是
override-redirect —— 见 test_media_volume_osd_is_own_top_level_window。
"""
from pathlib import Path

from PyQt6.QtCore import Qt

REPO = Path(__file__).resolve().parents[3]


def test_elevated_osd_bypasses_window_manager(qapp, tvmod):
    """启动器音量 OSD：必须是 override-redirect，且不抢焦点/不吃鼠标。"""
    from PyQt6.QtWidgets import QWidget

    host = QWidget()
    host.resize(640, 360)
    osd = tvmod.ElevatedOsd(host, font_px=30)
    flags = osd.windowFlags()
    assert flags & Qt.WindowType.X11BypassWindowManagerHint, (
        "ElevatedOsd 少了 X11BypassWindowManagerHint：fullscreen 视频会整片盖住"
        "「音量: N%」提示（用户报的就是这个）")
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert osd.parent() is None, "提示必须是独立顶层窗口，不能挂在主窗口里"
    osd.deleteLater()
    host.deleteLater()


def test_media_volume_osd_is_own_top_level_window(qapp):
    """影视TV 兜底的音量提示：也必须是 override-redirect 的独立顶层窗口。

    这是「启动器没抓走音量键」时的兜底路径（主路径是启动器全局抓取，见上一
    条用例）。以前它是主窗口的原生子控件，同一个顶层窗口里 mpv 视频层会把
    它盖掉，所以这里按真实类断言，不靠字符串契约。
    """
    import importlib.util
    import sys

    media_dir = REPO / "app" / "native" / "media-tv"
    before_modules = set(sys.modules)
    sys.path.insert(0, str(media_dir))
    try:
        spec = importlib.util.spec_from_file_location("media_tv_main_for_osd_test",
                                                      media_dir / "main.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        try:
            sys.path.remove(str(media_dir))
        except ValueError:
            pass
        # media-tv 的顶层 core/ui 包不能留给其它套件（music-tv 也有一份 core）。
        for name in list(sys.modules):
            if name in before_modules:
                continue
            if name in ("core", "ui", "player") or name.startswith(
                    ("core.", "ui.", "player.")):
                del sys.modules[name]

    osd = mod.VolumeOSD()
    flags = osd.windowFlags()
    assert flags & Qt.WindowType.X11BypassWindowManagerHint, (
        "media-tv 的 VolumeOSD 没有绕过 WM，播放时提示会被 fullscreen 主窗口盖住")
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert osd.parent() is None, "音量提示不能挂成主窗口的子控件"
    osd.deleteLater()
