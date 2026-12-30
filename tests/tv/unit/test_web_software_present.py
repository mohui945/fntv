# -*- coding: utf-8 -*-
"""无 GPU/软件渲染下 WebEngine 画面不能停在首帧（虚拟机 bochs 回归）。"""
import inspect
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LAUNCHER = REPO / "app" / "server" / "fnos-tv-launcher.py"


def test_software_display_forces_software_webengine():
    src = LAUNCHER.read_text(encoding="utf-8")
    assert 'WEB_SOFTWARE_PRESENT = _sw_display or not bool(conf.get("hwaccel", True))' in src
    assert 'if conf["hwaccel"] and not WEB_SOFTWARE_PRESENT:' in src
    assert '"--disable-gpu"' in src


def test_software_render_uses_sync_repaint_not_window_resize():
    """软件渲染靠同步 repaint 推帧；缩放顶层窗口会撕裂画面并打崩 X/QtWebEngine。"""
    src = LAUNCHER.read_text(encoding="utf-8")
    assert "self._sw_present_timer" in src
    assert "self._sw_present_timer.stop()" in source_method(src, "_web_destroy")
    tick = source_method(src, "_software_present_tick")
    assert "self.web.repaint()" in tick
    assert "self.web.update()" in tick
    assert "self.repaint()" in tick
    assert ".resize(" not in tick
    init = source_method(src, "_init_web_engine")
    assert "self._sw_present_timer.start()" in init
    recreate = source_method(src, "_web_recreate")
    assert "self._sw_present_timer.start()" in recreate
    nudge = source_method(src, "_nudge_web_repaint")
    sw = nudge[nudge.index("if WEB_SOFTWARE_PRESENT:"):nudge.index("w, h = web.width()")]
    assert "web.repaint()" in sw
    assert "self.repaint()" in sw
    assert "resize(" not in sw
    assert "target = self.window()" not in nudge


def test_software_render_env_marker_passed_to_native_apps():
    src = LAUNCHER.read_text(encoding="utf-8")
    assert 'os.environ["FNOS_TV_SOFTWARE_RENDER"] = "1"' in src
    live = (REPO / "app" / "server" / "live_native.py").read_text(encoding="utf-8")
    assert 'os.environ.get("FNOS_TV_SOFTWARE_RENDER") == "1"' in live


def test_live_loading_panel_top_level_and_delayed_present_in_software_mode():
    """软件合成下 LoadingPanel 必须是全屏顶层窗（原生子窗口会被裁到 256 行），
    且状态变化后要在下一轮事件循环整窗 repaint 才会上屏。"""
    live = (REPO / "app" / "server" / "live_native.py").read_text(encoding="utf-8")
    assert "def schedule_remap" not in live
    assert "def _schedule_software_present" in live
    show = source_method(live, "show_state")
    assert "self.show_above()" in show
    assert "_schedule_software_present()" in show
    helper = source_method(live, "_schedule_software_present")
    assert "QTimer.singleShot(80, self.repaint)" in helper
    gate = source_method(live, "_show_gate")
    assert "LoadingPanel(None)" not in gate
    assert "parent = None if SOFTWARE_RENDER else self" in gate
    assert "self.loading_panel._as_child" in gate
    hide = source_method(live, "_hide_gate")
    assert "self.loading_panel.hide()" in hide


def source_method(src, name):
    idx = src.index("def %s(self" % name)
    nxt = src.find("\n    def ", idx + 5)
    return src[idx:nxt if nxt > 0 else len(src)]


import pytest as _pytest_native_mode
_pytest_native_mode.skip("纯原生桌面已移除网页 UI / 内嵌 Web 引擎 / 虚拟键盘", allow_module_level=True)
