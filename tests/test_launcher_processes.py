"""启动器进程监督模块的显式边界与行为测试。"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
if SERVER not in sys.path:
    sys.path.insert(0, SERVER)

import fnos_tv_launcher_processes as P


def test_side_unit_name_uses_injected_backend_table():
    backends = {
        8765: ("/usr/local/bin/fnos-tv-live", "server.py"),
        8766: ("/usr/local/bin/fnos-tv-album/", "server.py"),
    }
    assert P.side_unit_name(8765, backends) == "fntv-side@live.service"
    assert P.side_unit_name(8766, backends) == "fntv-side@album.service"
    assert P.side_unit_name(9999, backends) == ""
    assert P.side_unit_name(8765, {}) == ""


def test_module_has_no_launcher_globals():
    path = os.path.join(SERVER, "fnos_tv_launcher_processes.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    loaded = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
              and isinstance(n.ctx, ast.Load)}
    assert "LOCAL_BACKENDS" not in loaded
    assert "_P" not in loaded


def test_launcher_imports_module_and_wraps_side_unit_name():
    path = os.path.join(SERVER, "fnos-tv-launcher.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    top_funcs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    # 进程监督实现已经移出，启动器不再保留这些顶层定义
    for moved in ("_user_systemctl", "_unit_active", "backend_pids_on",
                  "is_native_app_pid", "pid_alive", "orphan_mpv_pids",
                  "terminate_pids", "reap_stale_native_apps", "set_unclutter"):
        assert moved not in top_funcs, moved
    wrapper = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                   and n.name == "side_unit_name")
    ret = next(n for n in ast.walk(wrapper) if isinstance(n, ast.Call))
    assert isinstance(ret.func, ast.Attribute)
    assert ret.func.attr == "side_unit_name"
    assert [a.id for a in ret.args if isinstance(a, ast.Name)] == [
        "port", "LOCAL_BACKENDS"]


def test_native_app_cmds_collects_catalog_entries():
    cmds = P.native_app_cmds([
        {"type": "native", "cmd": "/opt/app/bin/fn-custom-tv --kiosk"},
        {"type": "web", "cmd": "/opt/app/bin/ignored"},
        {"type": "native", "cmd": ""},
        None,
    ])
    assert "fn-custom-tv" in cmds
    assert "ignored" not in cmds
    for base in P.NATIVE_APP_CMDS:
        assert base in cmds


def test_is_native_app_pid_filters_by_cmdline(monkeypatch):
    monkeypatch.setattr(P, "_proc_cmdline",
                        lambda pid: "/usr/local/bin/fnos-tv-media-run --x")
    assert P.is_native_app_pid(123, own_pid=99)
    assert not P.is_native_app_pid(99, own_pid=99)

    monkeypatch.setattr(P, "_proc_cmdline", lambda pid: "/usr/bin/mpv foo")
    assert not P.is_native_app_pid(123, own_pid=99)

    monkeypatch.setattr(P, "_proc_cmdline",
                        lambda pid: "/usr/local/bin/fnos-tv-launcher")
    assert not P.is_native_app_pid(123, own_pid=99)


def test_mpv_window_id_parses_wid():
    assert P._mpv_window_id("/usr/bin/mpv --wid=12345 file.mp4") == 12345
    assert P._mpv_window_id("/usr/bin/mpv file.mp4") == 0
    assert P._mpv_window_id("") == 0


def test_reap_stale_native_apps_kills_window_mpv_and_tree(monkeypatch):
    logs = []
    killed = []
    monkeypatch.setattr(P, "stale_native_windows",
                        lambda own_pid, keep_pids: [("555", 777)])
    monkeypatch.setattr(P, "orphan_native_app_pids",
                        lambda own_pid, keep_pids, cmd_names: [888])
    monkeypatch.setattr(P, "_pids_with_arg",
                        lambda needle: [999] if needle == "--wid=555" else [])
    monkeypatch.setattr(P, "_proc_children_map", lambda: {777: [778], 888: []})
    monkeypatch.setattr(P, "tree_pids",
                        lambda pid, kids=None: [pid] + kids.get(pid, []))

    def fake_terminate(pids):
        killed.extend(pids)
        return []

    monkeypatch.setattr(P, "terminate_pids", fake_terminate)
    pids = P.reap_stale_native_apps(1, log=logs.append)
    assert sorted(pids) == [777, 778, 888, 999]
    assert sorted(killed) == [777, 778, 888, 999]
    assert any("收尸" in line for line in logs)


def test_launcher_deploy_and_uninstall_lists_include_modules():
    panel = open(os.path.join(SERVER, "panel.py"), encoding="utf-8").read()
    display = open(os.path.join(SERVER, "panel_display.py"), encoding="utf-8").read()
    ship = panel.split("SHIP_PATHS = [", 1)[1].split("]", 1)[0]
    for const, filename in (
            ("TV_LAUNCHER_PROCESSES", "fnos_tv_launcher_processes.py"),
            ("TV_LAUNCHER_DISPLAY", "fnos_tv_launcher_display.py"),
            ("TV_LAUNCHER_AUDIO", "fnos_tv_launcher_audio.py"),
            ("TV_LAUNCHER_INPUT", "fnos_tv_launcher_input.py"),
            ("TV_LAUNCHER_APPS", "fnos_tv_launcher_apps.py")):
        assert '%s = "/usr/local/bin/%s"' % (const, filename) in panel
        assert const in ship
        assert filename in display
    assert "getattr(_P, attr_name)" in display
