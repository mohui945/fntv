"""旧版远程桌面留下的 systemd 单元会把电视的自动息屏顶回来。

真机 laomi 2026-12-08：电视几秒亮一下又黑，一直闪。查下来是两件事叠着：

1. 启动器按空闲关屏（`xset dpms force off`），日志里攒了 980 条「关闭显示器」，
   一条「唤醒显示器」都没有——说明不是启动器自己开回去的，是别人在开机；
2. 旧版（1.11）为了「电视上看远程桌面」写过 x11vnc.service，而它的重启前置
   命令里写着 `xset s off; xset dpms 0 0 0; xset dpms force on`。精简版已经把
   x11vnc 包 purge 了，单元却还 enabled、还 Restart=always —— 每 3 秒一次
   203/EXEC 失败重启，每次顺手点亮屏幕。于是「关一次、亮一次」无限循环。

这里锁住：只认本应用写过的单元、真的 disable 掉（不留 wants 软链）、
x11vnc 二进制不在了的死单元也要清、系统自带那份不碰。
"""
import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_vnc", PANEL)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)


@pytest.fixture
def unitdir(tmp_path, monkeypatch):
    d = tmp_path / "system"
    d.mkdir()
    monkeypatch.setattr(panel, "LEGACY_UNIT_DIR", str(d))
    monkeypatch.setattr(panel, "LEGACY_NOVNC_BRIDGE", str(tmp_path / "novnc-bridge.sh"))
    calls = []
    monkeypatch.setattr(panel, "run", lambda cmd, **kw: (calls.append(list(cmd)), (0, ""))[1])
    monkeypatch.setattr(panel, "log", lambda *a: None)
    return d, calls


def _write(d, name, body):
    (d / name).write_text(body, encoding="utf-8")


def test_x11vnc_without_binary_is_ours(monkeypatch):
    monkeypatch.setattr(panel.os.path, "exists",
                        lambda p: False if p.endswith("/x11vnc") else True)
    assert panel._legacy_unit_is_ours("x11vnc.service",
                                      "ExecStart=/usr/bin/x11vnc -display :0") is True


def test_x11vnc_with_binary_and_dropin_is_ours(unitdir, monkeypatch):
    d, _calls = unitdir
    (d / "x11vnc.service.d").mkdir()
    (d / "x11vnc.service.d" / "awake.conf").write_text("ExecStartPre=...")
    real_exists = os.path.exists
    monkeypatch.setattr(panel.os.path, "exists",
                        lambda p: True if p.endswith("/x11vnc") else real_exists(p))
    assert panel._legacy_unit_is_ours("x11vnc.service", "ExecStart=/usr/bin/x11vnc") is True


def test_system_x11vnc_is_left_alone(unitdir, monkeypatch):
    """系统自带、二进制还在、也没有我们的 drop-in：不是我们的，不许动。"""
    real_exists = os.path.exists
    monkeypatch.setattr(panel.os.path, "exists",
                        lambda p: True if p.endswith("/x11vnc") else real_exists(p))
    assert panel._legacy_unit_is_ours("x11vnc.service", "ExecStart=/usr/bin/x11vnc") is False


def test_keepawake_timer_recognised_by_marker(unitdir):
    _d, _calls = unitdir
    assert panel._legacy_unit_is_ours(
        "vnc-keepawake.timer", "Description=Periodic display keepawake for VNC") is True


def test_purge_disables_and_removes(unitdir):
    d, calls = unitdir
    _write(d, "vnc-keepawake.service", "Description=Keep VNC display awake")
    _write(d, "vnc-keepawake.timer",
           "[Timer]\nDescription=Periodic display keepawake for VNC\n")
    _write(d, "novnc.service",
           "Description=noVNC websockify bridge on 6080 (self-healing)\n")
    (d / "novnc.service.d").mkdir()
    (d / "novnc.service.d" / "x.conf").write_text("[Service]\n")
    (d.parent / "novnc-bridge.sh").write_text("#!/bin/sh\n")

    assert panel.purge_legacy_remote_units() is True
    names = [c[-1] for c in calls if len(c) > 2 and c[1] == "disable"]
    assert set(names) == {"vnc-keepawake.service", "vnc-keepawake.timer", "novnc.service"}
    for name in names:
        assert not (d / name).exists()
    assert not (d / "novnc.service.d").exists()
    assert not (d.parent / "novnc-bridge.sh").exists()
    assert any(c[:2] == ["systemctl", "daemon-reload"] for c in calls)


def test_unknown_unit_not_removed(unitdir):
    """别人写的服务（比如打印机、别的应用）不在白名单里，一律不动。"""
    d, _calls = unitdir
    _write(d, "printer.service", "Description=some printer")
    assert panel.purge_legacy_remote_units() is True
    assert (d / "printer.service").exists()


def test_x11vnc_dead_unit_removed(unitdir, monkeypatch):
    d, calls = unitdir
    _write(d, "x11vnc.service",
           "[Service]\nExecStart=/usr/bin/x11vnc -display :0\nRestart=always\n")
    (d / "x11vnc.service.d").mkdir()
    (d / "x11vnc.service.d" / "awake.conf").write_text(
        'ExecStartPre=/bin/sh -c "xset dpms force on"\n')
    monkeypatch.setattr(panel.os.path, "exists",
                        lambda p: False if p.endswith("/x11vnc") else True)
    panel.purge_legacy_remote_units()
    assert not (d / "x11vnc.service").exists()
    assert not (d / "x11vnc.service.d").exists()


def test_install_step_runs_the_purge():
    with open(PANEL, encoding="utf-8") as fh:
        src = fh.read()
    assert "清理旧版本遗留的远程桌面服务" in src
    # 顺序：先卸包、再清单元（否则 apt 可能把单元重新拉起来跑一遍）
    assert src.index("purge_legacy_optional)") < src.index("purge_legacy_remote_units)")
