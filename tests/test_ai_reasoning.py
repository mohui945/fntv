"""AI 思考强度：默认关闭、请求体带上、上游不认时自动摘掉。"""
import io
import json
import os
import sys
import urllib.error

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app", "server"))

import ai_bridge  # noqa: E402


class Resp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _conf(tmp_path, **kw):
    base = {"base": "https://api.example.com/v1", "key": "sk-test",
            "model": "deepseek-flash", "search": "0",
            "key_host": "api.example.com"}
    base.update(kw)
    body = "# 测试用\n" + "".join("%s=%s\n" % (k, v) for k, v in base.items())
    (tmp_path / "ai.conf").write_text(body, encoding="utf-8")
    return body


@pytest.fixture()
def confdir(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_bridge, "_conf_dir", str(tmp_path))
    _conf(tmp_path)
    return tmp_path


def test_default_is_off(confdir):
    """老配置里没有 reasoning 这行时，默认关闭思考。"""
    assert ai_bridge.load_config()["reasoning"] == "off"
    assert ai_bridge.think_level() == "off"


def test_bad_value_falls_back_to_off(confdir):
    (confdir / "ai.conf").write_text("reasoning=超级高\n", encoding="utf-8")
    assert ai_bridge.think_level() == "off"
    (confdir / "ai.conf").write_text("reasoning=HIGH\n", encoding="utf-8")
    assert ai_bridge.think_level() == "high"


def test_thinking_fields():
    assert ai_bridge._thinking_fields("low") == {"reasoning_effort": "low"}
    assert ai_bridge._thinking_fields("medium") == {"reasoning_effort": "medium"}
    assert ai_bridge._thinking_fields("high") == {"reasoning_effort": "high"}
    assert ai_bridge._thinking_fields("off") == {"thinking": {"type": "disabled"}}
    assert ai_bridge._thinking_fields("off", gateway=True) == {
        "reasoning": {"enabled": False}}
    assert ai_bridge._thinking_fields("auto") == {}
    assert ai_bridge._thinking_fields("乱写") == {"thinking": {"type": "disabled"}}


def test_save_roundtrip_and_validate(confdir):
    ai_bridge.save_config({"reasoning": "high"})
    assert ai_bridge.load_config()["reasoning"] == "high"
    ai_bridge.save_config({"reasoning": "胡来"})
    assert ai_bridge.load_config()["reasoning"] == "off"


def test_status_exposes_reasoning(confdir):
    assert ai_bridge.status()["reasoning"] == "off"


def test_ask_sends_low_effort(confdir, monkeypatch):
    ai_bridge.save_config({"reasoning": "low"})
    bodies = []

    def fake_urlopen(req, timeout=None, context=None):
        bodies.append(json.loads(req.data.decode()))
        return Resp(json.dumps(
            {"choices": [{"message": {"content": "好"}}]}).encode())

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    ok, text, meta = ai_bridge.ask("你好")
    assert ok and text == "好"
    assert bodies[0]["reasoning_effort"] == "low"
    assert "thinking" not in bodies[0]
    assert meta["reasoning"] == "low"


def test_ask_off_sends_thinking_disabled(confdir, monkeypatch):
    (confdir / "ai.conf").write_text(
        "base=https://api.example.com/v1\nkey=sk-test\nmodel=m\n"
        "search=0\nkey_host=api.example.com\nreasoning=off\n",
        encoding="utf-8")
    bodies = []

    def fake_urlopen(req, timeout=None, context=None):
        bodies.append(json.loads(req.data.decode()))
        return Resp(json.dumps(
            {"choices": [{"message": {"content": "好"}}]}).encode())

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    ok, _text, _meta = ai_bridge.ask("你好")
    assert ok
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in bodies[0]


def test_ask_drops_think_arg_when_upstream_rejects_it(confdir, monkeypatch):
    """老网关把 reasoning_effort 当未知字段整单退回时，要能摘掉重发。"""
    ai_bridge.save_config({"reasoning": "low"})
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        body = json.loads(req.data.decode())
        calls.append(body)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {},
                io.BytesIO(b'{"error":"unknown field reasoning_effort"}'))
        return Resp(json.dumps(
            {"choices": [{"message": {"content": "好"}}]}).encode())

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    ok, text, meta = ai_bridge.ask("你好")
    assert ok and text == "好"
    assert len(calls) == 2
    assert "reasoning_effort" in calls[0]
    assert "reasoning_effort" not in calls[1]
    assert meta["reasoning"] == "auto"
