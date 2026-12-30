# coding: utf-8
"""原生文件管理器：内置第五应用、默认首页五格、老清单一次性补入。"""
import importlib.util
import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="native-files-panel-")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel


panel = _load_panel()


@pytest.fixture()
def conf_env(tmp_path, monkeypatch):
    etc = tmp_path / "etc" / "fnos-desktop"
    etc.mkdir(parents=True)
    conf = etc / "tv_apps.json"
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(conf))
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    monkeypatch.setattr(panel, "log", lambda *a, **k: None)
    monkeypatch.setattr(panel, "discover_installed_apps", lambda: [])
    return conf


def test_builtin_has_native_file_manager_fifth():
    by = panel.C_APPS.builtin_by_name(with_source=True)
    entry = by["文件管理器"]
    assert entry["type"] == "native"
    assert entry["cmd"] == panel.FILES_NATIVE_RUN
    assert entry["icon"] == "files.png"
    assert entry["pos"] == [4, 2]


def test_default_home_fills_all_five_slots():
    data = panel.default_tv_apps()
    assert data["home"] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert data["home"] == list(panel.DEFAULT_TV_APP_NAMES)
    assert data["defaults_rev"] == 3
    entries = panel.default_tv_app_entries()
    assert [e["name"] for e in entries][-1] == "文件管理器"
    assert entries[-1]["cmd"] == panel.FILES_NATIVE_RUN
    assert entries[-1]["pos"] == [4, 2]


def test_old_four_defaults_get_file_manager_once(conf_env):
    conf = conf_env
    old = {
        "schema": panel.TV_APPS_SCHEMA, "slim_migrated": True,
        "nas_url": "", "hwaccel": True, "defaults_rev": 2,
        "home": ["影视TV", "直播", "相册", "音乐TV"],
        "apps": [dict(e) for e in panel.default_tv_app_entries()[:4]],
    }
    conf.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    panel.ensure_tv_apps_conf()

    after = json.loads(conf.read_text(encoding="utf-8"))
    assert after["home"] == ["影视TV", "直播", "相册", "音乐TV", "文件管理器"]
    assert after["defaults_rev"] == 3
    by = {a["name"]: a for a in after["apps"]}
    assert by["文件管理器"]["cmd"] == panel.FILES_NATIVE_RUN
    assert by["文件管理器"]["type"] == "native"
    assert by["文件管理器"]["pos"] == [4, 2]
    assert by["文件管理器"]["icon"] == "files.png"

    # 用户之后自己删掉，不再补回来
    after["home"].remove("文件管理器")
    after["apps"] = [a for a in after["apps"] if a["name"] != "文件管理器"]
    conf.write_text(json.dumps(after, ensure_ascii=False), encoding="utf-8")
    panel.ensure_tv_apps_conf()
    again = json.loads(conf.read_text(encoding="utf-8"))
    assert "文件管理器" not in again["home"]
    assert "文件管理器" not in [a["name"] for a in again["apps"]]


def test_custom_home_not_filled_by_migration(conf_env):
    conf = conf_env
    custom = {
        "schema": panel.TV_APPS_SCHEMA, "slim_migrated": True,
        "nas_url": "", "hwaccel": True, "defaults_rev": 2,
        "home": ["影视TV", "直播", "相册", "音乐TV", "我的工具"],
        "apps": [dict(e) for e in panel.default_tv_app_entries()[:4]] + [
            {"name": "我的工具", "type": "native",
             "cmd": "/usr/local/bin/fnos-tv-tool", "added_by": "user"}],
    }
    conf.write_text(json.dumps(custom, ensure_ascii=False), encoding="utf-8")

    panel.ensure_tv_apps_conf()

    after = json.loads(conf.read_text(encoding="utf-8"))
    assert after["home"] == ["影视TV", "直播", "相册", "音乐TV", "我的工具"]
    # 默认项补进 apps，但不挤掉用户已排满的首页五格
    assert "文件管理器" in [a["name"] for a in after["apps"]]
    assert after["defaults_rev"] == 3


def test_native_file_manager_deploy_and_launcher_wiring():
    display = open(os.path.join(ROOT, "app", "server", "panel_display.py"),
                   encoding="utf-8").read()
    assert "fnos-tv-files-native-dir" in display
    assert "app/native/files-tv" in display or '"files-tv"' in display
    launcher = open(os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py"),
                    encoding="utf-8").read()
    assert "fnos-tv-files-native" in launcher and "C_PORTS.FILES" in launcher
    procs = open(os.path.join(ROOT, "app", "server",
                              "fnos_tv_launcher_processes.py"),
                 encoding="utf-8").read()
    assert "fnos-tv-files-native" in procs


