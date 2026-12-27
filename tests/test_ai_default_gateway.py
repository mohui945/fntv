"""默认 AI 接口（Kilo 网关）：2 小时测速选稳定模型、关闭/自定义后停工、默认关思考。"""
import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app", "server"))

import ai_bridge  # noqa: E402


class Resp:
    def __init__(self, body, headers=None):
        self._body = body
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture()
def confdir(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_bridge, "_conf_dir", str(tmp_path))
    monkeypatch.setattr(ai_bridge, "_monitor_enabled", False)
    monkeypatch.setattr(ai_bridge, "_gw_testing", False)
    return tmp_path


def _write_state(tmp_path, **kw):
    state = {"base": ai_bridge.DEFAULT_GATEWAY_BASE, "model": "fast-model",
             "ms": 800, "tested_at": int(ai_bridge.time.time()), "error": ""}
    state.update(kw)
    (tmp_path / "ai_gateway.json").write_text(json.dumps(state), encoding="utf-8")


def test_empty_config_defaults_to_gateway_and_no_thinking(confdir):
    cfg = ai_bridge.load_config()
    assert cfg["api_mode"] == "default"
    assert ai_bridge.think_level(cfg) == "off"
    st = ai_bridge.status()
    assert st["api_mode"] == "default"
    assert st["base"] == ai_bridge.DEFAULT_GATEWAY_BASE
    assert st["configured"] is False
    assert st["reasoning"] == "off"
    assert "测速" in st["error"]


def test_switch_modes_keeps_custom_fields(confdir):
    ai_bridge.save_config({"api_mode": "custom", "base": "https://x.example/v1",
                           "key": "sk-test", "model": "custom-m"})
    ai_bridge.save_config({"api_mode": "default"})
    cfg = ai_bridge.load_config()
    assert cfg["api_mode"] == "default"
    assert cfg["base"] == "https://x.example/v1"
    assert cfg["model"] == "custom-m"
    assert cfg["key"] == "sk-test"
    _write_state(confdir)
    st = ai_bridge.status()
    assert st["base"] == ai_bridge.DEFAULT_GATEWAY_BASE
    assert st["model"] == "fast-model"
    assert st["custom_base"] == "https://x.example/v1"
    assert st["custom_model"] == "custom-m"


def test_ask_uses_gateway_model_and_gateway_thinking_off(confdir, monkeypatch):
    (confdir / "ai.conf").write_text(
        "api_mode=default\nenabled=1\nsearch=0\nkey=sk-custom\n"
        "base=https://custom.example/v1\nmodel=custom-m\n", encoding="utf-8")
    _write_state(confdir, model="fast-model")
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append((req.full_url, dict(req.headers), json.loads(req.data.decode())))
        return Resp(json.dumps(
            {"choices": [{"message": {"content": "[mood:calm] 你好"}}]}).encode())

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    ok, text, meta = ai_bridge.ask("你好", use_history=False)
    assert ok and "你好" in text
    url, headers, body = calls[0]
    assert url == ai_bridge.DEFAULT_GATEWAY_BASE + "/v1/chat/completions"
    assert body["model"] == "fast-model"
    assert body["reasoning"] == {"enabled": False}
    assert "thinking" not in body
    assert not any(k.lower() == "authorization" for k in headers)
    assert meta["reasoning"] == "off"


def test_speedtest_picks_fastest_working_model(confdir, monkeypatch):
    ai_bridge.save_config({"api_mode": "default"})
    monkeypatch.setattr(ai_bridge, "_default_candidates",
                        lambda: ["slow", "fast", "think", "fail"])
    fake = {
        "slow": {"ok": True, "ms": 2000, "error": ""},
        "fast": {"ok": True, "ms": 900, "error": ""},
        "think": {"ok": False, "ms": 500, "error": "模型强制思考"},
        "fail": {"ok": False, "ms": 100, "error": "HTTP 429"},
    }

    def fake_probe(model, timeout=ai_bridge.DEFAULT_PROBE_TIMEOUT):
        return dict(model=model, preview="你好", **fake[model])

    monkeypatch.setattr(ai_bridge, "_probe_gateway_model", fake_probe)
    st = ai_bridge.run_default_speedtest()
    assert st["model"] == "fast"
    assert st["next_at"] - st["tested_at"] == ai_bridge.DEFAULT_TEST_INTERVAL
    saved = ai_bridge.load_gateway_state()
    assert saved["model"] == "fast" and saved["ms"] == 900


