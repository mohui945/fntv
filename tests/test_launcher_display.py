"""启动器显示辅助模块的显式边界与行为测试。"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
if SERVER not in sys.path:
    sys.path.insert(0, SERVER)

import fnos_tv_launcher_display as D


def test_module_has_no_launcher_globals():
    path = os.path.join(SERVER, "fnos_tv_launcher_display.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    loaded = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
              and isinstance(n.ctx, ast.Load)}
    assert "_P" not in loaded
    assert "LOCAL_BACKENDS" not in loaded
    assert "MainWindow" not in loaded


def test_launcher_imports_display_module_and_no_longer_defines_display_funcs():
    path = os.path.join(SERVER, "fnos-tv-launcher.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    top_funcs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for moved in ("desktop_conf_screen_idle", "x_idle_ms", "dpms_state",
                  "set_dpms", "reset_x_saver", "disable_x_auto_blank",
                  "valid_screen_geometry", "display_output_ready",
                  "display_status_needs_enable", "parse_xrandr_outputs",
                  "ensure_display_outputs", "set_root_black",
                  "apply_display_mode", "enter_playback_mode",
                  "ensure_widescreen"):
        assert moved not in top_funcs, moved
    assert "from fnos_tv_launcher_display import" in src


def test_desktop_conf_screen_idle_env_override(monkeypatch):
    # 环境变量是启动时快照，存在时直接钉住 SCREEN_IDLE_SEC（排障用）
    monkeypatch.setenv("FNOS_TV_SCREEN_IDLE_SEC", "123")
    monkeypatch.setattr(D, "SCREEN_IDLE_SEC", 123)
    assert D.desktop_conf_screen_idle() == 123


def test_desktop_conf_screen_idle_reads_and_clamps(monkeypatch, tmp_path):
    monkeypatch.delenv("FNOS_TV_SCREEN_IDLE_SEC", raising=False)
    conf = tmp_path / "screen.json"
    monkeypatch.setattr(D, "SCREEN_CONF", str(conf))
    monkeypatch.setattr(D, "_SCREEN_IDLE_CACHE", {"stamp": None, "sec": 600})
    conf.write_text('{"idle_sec": 99999}', encoding="utf-8")
    assert D.desktop_conf_screen_idle() == 7200
    monkeypatch.setattr(D, "_SCREEN_IDLE_CACHE", {"stamp": None, "sec": 600})
    conf.write_text('{"idle_sec": -5}', encoding="utf-8")
    assert D.desktop_conf_screen_idle() == 0
    monkeypatch.setattr(D, "_SCREEN_IDLE_CACHE", {"stamp": None, "sec": 600})
    conf.write_text("not-json", encoding="utf-8")
    assert D.desktop_conf_screen_idle() == 600


def test_screen_blanked_now_reads_dpms(monkeypatch):
    monkeypatch.setattr(D, "dpms_state", lambda: "Off")
    assert D.screen_blanked_now() is True
    monkeypatch.setattr(D, "dpms_state", lambda: "On")
    assert D.screen_blanked_now() is False
    monkeypatch.setattr(D, "dpms_state", lambda: None)
    assert D.screen_blanked_now() is False


def test_set_dpms_prefers_cage_socket(monkeypatch):
    calls = []
    monkeypatch.setattr(D, "_cage_ctl_power", lambda on: calls.append(on) or True)
    assert D.set_dpms(False) is True
    assert calls == [False]


def test_parse_xrandr_outputs_marks_active_only_with_current_mode():
    text = """\
Screen 0: minimum 320 x 200, current 1920 x 1080, maximum 16384 x 16384
HDMI-A-0 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis)
   1920x1080     60.00*+  50.00
   1280x720      60.00
"""
    outs = D.parse_xrandr_outputs(text)
    assert outs == [{
        "name": "HDMI-A-0", "connected": True, "active": True,
        "current_mode": True, "preferred": "1920x1080",
    }]
