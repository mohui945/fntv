#!/usr/bin/env python3
# coding: utf-8
"""P1/P2 运维监控补齐：状态历史、计数、公开摘要、Webhook、结构化步骤、指标与自动回滚开关。"""

import pytest
import json
import os
import pwd
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

import panel  # noqa: E402


def _setup(tmp_path, monkeypatch):
    ops = panel._PARTS["panel_ops"]
    state_dir = str(tmp_path / "monitor")
    uname = pwd.getpwuid(os.getuid()).pw_name
    monkeypatch.setenv("FNOS_TV_STOP_MARKER", str(tmp_path / "no-stopped-marker"))
    monkeypatch.setattr(ops, "_desktop_uid", lambda conf: (1000, uname))
    healthy = {
        "version": "2.7.117", "systemd_ok": True, "lightdm_active": True,
        "lightdm_enabled": True, "lightdm_state": "active",
        "sessions": [{"user": uname, "uid": "1000"}],
        "running_de": "tv", "de_ready": True, "tv_launcher_ready": True,
        "audio_ready": True, "audio_sinks": [{}], "deps": {"ok": True, "missing": []},
        "install": {"state": "done", "step": "", "error": ""},
        "conf": {"panel_pwd": "SECRET_MUST_NOT_APPEAR"},
    }
    return ops, state_dir, healthy, uname


def _run(ops, state_dir, healthy, uname, **kw):
    args = dict(
        state_dir=state_dir,
        collect_fn=kw.pop("collect_fn", lambda: healthy),
        http_probe_fn=kw.pop("http_probe_fn",
                             lambda port: {"ok": True, "status": 200, "latency_ms": 1, "error": ""}),
        launcher_fn=kw.pop("launcher_fn", lambda: [100]),
        ctl_fn=kw.pop("ctl_fn", lambda uid: {"ok": True, "page": "home", "latency_ms": 2,
                                             "native": False, "busy_voice": False}),
        deps_fn=kw.pop("deps_fn", lambda: {"ok": True, "missing": []}),
        conf_fn=kw.pop("conf_fn", lambda: {"user": uname, "autostart": "1"}),
    )
    args.update(kw)
    return ops.ops_monitor_once(**args)


def test_history_public_metrics_and_counters(tmp_path, monkeypatch):
    ops, state_dir, healthy, uname = _setup(tmp_path, monkeypatch)
    d1 = _run(ops, state_dir, healthy, uname, now=1000)
    assert "session_lost" in d1["checks"] and d1["checks"]["session_lost"]["ok"] is True
    # 同一 PID 不重复计重启，PID 换掉才 +1；语音从健康到异常也计一次
    _run(ops, state_dir, healthy, uname, now=1030)
    _run(ops, state_dir, healthy, uname, now=1060, launcher_fn=lambda: [200],
         ctl_fn=lambda uid: {"ok": True, "page": "home", "latency_ms": 2,
                             "wake": {"running": False}, "asr": {"running": True}})
    state = json.loads(open(os.path.join(state_dir, "monitor_state.json"), encoding="utf-8").read())
    assert state["counters"]["launcher_restarts_total"] == 1
    assert state["counters"]["voice_failures_total"] == 1
    hist = [json.loads(x) for x in open(os.path.join(state_dir, "status.jsonl"), encoding="utf-8") if x.strip()]
    assert len(hist) == 3
    for key in ("ts", "version", "systemd_ok", "lightdm_state", "sessions_count",
                "launcher_ready", "de_ready", "audio_ready", "deps_hard_missing",
                "install_state", "disk_free_pct", "ctl_page", "failed", "alerts_active"):
        assert key in hist[-1]
    pub = json.loads(open(os.path.join(state_dir, "ops_public.json"), encoding="utf-8").read())
    assert pub["counters"]["launcher_restarts_total"] == 1
    assert pub["history"] and pub["history"][-1]["version"] == "2.7.117"
    assert "SECRET_MUST_NOT_APPEAR" not in json.dumps(pub, ensure_ascii=False)
    metrics = open(os.path.join(state_dir, "metrics.prom"), encoding="utf-8").read()
    assert "fntv_monitor_up 1" in metrics
    assert 'fntv_alert_active{rule="launcher"} 0' in metrics
    assert "fntv_launcher_restarts_total 1" in metrics


