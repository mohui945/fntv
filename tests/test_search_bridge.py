"""联网检索层：抓网页的解析、选源顺序、天气城市抠词。

真机反馈「啥都回答不了我」的根子是模型没有联网。这里测的都是不联网也能测的
部分：HTML 解析、源优先级、问句里抠城市。真网络由真机实测覆盖（见
docs/remote-plan.md §12.25）。
"""
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SB_PATH = os.path.join(ROOT, "app", "server", "search_bridge.py")
WW_PATH = os.path.join(ROOT, "app", "server", "wake_word.py")


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sb():
    return _load(SB_PATH, "search_bridge_t")


def test_strip_tags_keeps_chinese_together():
    m = sb()
    # 360/百度 会把命中词套 <em>，标签换成空格就变成「今明两天 成都 多阵雨」
    assert m._strip_tags("<em>今明两天</em>成都多<em>阵雨</em>") == "今明两天成都多阵雨"
    assert m._strip_tags("  a&amp;b  ") == "a&b"


_SO_HTML = """
<ul><li class="res-list"><h3 class="res-title"><a href="http://tianqi.so.com/weather/101270101">
成都<em>天气</em>预报_15天</a></h3>
<p class="res-desc">现在 8℃，阴，东北风 1 级</p></li>
<li class="res-list referer-news-flow"><h3 class="res-title"><a href="https://www.so.com/link?m=x">
【成都24小时天气查询】_2345<em>天气</em></a></h3>
<div>#mohe-weather .g-slider{position:relative} 现在是阴天</div></li>
<li class="res-list"><h3 class="res-title"><a href="https://hao.360.com/?src=x">360导航</a></h3></li>
</ul>
"""


def test_so_parse_titles_and_cuts_css(monkeypatch):
    m = sb()
    monkeypatch.setattr(m, "_open", lambda url, **kw: _SO_HTML.encode("utf-8"))
    ok, hits, used, err = m.search("成都天气", limit=5, engine="so")
    assert ok and used == "360 搜索" and not err
    titles = [h["title"] for h in hits]
    assert "成都天气预报_15天" in titles[0]
    # 360 自己的导航站要滤掉
    assert all("360导航" not in t for t in titles)
    # 摘要里不许带 CSS
    for h in hits:
        assert "{" not in h["snippet"] and "position:" not in h["snippet"]
    assert "现在 8℃" in hits[0]["snippet"]


def test_guess_city():
    m = sb()
    assert m._guess_city("成都天气怎么样") == "成都"
    assert m._guess_city("明天成都下雨吗") == "成都"
    assert m._guess_city("帮我查一下邛崃市的气温") in ("邛崃", "邛崃市")
    assert m._guess_city("今天几号", default="成都") == "成都"


def test_auto_prefers_keyed_engine(monkeypatch):
    m = sb()

    def fake_tavily(q, key, limit, timeout):
        return "tavily", [{"title": "T", "url": "u", "snippet": "s"}], ""

    monkeypatch.setattr(m, "_search_tavily", fake_tavily)
    ok, hits, used, err = m.search("随便问他", key="k", engine="auto")
    assert ok and used == "tavily" and len(hits) == 1


def test_auto_without_key_falls_back(monkeypatch):
    m = sb()
    monkeypatch.setattr(m, "_search_so", lambda q, limit, timeout:
                        ("360 搜索", [], ""))
    monkeypatch.setattr(m, "_search_baidu", lambda q, limit, timeout:
                        ("百度", [{"title": "B", "url": "", "snippet": ""}], ""))
    ok, hits, used, err = m.search("问点什么", engine="auto")
    assert ok and used == "百度"


def test_search_on_default_and_off():
    ab = _load(os.path.join(ROOT, "app", "server", "ai_bridge.py"), "ai_bridge_t")
    assert ab.search_on({"search": "1"}) is True
    assert ab.search_on({"search": ""}) is True
    assert ab.search_on({"search": "0"}) is False
    assert ab.search_on({"search": "off"}) is False


def test_split_pieces_for_subtitles():
    ww = _load(WW_PATH, "wake_word_t")
    pieces = ww.split_pieces("现在 8 度，阴。今天 12 到 5 度。明天暖一点。")
    assert pieces[0].endswith("。") and len(pieces) == 3
    long_text = "这是一句特别长的话" * 8 + "。"
    assert all(len(p) <= 40 for p in ww.split_pieces(long_text))
