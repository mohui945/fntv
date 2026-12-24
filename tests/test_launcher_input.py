"""启动器输入/遥控路由模块的边界与行为测试。"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
if SERVER not in sys.path:
    sys.path.insert(0, SERVER)

from PyQt6.QtCore import Qt

import fnos_tv_launcher_input as I

A = I.Action
NOMOD = Qt.KeyboardModifier.NoModifier


def test_module_has_no_launcher_globals():
    path = os.path.join(SERVER, "fnos_tv_launcher_input.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    loaded = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
              and isinstance(n.ctx, ast.Load)}
    assert "_P" not in loaded
    assert "MainWindow" not in loaded
    assert "LOCAL_BACKENDS" not in loaded


def test_launcher_imports_input_module_and_no_longer_defines_router():
    path = os.path.join(SERVER, "fnos-tv-launcher.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    top_classes = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    top_funcs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "Action" not in top_classes
    for moved in ("route_key", "same_app_origin", "ok_probe_needs_keyboard",
                  "_field_nav_js"):
        assert moved not in top_funcs, moved
    assert "from fnos_tv_launcher_input import" in src


def test_home_page_routes():
    assert I.route_key("home", False, Qt.Key.Key_Up) is A.HOME_UP
    assert I.route_key("home", False, Qt.Key.Key_Down) is A.HOME_DOWN
    assert I.route_key("home", False, Qt.Key.Key_Left) is A.FOCUS_PREV
    assert I.route_key("home", False, Qt.Key.Key_Right) is A.FOCUS_NEXT
    assert I.route_key("home", False, Qt.Key.Key_Return) is A.OPEN_FOCUSED
    assert I.route_key("home", False, Qt.Key.Key_PageDown) is A.OPEN_LIST
    assert I.route_key("home", False, Qt.Key.Key_Escape) is A.CONSUME
    assert I.route_key("home", True, Qt.Key.Key_Escape) is A.KBD_CLOSE


def test_list_page_routes():
    assert I.route_key("list", False, Qt.Key.Key_Right) is A.LIST_NEXT
    assert I.route_key("list", False, Qt.Key.Key_Left) is A.LIST_PREV
    assert I.route_key("list", False, Qt.Key.Key_Down) is A.LIST_DOWN
    assert I.route_key("list", False, Qt.Key.Key_Up) is A.LIST_UP
    assert I.route_key("list", False, Qt.Key.Key_Space) is A.OPEN_FOCUSED
    assert I.route_key("list", False, Qt.Key.Key_PageUp) is A.BACK
    assert I.route_key("list", True, Qt.Key.Key_Escape) is A.KBD_CLOSE


def test_web_page_routes_and_layers():
    assert I.route_key("web", False, Qt.Key.Key_Escape) is A.BACK
    assert I.route_key("web", True, Qt.Key.Key_Escape) is A.KBD_CLOSE
    assert I.route_key("web", False, Qt.Key.Key_Return) is A.KBD_OPEN
    assert I.route_key("web", True, Qt.Key.Key_Return) is A.KBD_FORWARD
    assert I.route_key("web", False, Qt.Key.Key_Left) is A.NAV_LEFT
    assert I.route_key("web", False, Qt.Key.Key_Right) is A.NAV_RIGHT
    assert I.route_key("web", False, Qt.Key.Key_F11) is A.TOGGLE_FULL
    assert I.route_key("web", False, Qt.Key.Key_Space) is A.PASS
    assert I.route_key(
        "web", False, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier
    ) is A.WEB_BACK


def test_global_volume_and_menu_keys():
    for page in ("home", "list", "web"):
        assert I.route_key(page, False, Qt.Key.Key_VolumeUp) is A.VOLUME_UP
        assert I.route_key(page, False, Qt.Key.Key_VolumeDown) is A.VOLUME_DOWN
        assert I.route_key(page, False, Qt.Key.Key_VolumeMute) is A.VOLUME_MUTE
        assert I.route_key(page, False, Qt.Key.Key_Menu) is A.OPEN_MENU


def test_back_probe_and_ok_probe_contracts():
    assert "__fnosTvBack" in I.BACK_PROBE_JS
    assert "__fnosTvRoot" in I.BACK_PROBE_JS
    assert "onKey('ok')" in I.PLAYER_OK_JS
    assert I.ok_probe_needs_keyboard("HANDLED") is False
    assert I.ok_probe_needs_keyboard("'NOKBD'") is False
    assert I.ok_probe_needs_keyboard("NOT") is True
    assert I.ok_probe_needs_keyboard(None) is True


def test_same_app_origin_and_field_nav_js():
    assert I.same_app_origin("http://127.0.0.1:8766/", "http://127.0.0.1:8766/x")
    assert not I.same_app_origin("http://127.0.0.1:8766/", "http://127.0.0.1:5666/")
    assert not I.same_app_origin("https://a:5666/", "http://a:5666/")
    assert I.same_app_origin("http://a.test/x", "http://a.test:80/y")
    js = I._field_nav_js("down")
    assert 'var dir="down"' in js
    assert "activeElement" in js