def test_install_failed_and_session_lost_counters(tmp_path, monkeypatch):
    ops, state_dir, healthy, uname = _setup(tmp_path, monkeypatch)
    bad_install = dict(healthy, install={"state": "failed", "step": "step7", "error": "boom"})
    d = _run(ops, state_dir, healthy, uname, collect_fn=lambda: bad_install, now=2000)
    assert "install_failed" in d["alerts_active"]
    assert d["counters"]["install_failed_total"] == 1
    assert d["counters"]["alerts_total"] >= 1
    # 会话丢失需要连续两次；用户主动停止标记存在时不告警
    off = dict(healthy, lightdm_active=False, lightdm_state="inactive", sessions=[])
    _run(ops, state_dir, healthy, uname, collect_fn=lambda: off, now=2030)
    d2 = _run(ops, state_dir, healthy, uname, collect_fn=lambda: off, now=2060)
    assert "session_lost" in d2["alerts_active"]
    assert d2["counters"]["session_lost_total"] == 1
    marker = tmp_path / "stopped"
    marker.write_text("1\n", encoding="utf-8")
    monkeypatch.setenv("FNOS_TV_STOP_MARKER", str(marker))
    d3 = _run(ops, state_dir, healthy, uname, collect_fn=lambda: off, now=2090)
    assert d3["checks"]["session_lost"]["ok"] is True
    assert "session_lost" not in d3["alerts_active"]


