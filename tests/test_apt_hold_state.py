"""apt-mark hold 的记录文件常量必须在模块里定义。

真机铁证（laomi 2.5.10 安装）：hold_conflicts / release_stale_holds 里引用的
CONFLICT_STATE_DIR 与 CONFLICT_HOLD_LIST 根本没定义，安装走到「安装 X 与
登录管理器」这一步就抛 NameError 中止——lightdm 没装上、桌面起不来。
"""
import importlib.util
import os
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")


def _panel():
    spec = importlib.util.spec_from_file_location("panel_hold", PANEL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_hold_state_names_defined():
    p = _panel()
    assert isinstance(p.CONFLICT_STATE_DIR, str) and p.CONFLICT_STATE_DIR
    assert isinstance(p.CONFLICT_HOLD_LIST, str) and p.CONFLICT_HOLD_LIST
    assert p.CONFLICT_HOLD_LIST.startswith(p.CONFLICT_STATE_DIR)


def test_hold_helpers_run_without_nameerror(monkeypatch):
    p = _panel()
    monkeypatch.setattr(p, "find_file_conflicts", lambda pkgs=None: [])
    assert p.hold_conflicts(["ffmpeg"]) == []
    assert p.release_stale_holds() == []
