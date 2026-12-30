#!/usr/bin/env python3
# coding: utf-8
"""P0 灰度/回滚/监控/告警基础测试。

覆盖：
  1. 升级前快照（写入、校验、保留最近 2 份、配置恢复、篡改检测）
  2. 本地探活（健康、防抖告警/恢复、维护窗口抑制、缺硬依赖仍告警）
  3. 安装/升级脚本接线（upgrade_init 快照、维护窗口、定时器安装）
"""

import pytest
import importlib.util
import json
import os
import pwd
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

import panel  # noqa: E402


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _snap_mod():
    return _load(os.path.join(ROOT, "cmd", "ops_snapshot.py"), "ops_snapshot_test")


def _restore_mod():
    return _load(os.path.join(ROOT, "cmd", "rollback_restore.py"), "rollback_restore_test")


def _setup_snapshot_env(tmp_path, monkeypatch):
    mod = _snap_mod()
    base = tmp_path / "apps"
    etc = base / "@appconf" / "fnos-desktop"
    appdest = base / "@appcenter" / "fnos-desktop"
    var = base / "@appdata" / "fnos-desktop"
    (appdest / "server").mkdir(parents=True)
    (var).mkdir(parents=True)
    etc.mkdir(parents=True)
    (etc / "desktop.conf").write_text("version=2.6.0\nuser=tester\n", encoding="utf-8")
    (etc / "tv_apps.json").write_text('{"home":["影视TV"]}\n', encoding="utf-8")
    os.chmod(etc / "desktop.conf", 0o600)
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    monkeypatch.setenv("TRIM_APPDEST", str(appdest))
    monkeypatch.setenv("TRIM_PKGVAR", str(var))
    monkeypatch.setattr(mod, "config_candidates", lambda e, a: [
        (os.path.join(e, "desktop.conf"), "desktop.conf"),
        (os.path.join(e, "tv_apps.json"), "tv_apps.json"),
    ])
    monkeypatch.setattr(mod, "capture_units", lambda work: [])
    monkeypatch.setattr(mod, "capture_binaries", lambda: [
        {"path": "/usr/local/bin/fnos-tv-launcher", "sha256": "abc", "size": 1}
    ])
    monkeypatch.setattr(mod, "capture_entry_rows", lambda: {
        "appcenter": {"rc": 0, "text": "http://host:18620/"},
        "trim_sac": {"rc": 0, "text": "running | ..."},
    })
    return mod, etc, var, tmp_path / "rollback"


def test_snapshot_and_restore_config(tmp_path, monkeypatch):
    mod, etc, var, root = _setup_snapshot_env(tmp_path, monkeypatch)
    res = mod.take_snapshot(str(root), trigger="upgrade", version_override="2.6.0")
    assert res["ok"] is True
    snap = root / "2.6.0"
    assert (snap / "snapshot.json").is_file()
    assert (snap / "config").is_dir()
    assert (root / "rollback_restore.py").is_file()
    meta = json.loads((snap / "snapshot.json").read_text(encoding="utf-8"))
    assert meta["version"] == "2.6.0"
    assert meta["trigger"] == "upgrade"
    assert len(meta["configs"]) == 2
    assert all(len(x["sha256"]) == 64 for x in meta["configs"])
    # 权限保持私有
    assert (snap / "snapshot.json").stat().st_mode & 0o077 == 0

    # 篡改当前配置后，通过复制的恢复器恢复
    (etc / "desktop.conf").write_text("version=2.6.0\nuser=broken\n", encoding="utf-8")
    (etc / "tv_apps.json").write_text("{}", encoding="utf-8")
    restore = _restore_mod()
    rc = restore.main(["--root", str(root), "--etc-dir", str(etc),
                       "--snapshot", "2.6.0", "--apply", "--restore-config",
                       "--no-daemon-reload"])
    assert rc == 0
    assert (etc / "desktop.conf").read_text(encoding="utf-8").startswith("version=2.6.0\nuser=tester")
    assert "影视TV" in (etc / "tv_apps.json").read_text(encoding="utf-8")
    # 覆盖前有备份
    assert list(root.glob("pre-restore-*"))


def test_snapshot_keeps_last_two_and_detects_tamper(tmp_path, monkeypatch):
    mod, etc, var, root = _setup_snapshot_env(tmp_path, monkeypatch)
    for ver in ("2.6.0", "2.6.1", "2.6.2"):
        mod.take_snapshot(str(root), trigger="upgrade", version_override=ver)
        time.sleep(0.01)
    names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    assert names == ["2.6.1", "2.6.2"]

    # 快照内容被改坏后拒绝恢复
    stored = root / "2.6.2" / "config" / "01_desktop.conf"
    stored.write_text("tampered\n", encoding="utf-8")
    restore = _restore_mod()
    rc = restore.main(["--root", str(root), "--etc-dir", str(etc),
                       "--snapshot", "2.6.2", "--apply", "--restore-config",
                       "--no-daemon-reload"])
    assert rc == 1


