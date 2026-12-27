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


def testmpv_idle_active_queries_music_ipc_socket(tmp_path):
    """语音点歌看门狗依赖的 mpv idle 查询必须真实可用（2.7.218 拆分时漏搬过）。"""
    import json
    import socket
    import threading

    pid = 990001
    path = "/tmp/fn-music-tv-mpv-%d.sock" % pid
    try:
        os.unlink(path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(2)

    def serve(answer):
        def run():
            conn, _ = srv.accept()
            with conn:
                conn.recv(4096)
                conn.sendall((json.dumps({"request_id": 1, "error": "success",
                                          "data": answer}) + "\n").encode())
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    try:
        t = serve(False)
        assert P.mpv_idle_active(pid) is False
        t.join(1)
        t = serve(True)
        assert P.mpv_idle_active(pid) is True
        t.join(1)
        assert P.mpv_idle_active(0) is None
        assert P.mpv_idle_active(pid + 1) is None
    finally:
        srv.close()
        try:
            os.unlink(path)
        except OSError:
            pass


def test_launcher_imports_mpv_idle_helper():
    path = os.path.join(SERVER, "fnos-tv-launcher.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "fnos_tv_launcher_processes":
            imported.update(a.name for a in node.names)
    assert "mpv_idle_active" in imported


def _serve_mpv_props(path, values):
    """测试用假 mpv JSON IPC：按请求回 get_property，缺失属性回 error。"""
    import json
    import socket
    import threading

    try:
        os.unlink(path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)

    def run():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        with conn:
            buf = b""
            while True:
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        req = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    rid = req.get("request_id")
                    cmd = req.get("command") or []
                    name = cmd[1] if len(cmd) > 1 else ""
                    if name in values:
                        msg = {"request_id": rid, "error": "success",
                               "data": values[name]}
                    else:
                        msg = {"request_id": rid, "error": "property unavailable"}
                    try:
                        conn.sendall((json.dumps(msg) + "\n").encode())
                    except OSError:
                        return

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return srv, t


def test_mpv_playing_sock_uses_real_mpv_runtime_state():
    path = "/tmp/fnos-tv-test-mpv-%d.sock" % os.getpid()
    base = {"idle-active": False, "pause": False, "eof-reached": False,
            "core-idle": False}
    cases = [
        (base, True),                                    # 真正在解码播放
        ({**base, "idle-active": True}, False),          # 打开应用但空载
        ({**base, "pause": True}, False),                # 暂停
        ({**base, "eof-reached": True}, False),          # 播完
        ({**base, "core-idle": True}, False),            # 卡在缓冲/核心空闲
        ({"idle-active": False}, None),                  # 关键属性缺失→未知
    ]
    for values, want in cases:
        srv, t = _serve_mpv_props(path, values)
        try:
            assert P.mpv_playing_sock(path, timeout=0.8) is want
            t.join(1)
        finally:
            srv.close()
            try:
                os.unlink(path)
            except OSError:
                pass
    assert P.mpv_playing_sock("/tmp/no-such-mpv.sock") is None


def test_native_proc_playing_follows_descendant_mpv_ipc(monkeypatch):
    """原生应用只看进程树里的 mpv 真实状态，不把应用进程活着当在播。"""
    seen = []
    monkeypatch.setattr(P, "pid_alive", lambda pid: int(pid) == 100)
    monkeypatch.setattr(P, "_proc_children_map",
                        lambda: {100: [101], 101: [102], 102: []})
    cmds = {
        101: "/bin/sh /usr/local/bin/fnos-tv-media-run",
        102: "/usr/bin/mpv --idle=yes --input-ipc-server=/tmp/native.sock --wid=12",
    }
    monkeypatch.setattr(P, "_proc_cmdline", lambda pid: cmds.get(int(pid), ""))

    def fake_state(sock):
        seen.append(sock)
        return fake_state.answer

    monkeypatch.setattr(P, "mpv_playing_sock", fake_state)
    fake_state.answer = False
    assert P.native_proc_playing(100) is False
    assert seen == ["/tmp/native.sock"]
    seen.clear()
    fake_state.answer = True
    assert P.native_proc_playing(100) is True
    seen.clear()
    fake_state.answer = None
    assert P.native_proc_playing(100) is None
    seen.clear()
    assert P.native_proc_playing(101) is False       # 子进程不是 mpv → 没在播
    assert P.native_proc_playing(999) is False       # 应用已经不在了
    assert P.native_proc_playing(0) is False
    assert seen == []