def test_speedtest_keeps_previous_stable_model(confdir, monkeypatch):
    ai_bridge.save_config({"api_mode": "default"})
    now = int(ai_bridge.time.time())
    _write_state(confdir, model="old-stable", ms=1000, tested_at=now - 10)
    monkeypatch.setattr(ai_bridge, "_default_candidates",
                        lambda: ["fast", "old-stable"])
    fake = {"fast": {"ok": True, "ms": 800, "error": ""},
            "old-stable": {"ok": True, "ms": 900, "error": ""}}
    monkeypatch.setattr(ai_bridge, "_probe_gateway_model",
                        lambda model, timeout=0: dict(model=model, **fake[model]))
    st = ai_bridge.run_default_speedtest()
    assert st["model"] == "old-stable"


def test_inactive_default_does_no_activity(confdir, monkeypatch):
    calls = {"models": 0, "probe": 0}

    def fake_candidates():
        calls["models"] += 1
        return ["m"]

    def fake_probe(model, timeout=0):
        calls["probe"] += 1
        return {"model": model, "ok": True, "ms": 10, "error": ""}

    monkeypatch.setattr(ai_bridge, "_default_candidates", fake_candidates)
    monkeypatch.setattr(ai_bridge, "_probe_gateway_model", fake_probe)
    ai_bridge.save_config({"api_mode": "custom", "base": "https://x.example/v1",
                           "model": "m"})
    assert ai_bridge.run_default_speedtest() is None
    ai_bridge.save_config({"api_mode": "default", "enabled": "0"})
    assert ai_bridge.run_default_speedtest() is None
    assert calls == {"models": 0, "probe": 0}


def test_switching_to_custom_discards_running_test(confdir, monkeypatch):
    ai_bridge.save_config({"api_mode": "default"})
    monkeypatch.setattr(ai_bridge, "_default_candidates", lambda: ["a", "b"])

    def fake_probe(model, timeout=0):
        ai_bridge.save_config({"api_mode": "custom",
                               "base": "https://x.example/v1", "model": "m"})
        return {"model": model, "ok": True, "ms": 500, "error": ""}

    monkeypatch.setattr(ai_bridge, "_probe_gateway_model", fake_probe)
    assert ai_bridge.run_default_speedtest() is None
    assert not (confdir / "ai_gateway.json").exists()


def test_probe_rejects_model_that_still_thinks(confdir, monkeypatch):
    body = {"choices": [{"message": {"content": "你好",
                                     "reasoning": "想一下"}}],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 12}}}
    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen",
                        lambda req, timeout=None, context=None:
                        Resp(json.dumps(body).encode()))
    r = ai_bridge._probe_gateway_model("m")
    assert r["ok"] is False and "思考" in r["error"]


def test_probe_accepts_fast_reply_without_thinking(confdir, monkeypatch):
    body = {"choices": [{"message": {"content": "你好"}}],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 0}}}
    seen = []

    def fake_urlopen(req, timeout=None, context=None):
        seen.append(json.loads(req.data.decode()))
        return Resp(json.dumps(body).encode())

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    r = ai_bridge._probe_gateway_model("m")
    assert r["ok"] is True and r["error"] == ""
    assert seen[0]["reasoning"] == {"enabled": False}


def test_candidate_filter_excludes_routers_and_non_chat():
    data = {"data": [
        {"id": "kilo-auto/free", "isFree": True},
        {"id": "openrouter/free", "isFree": True},
        {"id": "upstage/solar-mini-4-5-free", "isFree": True,
         "architecture": {"output_modalities": ["text"]}},
        {"id": "paid/model", "isFree": False},
        {"id": "scaledown/toolcall:free", "isFree": True},
        {"id": "google/lyria-4", "isFree": True},
    ]}
    assert ai_bridge._gateway_model_ids(data) == ["upstage/solar-mini-4-5-free"]
