"""AI 服务端搜索：DeepSeek 自带联网、可整体关闭、插件联网与之无关。"""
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
        self._body = body if isinstance(body, bytes) else \
            json.dumps(body, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _answer(text, calls=None, cites=None, usage=None):
    msg = {"role": "assistant", "content": text}
    if calls is not None:
        msg["server_tool_calls"] = calls
    if cites:
        msg["annotations"] = [{"type": "url_citation", "url_citation": c}
                              for c in cites]
    out = {"choices": [{"message": msg}]}
    if usage:
        out["usage"] = usage
    return out


@pytest.fixture()
def confdir(tmp_path, monkeypatch):
    body = ("base=https://api.deepseek.com\nkey=sk-test\nmodel=deepseek-flash\n"
            "search=1\nsearch_engine=auto\nreasoning=low\n"
            "key_host=api.deepseek.com\n")
    (tmp_path / "ai.conf").write_text(body, encoding="utf-8")
    monkeypatch.setattr(ai_bridge, "_conf_dir", str(tmp_path))
    return tmp_path


@pytest.fixture()
def sent(monkeypatch):
    """拦下发出去的请求体，按队列返回响应。"""
    box = {"payloads": [], "replies": []}

    def fake(req, timeout=None, context=None):
        box["payloads"].append(json.loads(req.data.decode("utf-8")))
        item = box["replies"].pop(0) if box["replies"] else _answer("好的")
        if isinstance(item, Exception):
            raise item
        return Resp(item)

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", fake)
    # 天气与本机检索不要真联网
    monkeypatch.setattr(ai_bridge, "_weather_line", lambda cfg, q: "")
    monkeypatch.setattr(ai_bridge, "_search_context", lambda cfg, q: ("", {"mode": "local"}))
    return box


def test_default_mode_is_server(confdir):
    assert ai_bridge.search_mode() == "server"
    assert ai_bridge.status()["search_mode"] == "server"


def test_old_conf_with_search_off_stays_off(confdir):
    """老配置只有 search=0 的人，升级后不该突然开始联网。"""
    (confdir / "ai.conf").write_text("base=https://x.com\nmodel=m\nsearch=0\n",
                                     encoding="utf-8")
    assert ai_bridge.search_mode() == "off"


def test_bad_mode_falls_back(confdir):
    (confdir / "ai.conf").write_text("search_mode=乱写\nsearch=1\n", encoding="utf-8")
    assert ai_bridge.search_mode() == "server"


def test_save_roundtrip(confdir):
    ai_bridge.save_config({"search_mode": "local", "enabled": "0"})
    cfg = ai_bridge.load_config()
    assert cfg["search_mode"] == "local" and cfg["enabled"] == "0"
    assert ai_bridge.enabled() is False
    ai_bridge.save_config({"enabled": "1"})
    assert ai_bridge.enabled() is True


def test_server_mode_sends_tools(confdir, sent):
    sent["replies"] = [_answer("搜到了", calls=[{"id": "1"}])]
    ok, text, meta = ai_bridge.ask("今天有什么科技新闻")
    assert ok and text == "搜到了"
    body = sent["payloads"][0]
    assert body["tools"] == [{"type": "deepseek_web_search"}]
    assert body["model"] == "deepseek-flash"
    assert meta["search"]["searched"] is True
    assert meta["search"]["mode"] == "server"


def test_off_level_keeps_search_via_tool_choice(confdir, sent):
    """thinking=disabled 会把服务端工具关掉，必须补 tool_choice=auto 才搜得动。"""
    ai_bridge.save_config({"reasoning": "off"})
    sent["replies"] = [_answer("好", calls=[{"id": "1"}])]
    ai_bridge.ask("明天成都会下雨吗")
    body = sent["payloads"][0]
    assert body["thinking"] == {"type": "disabled"}
    assert body["tool_choice"] == "auto"
    assert body["tools"]


def test_server_mode_without_needs_fresh_does_not_retry(confdir, sent):
    """纯常识题连工具声明都不带：schema 本身就要一千个 token。"""
    sent["replies"] = [_answer("两者不一样")]
    ok, _text, meta = ai_bridge.ask("NAS 和硬盘盒有什么区别")
    assert ok
    assert len(sent["payloads"]) == 1
    assert "tools" not in sent["payloads"][0]
    assert meta["search"]["tools"] is False
    assert not (meta["search"].get("retried"))


def test_fresh_question_retries_with_search_hint(confdir, sent):
    """模型自己判定不搜时补问一次，第二问要明说要联网。"""
    sent["replies"] = [_answer("我不知道"), _answer("今天 10℃", calls=[{"id": "1"}])]
    ok, text, meta = ai_bridge.ask("成都现在天气怎么样")
    assert ok and text == "今天 10℃"
    assert len(sent["payloads"]) == 2
    second = sent["payloads"][1]["messages"][1]["content"]
    assert "联网搜索" in second
    assert meta["search"]["retried"] is True
    assert meta["search"]["searched"] is True


def test_citations_are_collected(confdir, sent):
    sent["replies"] = [_answer("见引用", calls=[{"id": "1"}],
                               cites=[{"url": "https://a.cn/1", "title": "A"},
                                      {"url": "https://a.cn/1", "title": "A"},
                                      {"url": "https://b.cn/2", "title": "B"}])]
    ok, _text, meta = ai_bridge.ask("今天有什么新闻")
    assert ok
    assert [c["url"] for c in meta["search"]["citations"]] == \
        ["https://a.cn/1", "https://b.cn/2"]


def test_upstream_rejecting_tools_falls_back_to_local(confdir, sent, monkeypatch):
    """中转/Ollama 不认 tools：摘掉重发，用本机检索补资料。"""
    monkeypatch.setattr(ai_bridge, "_search_context",
                        lambda cfg, q: ("【资料】本地检索结果", {"mode": "local"}))

    def boom(req, timeout=None, context=None):
        body = json.loads(req.data.decode("utf-8"))
        sent["payloads"].append(body)
        if "tools" in body:
            raise urllib.error.HTTPError(
                "u", 400,
                "bad request",
                {}, io.BytesIO(b'{"error":{"message":"unknown parameter: tools"}}'))
        return Resp(_answer("按资料回答"))

    monkeypatch.setattr(ai_bridge.urllib.request, "urlopen", boom)
    ok, text, meta = ai_bridge.ask("今天有什么新闻")
    assert ok and text == "按资料回答"
    # 0: 带 tools（400）→ 1: 同一调用里摘掉 tools 重发 → 2: 外层再补本机资料重发。
    # 回退之后不该再补问「先联网」：已有的资料就是本机刚查的。
    assert len(sent["payloads"]) == 3
    assert "tools" not in sent["payloads"][1]
    assert "【资料】" in sent["payloads"][2]["messages"][0]["content"]
    assert "联网搜索" not in sent["payloads"][2]["messages"][1]["content"]
    assert meta["search"]["mode"] == "local-fallback"


def test_disabled_sends_nothing(confdir, sent):
    ai_bridge.save_config({"enabled": "0"})
    ok, text, meta = ai_bridge.ask("今天天气")
    assert ok is False
    assert "关闭" in text
    assert meta.get("disabled") is True
    assert sent["payloads"] == []


def test_status_marks_disabled(confdir):
    ai_bridge.save_config({"enabled": "0"})
    st = ai_bridge.status()
    assert st["available"] is False and st["enabled"] is False


def test_today_line_and_weather_injected(confdir, sent, monkeypatch):
    monkeypatch.setattr(ai_bridge, "_weather_line",
                        lambda cfg, q: "成都实况 10℃ 小毛雨")
    sent["replies"] = [_answer("10 度", calls=[{"id": "1"}])]
    ai_bridge.ask("成都现在天气怎么样")
    sys_prompt = sent["payloads"][0]["messages"][0]["content"]
    assert "今天是" in sys_prompt
    assert "本机刚取到的实况" in sys_prompt and "小毛雨" in sys_prompt


def test_live_weather_skips_retry(confdir, sent, monkeypatch):
    """本机实况已经注进去了，问题再「新鲜」也不再补问一次。"""
    monkeypatch.setattr(ai_bridge, "_weather_line",
                        lambda cfg, q: "成都实况 10℃ 小毛雨")
    sent["replies"] = [_answer("成都现在 10℃")]
    ok, _text, meta = ai_bridge.ask("成都现在天气怎么样")
    assert ok
    assert len(sent["payloads"]) == 1
    assert "tools" not in sent["payloads"][0]
    assert not (meta["search"].get("retried"))


def test_route_does_not_search(confdir, sent):
    """route() 只判指令，不该为一句「打开音乐」去联网。"""
    sent["replies"] = [_answer('{"kind":"answer","text":"在"}')]
    ai_bridge.route("放首歌")
    body = sent["payloads"][0]
    assert "tools" not in body
    assert "今天是" not in body["messages"][0]["content"]


def test_weather_cache(monkeypatch):
    """地名坐标与五分钟内的实况都缓存：同一句连问不必再绕外部两圈。"""
    import search_bridge

    search_bridge._GEO_CACHE.clear()
    search_bridge._WEATHER_CACHE.clear()
    calls = []

    def fake(url, timeout=8):
        calls.append(url)
        if "geocoding" in url:
            return {"results": [{"latitude": 30.6, "longitude": 104.0, "name": "成都"}]}
        return {"current": {"temperature_2m": 10, "relative_humidity_2m": 78,
                            "apparent_temperature": 8, "precipitation": 0,
                            "weather_code": 51, "wind_speed_10m": 5},
                "daily": {"weather_code": [51, 3],
                          "temperature_2m_max": [10, 11],
                          "temperature_2m_min": [7, 8],
                          "precipitation_probability_max": [7, 5]}}

    monkeypatch.setattr(search_bridge, "_get_json", fake)
    ok, line, _ = search_bridge.weather("成都")
    assert ok and "成都" in line
    assert len(calls) == 2                      # geocode + forecast
    ok, _line, _ = search_bridge.weather("成都")
    assert ok and len(calls) == 2               # 命中缓存，不再发请求
    search_bridge.weather("成都", fresh=True)
    assert len(calls) == 3                      # 强制刷新只补 forecast，坐标还用缓存


def test_usage_recorded(confdir, sent):
    """用量原样进 meta，方便按句对账。"""
    sent["replies"] = [_answer("好", usage={
        "prompt_tokens": 47, "completion_tokens": 159, "total_tokens": 206,
        "prompt_cache_hit_tokens": 0,
        "completion_tokens_details": {"reasoning_tokens": 94}})]
    ok, _text, meta = ai_bridge.ask("NAS 和硬盘盒有什么区别")
    assert ok
    us = meta["usage"]
    assert (us["prompt"], us["completion"], us["reasoning"]) == (47, 159, 94)


def test_usage_added_across_two_requests(confdir, sent):
    """补问一次时用量要加在一起，不能只看最后一次。"""
    sent["replies"] = [
        _answer("不知道", usage={"prompt_tokens": 1000, "completion_tokens": 10,
                              "total_tokens": 1010}),
        _answer("搜到了", calls=[{"id": "1"}],
                usage={"prompt_tokens": 9000, "completion_tokens": 50,
                       "total_tokens": 9050})]
    ok, _text, meta = ai_bridge.ask("今天有什么科技新闻")
    assert ok
    assert len(sent["payloads"]) == 2
    us = meta["usage"]
    assert us["prompt"] == 10000 and us["completion"] == 60
    assert us["requests"] == 2


def test_usage_helper_tolerates_bad_data():
    assert ai_bridge._usage_of({})["prompt"] == 0
    assert ai_bridge._usage_of({"usage": None})["total"] == 0
    merged = ai_bridge._usage_add({"prompt": 5}, {"prompt": 7, "completion": 3})
    assert merged["prompt"] == 12 and merged["completion"] == 3
