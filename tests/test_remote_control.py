"""遥控器设备管理：编号/别名、应用分组权限、显示开关、可用时段。"""
import importlib.util
import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "app", "server", "tv_remote_agent.py")


def _agent():
    spec = importlib.util.spec_from_file_location("tv_remote_agent_ctl_t", AGENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _prep(tmp_path, monkeypatch, cfg=None):
    a = _agent()
    monkeypatch.setattr(a, "PAIRED_IPS_FILE", str(tmp_path / "paired-ips.json"))
    monkeypatch.setattr(a, "CONTROL_FILE", str(tmp_path / "remote-control.json"))
    monkeypatch.setattr(a, "PAIR_FILE", str(tmp_path / "pair"))
    monkeypatch.setattr(a, "PAIR_MARKER", str(tmp_path / "paired"))
    monkeypatch.setattr(a, "_AGENT_STARTED", 0)
    a._PAIR_FAILS.clear()
    a._TOUCH_AT.clear()
    if cfg is not None:
        with open(a.CONTROL_FILE, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False)
    return a


def test_migrates_paired_ips_and_numbers_devices(tmp_path, monkeypatch):
    a = _prep(tmp_path, monkeypatch)
    with open(a.PAIRED_IPS_FILE, "w", encoding="utf-8") as fh:
        json.dump([{"ip": "192.168.0.10", "at": time.time()},
                   {"ip": "192.168.0.11", "at": time.time()}], fh)
    cfg = a._control_load()
    assert [d["num"] for d in cfg["devices"]] == [1, 2]
    assert len({d["token"] for d in cfg["devices"]}) == 2
    dev = a._remember_device("192.168.0.12")
    assert dev["num"] == 3
    with open(a.CONTROL_FILE, encoding="utf-8") as fh:
        saved = json.load(fh)
    assert os.path.getsize(a.CONTROL_FILE) > 0
    assert (os.stat(a.CONTROL_FILE).st_mode & 0o777) == 0o600
    assert len(saved["devices"]) == 3


def test_schedule_window_and_overnight(tmp_path, monkeypatch):
    a = _prep(tmp_path, monkeypatch)
    base = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))
    day = time.localtime(base).tm_wday + 1
    dev = {"schedule": {"enabled": True, "days": [day],
                        "start": "11:00", "end": "13:00"}}
    assert a._device_schedule_ok(dev, base) is True
    dev2 = {"schedule": {"enabled": True, "days": [day],
                         "start": "13:00", "end": "15:00"}}
    assert a._device_schedule_ok(dev2, base) is False
    dev3 = {"schedule": {"enabled": True, "days": [day],
                         "start": "23:00", "end": "02:00"}}
    late = time.mktime((2026, 6, 15, 23, 30, 0, 0, 0, -1))
    early = time.mktime((2026, 6, 15, 1, 0, 0, 0, 0, -1))
    assert a._device_schedule_ok(dev3, late) is True
    assert a._device_schedule_ok(dev3, early) is False   # 前一天（周日）不在允许日


def test_blocked_group_and_app(tmp_path, monkeypatch):
    cfg = {"next_id": 2, "groups": [{"id": "g1", "name": "儿童", "apps": ["红果TV", "直播"]}],
           "devices": [{"id": "d1", "num": 1, "ip": "192.168.0.10", "token": "tok1",
                        "blocked_groups": ["g1"], "blocked_apps": ["游戏"],
                        "show_status": True}]}
    a = _prep(tmp_path, monkeypatch, cfg)
    dev = a._device_by_token("tok1")
    assert dev and dev["num"] == 1
    assert a._device_app_allowed(dev, "红果TV") is False
    assert a._device_app_allowed(dev, "直播") is False
    assert a._device_app_allowed(dev, "游戏") is False
    assert a._device_app_allowed(dev, "音乐TV") is True


def _server(a, token="global-token"):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), a.Handler)
    srv.token = token
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _post(port, body, headers=None):
    req = urllib.request.Request(
        "http://127.0.0.1:%d/cmd" % port,
        data=json.dumps(body).encode(),
        headers=dict({"Content-Type": "application/json"}, **(headers or {})),
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_state_hides_or_shows_tv_and_enforces_policy(tmp_path, monkeypatch):
    out_of_window = {"enabled": True, "days": [1, 2, 3, 4, 5, 6, 7],
                     "start": "00:00", "end": "00:01"}
    cfg = {"next_id": 3,
           "groups": [{"id": "g1", "name": "儿童", "apps": ["直播"]}],
           "devices": [
               {"id": "d1", "num": 1, "ip": "127.0.0.1", "token": "tok-show",
                "show_status": True, "blocked_groups": [], "blocked_apps": [],
                "schedule": {"enabled": False}},
               {"id": "d2", "num": 2, "ip": "127.0.0.2", "token": "tok-hide",
                "show_status": False, "blocked_groups": ["g1"], "blocked_apps": ["游戏"],
                "schedule": {"enabled": False}},
               {"id": "d3", "num": 3, "ip": "127.0.0.3", "token": "tok-time",
                "show_status": True, "blocked_groups": [], "blocked_apps": [],
                "schedule": out_of_window},
           ]}
    a = _prep(tmp_path, monkeypatch, cfg)
    monkeypatch.setattr(a, "_ctl", lambda req, timeout=3.0: (
        True, {"ok": True, "page": "web",
               "status": {"mode": "app", "page": "web", "app": "红果TV",
                          "content": "第 3 集", "playing": True}}))
    srv = _server(a)
    port = srv.server_address[1]
    try:
        code, got = _post(port, {"t": "state"}, {"X-Tv-Token": "tok-show"})
        assert code == 200 and got["ok"] is True, got
        assert got["device_num"] == 1 and got["show_status"] is True
        assert got["tv_state"]["app"] == "红果TV" and got["tv_state"]["content"] == "第 3 集"
        assert got["available"] is True

        code, got = _post(port, {"t": "state"}, {"X-Tv-Token": "tok-hide"})
        assert code == 200 and got["show_status"] is False
        assert got.get("tv_state") == {} and "status" not in got

        code, got = _post(port, {"t": "open", "name": "直播"}, {"X-Tv-Token": "tok-hide"})
        assert code == 200 and got["ok"] is False and got["error"] == "app_forbidden", got
        code, got = _post(port, {"t": "open", "name": "音乐TV"}, {"X-Tv-Token": "tok-hide"})
        assert got["ok"] is True or got.get("error") != "app_forbidden"

        code, got = _post(port, {"t": "key", "k": "up"}, {"X-Tv-Token": "tok-time"})
        assert got["ok"] is False and got["error"] == "outside_schedule", got
        code, got = _post(port, {"t": "state"}, {"X-Tv-Token": "tok-time"})
        assert got["ok"] is True and got["available"] is False
    finally:
        srv.shutdown()
        srv.server_close()