def test_native_file_manager_ui_smoke(monkeypatch):
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    path = os.path.join(ROOT, "app", "native", "files-tv", "main.py")
    spec = importlib.util.spec_from_file_location("files_tv_main_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_api_partitions", lambda: [
        {"key": "personal", "label": "我的文件", "root": "/vol1/1000"},
        {"key": "external", "label": "外接存储", "root": ""},
        {"key": "remote", "label": "远程挂载", "root": ""},
    ])
    monkeypatch.setattr(mod, "_api_list", lambda p, part: {
        "ok": True, "path": "/vol1/1000", "parent": "", "root": "/vol1/1000",
        "label": "我的文件", "part": "personal", "entries": [
            {"name": "照片", "path": "/vol1/1000/照片", "dir": True,
             "size": 0, "mtime": 0, "kind": "dir"},
            {"name": "app.fpk", "path": "/vol1/1000/app.fpk", "dir": False,
             "size": 1024, "mtime": 0, "kind": "fpk"},
        ],
    })
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    win = mod.FilesWindow()
    win.resize(3840, 2160)
    assert abs(win._scale() - 2.0) < 0.01
    assert win._cols() == 5, "4K 下按 1080p 逻辑坐标仍为 5 列"
    loop = QEventLoop()
    QTimer.singleShot(300, loop.quit)
    loop.exec()
    try:
        assert win._state == "ready"
        assert len(win._partitions) == 3
        assert [e["name"] for e in win._entries] == ["照片", "app.fpk"]
        win.grab()
        win._open_entry(1)
        assert win._overlay == "confirm"
        win.grab()
        win._close_overlay()
        assert win._overlay is None
        # 分区根目录再按返回应关闭窗口（回桌面），不能原地重载
        closed = []
        win.closed.connect(lambda: closed.append(1))
        win._go_back()
        assert closed == [1]
    finally:
        win.close()
        app.processEvents()


def test_empty_external_partition_keeps_focus_on_tab_and_arrows_navigate(monkeypatch):
    """拔掉 U 盘后外接存储为空：焦点不能掉进空网格，左右键仍能切分区。"""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    path = os.path.join(ROOT, "app", "native", "files-tv", "main.py")
    spec = importlib.util.spec_from_file_location("files_tv_main_empty_ext", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    personal_entry = {"name": "照片", "path": "fnfile:vol1/1000/照片", "dir": True,
                      "size": 0, "mtime": 0, "kind": "dir"}
    monkeypatch.setattr(mod, "_api_partitions", lambda: [
        {"key": "personal", "label": "我的文件", "root": "fnfile:vol1/1000"},
        {"key": "external", "label": "外接存储", "root": ""},
        {"key": "remote", "label": "远程挂载", "root": ""},
    ])

    def fake_list(p, part):
        return {
            "ok": True, "path": "", "parent": "",
            "root": "fnfile:vol1/1000" if part == "personal" else "",
            "label": {"personal": "我的文件", "external": "外接存储",
                      "remote": "远程挂载"}.get(part, ""),
            "part": part,
            "entries": [personal_entry] if part == "personal" else [],
        }

    monkeypatch.setattr(mod, "_api_list", fake_list)
    from PyQt6.QtCore import QEvent, QEventLoop, Qt, QTimer
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])

    def spin(ms=250):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def press(win, key):
        ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        win.keyPressEvent(ev)

    win = mod.FilesWindow()
    win.resize(3840, 2160)
    spin()
    try:
        assert win._part == "personal" and win._state == "ready"
        win._switch_part(1)
        spin()
        assert win._part == "external"
        assert win._entries == []
        # 空分区：焦点留在标签栏，左右键立即可切换
        assert win._focus_section == "parts"
        press(win, Qt.Key.Key_Right)
        spin()
        assert win._part == "remote" and win._focus_section == "parts"
        press(win, Qt.Key.Key_Left)
        spin()
        assert win._part == "external" and win._focus_section == "parts"
        # 空列表时下/上键不能把焦点移进空网格
        press(win, Qt.Key.Key_Down)
        assert win._focus_section == "parts"
        press(win, Qt.Key.Key_Up)
        assert win._focus_section == "parts"
        press(win, Qt.Key.Key_Left)
        spin()
        assert win._part == "personal"
        assert win._entries and win._focus_section == "grid"
    finally:
        win.close()
        app.processEvents()