def _fake_monitor_setup(tmp_path, monkeypatch):
    ops = panel._PARTS["panel_ops"]
    state_dir = str(tmp_path / "monitor")
    uname = pwd.getpwuid(os.getuid()).pw_name
    monkeypatch.setattr(panel, "read_conf", lambda: {"user": uname})
    monkeypatch.setattr(ops, "_desktop_uid", lambda conf: (1000, uname))
    # ctl/launcher/http 由用例传入，collect 默认返回健康状态
    healthy = {
        "version": "2.7.116", "systemd_ok": True, "lightdm_active": True,
        "lightdm_enabled": True, "lightdm_state": "active",
        "sessions": [{"user": "tester", "uid": "1000"}],
        "running_de": "tv", "de_ready": True, "tv_launcher_ready": True,
        "audio_ready": True, "audio_sinks": [{}], "deps": {"ok": True, "missing": []},
        "install": {"state": "done", "step": "", "error": ""},
        "conf": {"panel_pwd": "SECRET_MUST_NOT_APPEAR"},
    }
    return ops, state_dir, healthy


def test_monitor_healthy_and_no_secrets(tmp_path, monkeypatch):
    ops, state_dir, healthy = _fake_monitor_setup(tmp_path, monkeypatch)
    doc = ops.ops_monitor_once(
        state_dir=state_dir,
        collect_fn=lambda: healthy,
        http_probe_fn=lambda port: {"ok": True, "status": 200, "latency_ms": 2, "error": ""},
        launcher_fn=lambda: [123],
        ctl_fn=lambda uid: {"ok": True, "page": "home", "latency_ms": 3,
                            "native": False, "busy_voice": False},
        deps_fn=lambda: {"ok": True, "missing": []},
        conf_fn=lambda: {"user": pwd.getpwuid(os.getuid()).pw_name},
        now=1000,
    )
    assert doc["failed"] == []
    assert doc["alerts_active"] == []
    status = json.loads(open(os.path.join(state_dir, "status.json"), encoding="utf-8").read())
    assert status["version"] == "2.7.116"
    raw = open(os.path.join(state_dir, "status.json"), encoding="utf-8").read()
    assert "SECRET_MUST_NOT_APPEAR" not in raw
    assert os.path.getsize(os.path.join(state_dir, "alerts.jsonl")) == 0 if os.path.exists(
        os.path.join(state_dir, "alerts.jsonl")) else True


def test_monitor_debounce_alert_and_recovery(tmp_path, monkeypatch):
    ops, state_dir, healthy = _fake_monitor_setup(tmp_path, monkeypatch)
    targets = []
    attempts = {"n": 0}

    def post_fail_once(**_kw):
        attempts["n"] += 1
        return ops.ops_monitor_once(
            state_dir=state_dir,
            collect_fn=lambda: healthy,
            http_probe_fn=lambda port: {"ok": True, "status": 200, "latency_ms": 1, "error": ""},
            launcher_fn=lambda: ([] if attempts["n"] <= 2 else [42]),
            ctl_fn=lambda uid: {"ok": True, "page": "home", "latency_ms": 1},
            deps_fn=lambda: {"ok": True, "missing": []},
            conf_fn=lambda: {"user": pwd.getpwuid(os.getuid()).pw_name},
            now=2000 + attempts["n"] * 30,
        )

    first = post_fail_once()
    assert "launcher" not in first["alerts_active"], "首次失败不应立即告警"
    second = post_fail_once()
    assert "launcher" in second["alerts_active"]
    assert any(e["rule"] == "launcher" and e["kind"] == "alert" for e in second["events"])
    third = post_fail_once()
    assert any(e["rule"] == "launcher" and e["kind"] == "recovery" for e in third["events"])
    assert "launcher" not in third["alerts_active"]
    lines = [json.loads(x) for x in open(os.path.join(state_dir, "alerts.jsonl"),
                                         encoding="utf-8") if x.strip()]
    kinds = [(x["rule"], x["kind"]) for x in lines]
    assert ("launcher", "alert") in kinds and ("launcher", "recovery") in kinds


