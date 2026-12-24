"""端口归属缓存必须过期（真机回归：卸载应用后磁贴一直留在电视上）。

tv_port_installed / port_installed 扫的是 /var/apps/*/target/ui/config。早年
这里用永久缓存，应用卸载后缓存里的 True 不会失效，「已卸载」的判定永远
回到 True，于是 tv_apps.json 里指向该应用的条目永远不会被
sync_new_apps_into_conf 剔除，电视上留下一个点开就报错的死磁贴。
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def _write_cfg(tmp_path, port):
    d = tmp_path / "target" / "ui"
    d.mkdir(parents=True, exist_ok=True)
    cfg = d / "config"
    cfg.write_text(json.dumps({".url": {"app": {"port": str(port)}}}), encoding="utf-8")
    return str(cfg)


def _fake_clock(monkeypatch, mod):
    clock = [0.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    return clock


def test_panel_port_cache_expires_after_ttl(monkeypatch, tmp_path):
    import panel as mod

    cfg = _write_cfg(tmp_path, 19999)
    state = {"installed": True}

    def fake_glob(_pattern):
        return [cfg] if state["installed"] else []

    monkeypatch.setattr(mod.glob, "glob", fake_glob)
    clock = _fake_clock(monkeypatch, mod)
    mod._PORT_OWNERS.clear()

    assert mod.tv_port_installed(19999) is True
    # TTL 内走缓存：即使应用已经卸载，短时间仍判可用（避免频繁扫盘）
    state["installed"] = False
    assert mod.tv_port_installed(19999) is True

    # 过了有效期必须重新判定，卸载的应用不再被判可用 → 死磁贴才会被剔除
    clock[0] = mod._PORT_OWNERS_TTL + 1
    assert mod.tv_port_installed(19999) is False


def test_launcher_port_cache_expires_after_ttl(monkeypatch, tmp_path):
    import fnos_tv_launcher_apps as mod
    cfg = _write_cfg(tmp_path, 19999)
    state = {"installed": True}

    def fake_glob(_pattern):
        return [cfg] if state["installed"] else []

    import glob as _glob_mod
    monkeypatch.setattr(_glob_mod, "glob", fake_glob)
    clock = [0.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    mod._PORT_OWNERS.clear()

    assert mod.port_installed(19999) is True
    state["installed"] = False
    assert mod.port_installed(19999) is True

    clock[0] = mod._PORT_OWNERS_TTL + 1
    assert mod.port_installed(19999) is False



def test_is_files_server_cmd_matches_only_files_backend():
    """升级时只收文件后端，别把相册/直播后端一起杀了。"""
    import panel as pnl
    assert pnl._is_files_server_cmd(
        "python3 /usr/local/bin/fnos-tv-files/server.py")
    assert not pnl._is_files_server_cmd(
        "python3 /usr/local/bin/fnos-tv-album/server.py")
    assert not pnl._is_files_server_cmd("python3 server.py")
    assert not pnl._is_files_server_cmd("")
    # 在目录里起的（cmdline 只有 server.py）靠 cwd 认出来
    assert pnl._is_files_server_cmd("python3 server.py",
                                    "/usr/local/bin/fnos-tv-files")
    assert not pnl._is_files_server_cmd("python3 server.py", "/root")
