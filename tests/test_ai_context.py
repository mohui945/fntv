"""AI 助手的角色/记忆/上下文：由内置 AI Character Engine 维护。

锁住四件事：
1. 对话走 CharacterCompanion，角色档案和 32K 上下文预算来自引擎；
2. 多轮历史由引擎状态持久化，不再写旧 ai-history.json；
3. 上下文超过 32K 预算时引擎丢弃旧历史并给出压缩标记；
4. 清空对话会清掉引擎记忆目录，旧历史接口仍保持兼容。
"""
import io
import json
import os
import sys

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


@pytest.fixture()
def confdir(tmp_path, monkeypatch):
    ai_bridge.shutdown_engine()
    monkeypatch.setattr(ai_bridge, "_conf_dir", str(tmp_path))
    monkeypatch.setattr(ai_bridge, "_monitor_enabled", False)
    monkeypatch.setattr(ai_bridge, "ENGINE_BACKGROUND_WORKERS", ())
    (tmp_path / "ai.conf").write_text(
        "api_mode=custom\nenabled=1\nsearch=0\nreasoning=off\n"
        "base=https://api.example/v1\nkey=sk-test\nmodel=ctx-model\n"
        "key_host=api.example\n",
        encoding="utf-8")
    yield tmp_path
    ai_bridge.shutdown_engine()


def _answer(content, usage=None):
    body = {"choices": [{"message": {"content": content}}]}
    if usage:
        body["usage"] = usage
    return Resp(json.dumps(body).encode("utf-8"))


def test_character_engine_handles_persona_and_state(confdir, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(json.loads(req.data.decode("utf-8")))
        return _answer("[mood:happy] 记得", usage={
            "prompt_tokens": 21, "completion_tokens": 2, "total_tokens": 23})

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    ok, text, meta = ai_bridge.ask("刚才说到哪了？")
    assert ok and text == "记得"
    assert meta["engine"] == ai_bridge.ENGINE_ID
    assert meta["mood"] == "happy"
    assert meta["context"]["limit"] == ai_bridge.CONTEXT_MAX_TOKENS == 32768
    assert meta["context"]["tokens"] <= ai_bridge.CONTEXT_MAX_TOKENS
    assert meta["usage"]["prompt"] == 21 and meta["usage"]["completion"] == 2
    sent = calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert "豆芽" in sent[0]["content"] and "Character description" in sent[0]["content"]
    assert "[mood:happy]" in sent[0]["content"]
    assert sent[-1] == {"role": "user", "content": "刚才说到哪了？"}
    # 引擎状态落盘在 @appconf/ai_character/ 下，且存进历史的回复不带情绪标签。
    assert (confdir / "ai_character" / "state.json").exists()
    mech = confdir / "ai_character"
    assert any(p.name.endswith(".json") for p in mech.iterdir())


def test_multi_turn_history_comes_from_engine(confdir, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        body = json.loads(req.data.decode("utf-8"))
        calls.append(body)
        return _answer("[mood:calm] 嗯")

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    assert ai_bridge.ask("第一句话")[0]
    ok, _text, meta = ai_bridge.ask("第二句话")
    assert ok and meta["turns"] >= 1
    sent = calls[-1]["messages"]
    assert sent[0]["role"] == "system" and sent[0]["content"].startswith("You are 豆芽.")
    assert sent[-1] == {"role": "user", "content": "第二句话"}
    contents = [(m["role"], m["content"]) for m in sent[1:]]
    assert ("user", "第一句话") in contents
    assert ("assistant", "嗯") in contents               # 已剥掉情绪标签
    assert not (confdir / "ai-history.json").exists()    # 不再写旧历史文件


def test_over_32k_budget_trims_older_history(confdir, monkeypatch):
    def fake_urlopen(req, timeout=None, context=None):
        return _answer("[mood:calm] " + "嗯" * 20)

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    compressed_once = False
    for i in range(12):
        ok, _text, meta = ai_bridge.ask(("第%d轮" % i) + "话" * 4000)
        assert ok
        cx = meta["context"]
        assert cx["limit"] == ai_bridge.CONTEXT_MAX_TOKENS
        assert cx["tokens"] <= ai_bridge.CONTEXT_MAX_TOKENS
        if cx["compressed"]:
            compressed_once = True
            assert cx["summarized"] > 0
    assert compressed_once, "超过 32K 预算后应丢弃较早历史"
    assert all(cx["tokens"] <= ai_bridge.CONTEXT_MAX_TOKENS for cx in [
        ai_bridge.ask("最后一句")[2]["context"]])


def test_custom_prompt_overrides_builtin_persona(confdir, monkeypatch):
    (confdir / "ai.conf").write_text(
        "api_mode=custom\nenabled=1\nsearch=0\nreasoning=off\n"
        "base=https://api.example/v1\nkey=sk-test\nmodel=ctx-model\n"
        "key_host=api.example\nprompt=用一个爱吐槽的电视管家口吻回答。\n",
        encoding="utf-8")
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(json.loads(req.data.decode("utf-8")))
        return _answer("行吧")

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    ok, text, _meta = ai_bridge.ask("你好")
    assert ok and text == "行吧"
    sys_prompt = calls[0]["messages"][0]["content"]
    assert "爱吐槽的电视管家" in sys_prompt
    assert "不装可爱" not in sys_prompt


def test_clear_history_drops_engine_memory_and_legacy_file(confdir, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(json.loads(req.data.decode("utf-8")))
        return _answer("嗯")

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake_urlopen)
    assert ai_bridge.ask("记住这句话")[0]
    assert (confdir / "ai_character").exists()
    ai_bridge.clear_history()
    assert not (confdir / "ai_character").exists()
    assert ai_bridge._load_history_state() == {"summary": "", "messages": []}
    assert ai_bridge.ask("重新开始")[0]
    # 清空后第一轮不应再带旧对话。
    roles = [m["role"] for m in calls[-1]["messages"]]
    assert roles == ["system", "user"]
    assert calls[-1]["messages"][-1]["content"] == "重新开始"


def test_engine_error_is_human_readable(confdir, monkeypatch):
    def fail(req, timeout=None, context=None):
        raise ai_bridge.urllib.error.HTTPError(
            req.full_url, 500, "server error", {}, io.BytesIO(b"boom"))

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fail)
    ok, text, meta = ai_bridge.ask("你好")
    assert ok is False and "HTTP 500" in text and "Traceback" not in text
    assert meta.get("seconds") is not None


def test_legacy_history_helpers_kept_for_compat(confdir):
    msgs = [{"role": "user", "content": "旧消息", "ts": 1.0},
            {"role": "assistant", "content": "旧回答", "ts": 2.0}]
    ai_bridge._save_history_state({"summary": "旧摘要", "messages": msgs})
    assert len(ai_bridge.load_history(now=10 ** 12)) == 2
    ai_bridge.clear_history()
    assert ai_bridge._load_history_state() == {"summary": "", "messages": []}