def test_monitor_maintenance_suppresses_expected_restart(tmp_path, monkeypatch):
    ops, state_dir, healthy = _fake_monitor_setup(tmp_path, monkeypatch)
    ops.set_maintenance(3600, "upgrade", state_dir=state_dir)
    healthy_off = dict(healthy, lightdm_active=False, sessions=[])
    doc = ops.ops_monitor_once(
        state_dir=state_dir,
        collect_fn=lambda: healthy_off,
        http_probe_fn=lambda port: {"ok": False, "status": 0, "latency_ms": 3000,
                                    "error": "refused"},
        launcher_fn=lambda: [],
        ctl_fn=lambda uid: {"ok": False, "error": "down"},
        deps_fn=lambda: {"ok": True, "missing": []},
        conf_fn=lambda: {"user": pwd.getpwuid(os.getuid()).pw_name},
        now=3000,
    )
    assert doc["maintenance"]["active"] is True
    assert doc["alerts_active"] == []
    assert not any(e["kind"] == "alert" for e in doc["events"])
    # 重复一次仍不告警
    doc2 = ops.ops_monitor_once(
        state_dir=state_dir, collect_fn=lambda: healthy_off,
        http_probe_fn=lambda port: {"ok": False, "status": 0, "latency_ms": 1, "error": "refused"},
        launcher_fn=lambda: [], ctl_fn=lambda uid: {"ok": False},
        deps_fn=lambda: {"ok": True, "missing": []},
        conf_fn=lambda: {"user": pwd.getpwuid(os.getuid()).pw_name}, now=3030)
    assert doc2["alerts_active"] == []
    ops.clear_maintenance(state_dir=state_dir)
    # 维护窗口结束后连续两次失败才告警
    for n in (1, 2):
        d = ops.ops_monitor_once(
            state_dir=state_dir, collect_fn=lambda: healthy_off,
            http_probe_fn=lambda port: {"ok": False, "status": 0, "latency_ms": 1, "error": "refused"},
            launcher_fn=lambda: [], ctl_fn=lambda uid: {"ok": False},
            deps_fn=lambda: {"ok": True, "missing": []},
            conf_fn=lambda: {"user": pwd.getpwuid(os.getuid()).pw_name}, now=3100 + n * 30)
    assert "panel_http" in d["alerts_active"]
    assert any(e["rule"] == "panel_http" and e["kind"] == "alert" for e in d["events"])


def test_monitor_hard_deps_alerts_during_maintenance(tmp_path, monkeypatch):
    ops, state_dir, healthy = _fake_monitor_setup(tmp_path, monkeypatch)
    ops.set_maintenance(3600, "upgrade", state_dir=state_dir)
    d = ops.ops_monitor_once(
        state_dir=state_dir, collect_fn=lambda: healthy,
        http_probe_fn=lambda port: {"ok": True, "status": 200, "latency_ms": 1},
        launcher_fn=lambda: [1],
        ctl_fn=lambda uid: {"ok": True, "page": "home"},
        deps_fn=lambda: {"ok": False, "missing": ["mpv"]},
        conf_fn=lambda: {"user": pwd.getpwuid(os.getuid()).pw_name}, now=4000)
    assert any(e["rule"] == "deps_hard" for e in d["events"])
    assert "deps_hard" in d["alerts_active"]


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_install_and_upgrade_scripts_wired():
    upgrade_init = open(os.path.join(ROOT, "cmd", "upgrade_init"), encoding="utf-8").read()
    assert "ops_snapshot.py" in upgrade_init and "--trigger upgrade" in upgrade_init
    assert "maintenance.json" in upgrade_init
    upgrade_cb = open(os.path.join(ROOT, "cmd", "upgrade_callback"), encoding="utf-8").read()
    assert "panel.start_monitor_timer()" in upgrade_cb
    install_cb = open(os.path.join(ROOT, "cmd", "install_callback"), encoding="utf-8").read()
    assert "maintenance.json" in install_cb
    setup = open(os.path.join(ROOT, "cmd", "privileged_setup.sh"), encoding="utf-8").read()
    assert "fnos-tv-monitor.service" in setup and "fnos-tv-monitor.timer" in setup
    pkg = os.path.join(ROOT, "app", "packaging")
    assert os.path.isfile(os.path.join(pkg, "fnos-tv-monitor.service"))
    assert os.path.isfile(os.path.join(pkg, "fnos-tv-monitor.timer"))
    panel_src = open(os.path.join(ROOT, "app", "server", "panel.py"), encoding="utf-8").read()
    assert '"panel_ops"' in panel_src and '"ops-monitor"' in panel_src
    rel = open(os.path.join(ROOT, "tools", "release_check.sh"), encoding="utf-8").read()
    assert "release-${VERSION}.txt" in rel and "fnos-desktop-prev" in rel