def test_webhook_sent_for_new_events_and_failure_isolated(tmp_path, monkeypatch):
    ops, state_dir, healthy, uname = _setup(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(ops, "_post_webhook", lambda url, payload: (calls.append((url, payload)) or (True, "")))
    conf = {"user": uname, "autostart": "1", "ops_webhook_url": "https://hooks.example/secret-token"}
    # 连续两次 launcher 缺失 -> 第二次产生 alert
    _run(ops, state_dir, healthy, uname, conf_fn=lambda: conf, launcher_fn=lambda: [], now=3000)
    _run(ops, state_dir, healthy, uname, conf_fn=lambda: conf, launcher_fn=lambda: [], now=3030)
    assert calls and calls[-1][0] == "https://hooks.example/secret-token"
    assert calls[-1][1]["events"][0]["rule"] == "launcher"
    pub_raw = open(os.path.join(state_dir, "ops_public.json"), encoding="utf-8").read()
    st_raw = open(os.path.join(state_dir, "status.json"), encoding="utf-8").read()
    assert "secret-token" not in pub_raw and "secret-token" not in st_raw
    monkeypatch.setattr(ops, "_post_webhook", lambda url, payload: (False, "network_down"))
    d = _run(ops, state_dir, healthy, uname, conf_fn=lambda: conf, launcher_fn=lambda: [99], now=3060)
    assert d["webhook"]["last"]["last_ok"] is False
    assert d["webhook"]["last"]["last_error"] == "network_down"


def test_structured_steps_and_panel_config_security(tmp_path, monkeypatch):
    ops = panel._PARTS["panel_ops"]
    steps_path = str(tmp_path / "install_steps.json")
    monkeypatch.setattr(ops, "STEPS_PATH", steps_path)
    assert ops.record_step("upgrade", "snapshot", True, "ok")
    assert ops.record_step("upgrade", "gateway_fix", False, "failed")
    steps = ops.read_install_steps(path=steps_path, limit=10)
    assert [s["step"] for s in steps] == ["snapshot", "gateway_fix"]
    assert steps[1]["ok"] is False
    conf, err = panel.validate({"ops_webhook_url": "javascript:alert(1)"})
    assert conf is None and "Webhook" in err
    conf, err = panel.validate({"ops_webhook_url": "https://hooks.example/x?a=1"})
    assert err is None and conf["ops_webhook_url"].endswith("a=1")
    red = panel.redact_conf({**conf, "panel_pwd": "p", "nas_pass": "n"})
    assert red["ops_webhook_url"] == "" and red["ops_webhook_url_set"] is True
    assert panel.DEFAULTS["ops_auto_rollback"] == "0"
    assert panel.DEFAULTS["ops_auto_rollback_confirm"] == "0"
    # 面板静态页确实有告警条、历史与 Webhook 表单项
    static_src = open(os.path.join(ROOT, "app", "server", "panel_static.py"), encoding="utf-8").read()
    for token in ("opsAlert", "opsHist", "opsWebhook", "opsAutoRb", "opsAutoRbConfirm"):
        assert token in static_src


def test_auto_rollback_disabled_by_default_and_requires_confirm(tmp_path, monkeypatch):
    ops, state_dir, healthy, uname = _setup(tmp_path, monkeypatch)
    rb = tmp_path / "rollback"
    (rb / "2.7.116").mkdir(parents=True)
    (rb / "2.7.116" / "snapshot.json").write_text("{}", encoding="utf-8")
    marker = tmp_path / "restored"
    (rb / "rollback_restore.py").write_text(
        "import sys\nopen(%r,'w').write(' '.join(sys.argv))\n" % str(marker), encoding="utf-8")
    monkeypatch.setenv("FNOS_TV_ROLLBACK_ROOT", str(rb))
    fail_http = lambda port: {"ok": False, "status": 0, "latency_ms": 1, "error": "down"}
    # 默认关闭：连续 P0 也不调用恢复器
    for n in (1, 2):
        conf = {"user": uname, "autostart": "1"}
        _run(ops, state_dir, healthy, uname, conf_fn=lambda: conf,
             http_probe_fn=fail_http, now=4000 + n * 30)
    assert not marker.exists()
    # 只开开关没有二次确认，同样不调用
    set_maintenance = ops.clear_maintenance(state_dir=state_dir)
    assert set_maintenance is not None
    for n in (3, 4):
        conf = {"user": uname, "autostart": "1", "ops_auto_rollback": "1"}
        _run(ops, state_dir, healthy, uname, conf_fn=lambda: conf,
             http_probe_fn=fail_http, now=4000 + n * 30)
    assert not marker.exists()
    for n in (5, 6):
        conf = {"user": uname, "autostart": "1", "ops_auto_rollback": "1",
                "ops_auto_rollback_confirm": "1"}
        d = _run(ops, state_dir, healthy, uname, conf_fn=lambda: conf,
                 http_probe_fn=fail_http, now=4000 + n * 30)
    assert marker.exists() and "--restore-config" in marker.read_text(encoding="utf-8")
    assert d["auto_rollback"]["last"]["ok"] is True
    assert d["auto_rollback"]["last"]["package_rollback"] == "manual_app_center"
    alerts = [json.loads(x) for x in open(os.path.join(state_dir, "alerts.jsonl"),
                                          encoding="utf-8") if x.strip()]
    assert any(e.get("kind") == "rollback" for e in alerts)


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_record_step_cli_resolves_appdest_and_monitor_unit_writable(tmp_path, monkeypatch):
    import shutil
    import subprocess
    # 模拟装机目录：回调在 /var/apps/<app>/cmd，服务端在 TRIM_APPDEST/server
    appdest = tmp_path / "appcenter"
    (appdest / "server").mkdir(parents=True)
    shutil.copy(os.path.join(ROOT, "cmd", "record_step.py"), tmp_path / "record_step.py")
    shutil.copy(os.path.join(ROOT, "app", "server", "panel_ops.py"),
                appdest / "server" / "panel_ops.py")
    steps_path = str(tmp_path / "install_steps.json")
    env = dict(os.environ)
    env.update({"TRIM_APPDEST": str(appdest), "FNOS_TV_STEPS_FILE": steps_path})
    rc = subprocess.run([sys.executable, str(tmp_path / "record_step.py"),
                         "upgrade", "snapshot", "1", "ok"], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    assert rc.returncode == 0
    steps = json.loads(open(steps_path, encoding="utf-8").read())
    assert steps[-1]["stage"] == "upgrade" and steps[-1]["step"] == "snapshot"
    assert steps[-1]["ok"] is True and steps[-1]["detail"] == "ok"
    assert oct(os.stat(steps_path).st_mode & 0o777) == "0o644"
    # 就算面板模块缺失也能回退写同格式 JSON，不丢步骤
    os.unlink(str(appdest / "server" / "panel_ops.py"))
    rc = subprocess.run([sys.executable, str(tmp_path / "record_step.py"),
                         "upgrade", "callback_done", "0", "boom"], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    assert rc.returncode == 0
    steps = json.loads(open(steps_path, encoding="utf-8").read())
    assert steps[-1]["step"] == "callback_done" and steps[-1]["ok"] is False
    unit = open(os.path.join(ROOT, "app", "packaging", "fnos-tv-monitor.service"),
                encoding="utf-8").read()
    rw = [l for l in unit.splitlines() if l.startswith("ReadWritePaths=")]
    assert rw and "/usr/local/share/fnos-tv" in rw[0], "monitor 需可写公开摘要目录"
