"""二次识别（语音没落到操作时交给助手）的解析单测。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app", "server"))

import ai_bridge  # noqa: E402


def test_parse_command_plain():
    assert ai_bridge._parse_route('{"cmd":"打开红果短剧"}') == {
        "kind": "command", "text": "打开红果短剧"}


def test_parse_command_code_fence():
    body = '```json\n{"command": "播放周杰伦的歌"}\n```'
    assert ai_bridge._parse_route(body) == {
        "kind": "command", "text": "播放周杰伦的歌"}


def test_parse_answer():
    body = '{"answer":"成都今天多云，12 度。"}'
    assert ai_bridge._parse_route(body) == {
        "kind": "answer", "text": "成都今天多云，12 度。"}


def test_parse_prose_around_json():
    body = '好的，{"cmd":"音量五十"}'
    assert ai_bridge._parse_route(body)["text"] == "音量五十"


def test_parse_plain_text_is_none():
    assert ai_bridge._parse_route("今天有点冷，多穿点。") is None
    assert ai_bridge._parse_route("") is None
    assert ai_bridge._parse_route("{不是 json}") is None


def test_route_payload_falls_back_to_answer(monkeypatch):
    monkeypatch.setattr(ai_bridge, "ask",
                        lambda *a, **k: (True, "随便说一句", {"seconds": 1.2}))
    ok, payload, meta = ai_bridge.route("你叫什么")
    assert ok and payload["kind"] == "answer"
    assert payload["text"] == "随便说一句"


def test_route_payload_command(monkeypatch):
    monkeypatch.setattr(ai_bridge, "ask",
                        lambda *a, **k: (True, '{"cmd":"回桌面"}', {}))
    ok, payload, _meta = ai_bridge.route("退回去")
    assert ok and payload == {"kind": "command", "text": "回桌面"}


def test_route_failure(monkeypatch):
    monkeypatch.setattr(ai_bridge, "ask",
                        lambda *a, **k: (False, "还没填接口地址", {}))
    ok, payload, _meta = ai_bridge.route("随便")
    assert not ok and payload["kind"] == "error"


def test_route_music_context_tells_model_bare_title_is_song(monkeypatch):
    seen = {}

    def fake_ask(prompt, **kwargs):
        seen["prompt"] = prompt
        seen["sys_prompt"] = kwargs.get("sys_prompt") or ""
        seen["search"] = kwargs.get("search")
        seen["use_history"] = kwargs.get("use_history")
        return True, '{"cmd":"播放算你狠"}', {}

    monkeypatch.setattr(ai_bridge, "ask", fake_ask)
    ok, payload, _meta = ai_bridge.route("算你狠", context="music")
    assert ok and payload == {"kind": "command", "text": "播放算你狠"}
    assert "音乐 TV" in seen["sys_prompt"]
    assert "播放<用户原话>" in seen["sys_prompt"]
    assert seen["prompt"] == "算你狠"
    assert seen["search"] is False and seen["use_history"] is False


def test_route_without_music_context_keeps_original_prompt(monkeypatch):
    seen = {}

    def fake_ask(prompt, **kwargs):
        seen["sys_prompt"] = kwargs.get("sys_prompt") or ""
        return True, '{"answer":"你好"}', {}

    monkeypatch.setattr(ai_bridge, "ask", fake_ask)
    ok, payload, _meta = ai_bridge.route("你好")
    assert ok and payload == {"kind": "answer", "text": "你好"}
    assert "补充上下文" not in seen["sys_prompt"]
