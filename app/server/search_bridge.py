"""给 AI 助手接的联网检索：能配 key 就用正经 API，没 key 就直接抓网页。

为什么要自己写一层
------------------
电视上问「成都天气呢」，模型只有训练数据里那点常识，答不出今天的温度；
OpenRouter 上那些 :free 的模型也没内置联网。真机反馈是「啥都回答不了我」。

免费且国内能连的选项（2026-12-09 在 laomi 上逐个实测）:

  Tavily   api.tavily.com 可达（401=要 key），免费额度 1000 次/月，摘要干净  ← 推荐
  博查      api.bochaai.com 可达（405=要 key），中文结果好，注册有免费额度
  SearXNG  自建实例给个地址即可，JSON API 无 key
  360 搜索  www.so.com 直达可用（487KB HTML），零 key，内置兜底
  百度      www.baidu.com 直达可用，但 2.6MB 且结构更吵，只做二线兜底

连不上的（别指望）：DuckDuckGo、Bing（返回反爬页）、searx.space 及各类公共
SearXNG 实例、api.search.brave.com、r.jina.ai —— 在 laomi 上一律超时。

天气另有直连：Open-Meteo 免 key（geocoding + forecast），实测 1.2 秒，
比让模型猜靠谱得多。
"""
import html
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

DEFAULT_ENGINE = "auto"


# ---------------------------------------------------------------- 基础请求
def _open(url, data=None, headers=None, timeout=10):
    hdr = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdr,
                                 method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout,
                               context=ssl.create_default_context()) as resp:
        return resp.read()


def _get_json(url, headers=None, timeout=10):
    raw = _open(url, headers=headers, timeout=timeout)
    return json.loads(raw.decode("utf-8", "replace"))


def _post_json(url, payload, headers=None, timeout=12):
    hdr = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        hdr.update(headers)
    raw = _open(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=hdr, timeout=timeout)
    return json.loads(raw.decode("utf-8", "replace"))


def _strip_tags(text):
    # 标签换成空串而不是空格：360/百度会把命中词套 <em>，换成空格就变成
    # 「今明两天 成都 多分散阵雨」这种一字一空格，读着别扭、还白耗 token。
    text = re.sub(r"<[^>]+>", "", text or "")
    text = html.unescape(text)
    return " ".join(text.split())


# ---------------------------------------------------------------- 各家实现
def _search_tavily(q, key, limit, timeout):
    data = _post_json("https://api.tavily.com/search",
                      {"api_key": key, "query": q, "max_results": limit,
                       "search_depth": "basic", "include_answer": True},
                      timeout=timeout)
    hits = []
    for it in (data.get("results") or [])[:limit]:
        hits.append({"title": _strip_tags(it.get("title"))[:120],
                     "url": it.get("url") or "",
                     "snippet": _strip_tags(it.get("content"))[:400]})
    answer = _strip_tags(data.get("answer") or "")
    return ("tavily", hits, answer)


def _search_bocha(q, key, limit, timeout):
    data = _post_json("https://api.bochaai.com/v1/web-search",
                      {"query": q, "count": limit, "summary": True},
                      headers={"Authorization": "Bearer " + key},
                      timeout=timeout)
    pages = (((data.get("data") or {}).get("webPages") or {}).get("value") or [])
    hits = []
    for it in pages[:limit]:
        hits.append({"title": _strip_tags(it.get("name"))[:120],
                     "url": it.get("url") or "",
                     "snippet": _strip_tags(it.get("summary") or it.get("snippet"))[:400]})
    return ("博查", hits, "")


def _search_searxng(q, base, limit, timeout):
    url = ("%s/search?%s" % (base.rstrip("/"),
                             urllib.parse.urlencode({"q": q, "format": "json"})))
    data = _get_json(url, timeout=timeout)
    hits = []
    for it in (data.get("results") or [])[:limit]:
        hits.append({"title": _strip_tags(it.get("title"))[:120],
                     "url": it.get("url") or "",
                     "snippet": _strip_tags(it.get("content"))[:400]})
    return ("SearXNG", hits, "")


_SO_SKIP_HOST = ("hao.360.com", "tv.360kan.com", "www.bing.com", "e.so.com")


def _search_so(q, limit, timeout):
    """360 搜索：零 key。结构 = <li class="res-list..."> 里 <h3> 标题 + <p> 摘要。"""
    url = "https://www.so.com/s?" + urllib.parse.urlencode({"q": q})
    raw = _open(url, timeout=timeout)
    htmltext = raw.decode("utf-8", "replace")
    hits = []
    for block in re.split(r'<li[^>]*class="res-list', htmltext)[1:]:
        block = block.split("</li>", 1)[0]
        title = re.search(r"<h3[^>]*>(.*?)</h3>", block, re.S)
        link = re.search(r'href="(https?://[^"]+)"', block)
        if not title or not link:
            continue
        t = _strip_tags(title.group(1))
        u = html.unescape(link.group(1))
        if not t or any(s in u for s in _SO_SKIP_HOST):
            continue
        rest = _strip_tags(block[block.find("</h3>") + 5:])
        # 360 会把天气卡片的 CSS 一起带出来，剪掉从 { 开始的那段
        for cutter in ("{", "#mohe", "position:", ".g-"):
            if cutter in rest:
                rest = rest.split(cutter, 1)[0]
        rest = " ".join(rest.split())[:300]
        hits.append({"title": t[:120], "url": u, "snippet": rest[:300]})
        if len(hits) >= limit:
            break
    return ("360 搜索", hits, "")


def _search_baidu(q, limit, timeout):
    url = ("https://www.baidu.com/s?" +
           urllib.parse.urlencode({"wd": q, "ie": "utf-8", "rn": 10}))
    raw = _open(url, timeout=timeout)
    htmltext = raw.decode("utf-8", "replace")
    hits = []
    for block in re.split(r'<div[^>]*class="result[^"]*"', htmltext)[1:]:
        block = block.split('<div class="result-op', 1)[0][:4000]
        title = re.search(r"<h3[^>]*>(.*?)</h3>", block, re.S)
        link = re.search(r'<a[^>]*href="(http[^"]+)"', block)
        if not title:
            continue
        t = _strip_tags(title.group(1))
        if not t:
            continue
        snippet = ""
        m = re.search(r'class="(?:c-abstract|content-right[^"]*)"[^>]*>(.*?)</', block, re.S)
        if m:
            snippet = _strip_tags(m.group(1))
        hits.append({"title": t[:120],
                     "url": html.unescape(link.group(1)) if link else "",
                     "snippet": snippet[:300]})
        if len(hits) >= limit:
            break
    return ("百度", hits, "")


# ---------------------------------------------------------------- 天气 / 时间
_WEATHER_WORDS = ("天气", "气温", "温度", "下雨", "降雨", "冷不冷", "热不热",
                  "穿什么", "风力", "空气质量")
_CITY_TAIL = ("市", "区", "县", "镇", "州")


def _guess_city(q, default=""):
    """从问句里抠城市名：优先「X天气 / X气温 / X下雨」，其次 X+市/区/县。"""
    text = re.sub(r"[，。！？、,.!?;:：\s]+", " ", str(q or ""))
    m = re.search(r"([\u4e00-\u9fa5]{2,8})(?:今天|明天|后天|现在|的)?"
                  r"(?:天气|气温|温度|下雨|降雨|冷不冷|热不热|穿什么|风力|空气质量)",
                  text)
    if m:
        city = m.group(1)
        for w in ("今天", "明天", "后天", "现在", "帮我", "查一下", "看看", "问问"):
            city = city.replace(w, "")
        if city:
            return city
    m = re.search(r"([\u4e00-\u9fa5]{2,6})[市]", text)
    if m:
        return m.group(1)
    return default or ""


# 地名 → 坐标：Open-Meteo 要先 geocode 再取预报，两跳各三四百毫秒，
# 而地名到坐标一辈子不变。真机上问一句天气光这一步就 2.5 秒，缓存在进程里。
_GEO_CACHE = {}
# city → (时间戳, ok, 一行中文, 详细 dict)。问答要的是「现在」，5 分钟够新了；
# 同一句话连问两句、以及磁贴 30 秒一刷，都不必每次都去外面绕两圈。
_WEATHER_CACHE = {}
WEATHER_TTL = 300


def weather(city, timeout=8, retries=2, fresh=False):
    """Open-Meteo：免 key。返回 (ok, 一行中文, 详细 dict)。

    实测有一次 SSL 握手超时（8 秒），重试一次就通，故留 retries。
    fresh=True 忽略缓存（面板手动刷新用）。
    """
    if not city:
        return False, "", {}
    hit = _WEATHER_CACHE.get(city)
    if hit and not fresh and (time.time() - hit[0]) < WEATHER_TTL:
        return hit[1], hit[2], hit[3]
    last = (False, "", {})
    for attempt in range(max(1, retries)):
        last = _weather_once(city, timeout)
        if last[0]:
            _WEATHER_CACHE[city] = (time.time(), last[0], last[1], last[2])
            return last
    return last


def _weather_once(city, timeout=8):
    cached = _GEO_CACHE.get(city)
    if cached:
        lat, lon, name = cached
    else:
        try:
            geo = _get_json("https://geocoding-api.open-meteo.com/v1/search?%s"
                            % urllib.parse.urlencode({"name": city, "count": 1,
                                                      "language": "zh", "format": "json"}),
                            timeout=timeout)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return False, "查天气失败：%s" % (exc,), {}
        places = geo.get("results") or []
        if not places:
            return False, "没找到「%s」这个地名" % city, {}
        p = places[0]
        lat, lon = p.get("latitude"), p.get("longitude")
        name = p.get("name") or city
        _GEO_CACHE[city] = (lat, lon, name)
    try:
        fc = _get_json("https://api.open-meteo.com/v1/forecast?%s"
                       % urllib.parse.urlencode({
                           "latitude": lat, "longitude": lon,
                           "current": "temperature_2m,relative_humidity_2m,"
                                      "apparent_temperature,precipitation,weather_code,wind_speed_10m",
                           "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                                    "precipitation_probability_max",
                           "timezone": "Asia/Shanghai", "forecast_days": 2}),
                       timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, "查天气失败：%s" % (exc,), {}
    cur = fc.get("current") or {}
    daily = fc.get("daily") or {}
    wc = _code_cn(cur.get("weather_code"))
    line = "%s 现在 %s，%s，湿度 %s，体感 %s，风速 %s km/h" % (
        name, _num(cur.get("temperature_2m"), "℃"), wc,
        _num(cur.get("relative_humidity_2m"), "%"),
        _num(cur.get("apparent_temperature"), "℃"),
        _num(cur.get("wind_speed_10m"), ""))
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    probs = daily.get("precipitation_probability_max") or []
    # 中文习惯说「今天 7~10℃」（低在前）。先写的是 max~min，问 AI 时
    # 被原样复述成「今天 10℃到7℃」，跟磁贴上的「7~10°」对不上。
    if highs and lows:
        line += "；今天 %s~%s" % (_num(lows[0], "℃"), _num(highs[0], "℃"))
    if probs:
        line += "，降水概率 %s%%" % _num(probs[0], "")
    if len(highs) > 1:
        line += "；明天 %s~%s" % (_num(lows[1], "℃"), _num(highs[1], "℃"))
    return True, line, {"city": name, "current": cur, "daily": daily}


def _num(v, unit):
    try:
        return ("%.0f" % float(v)) + unit
    except (TypeError, ValueError):
        return "—" + unit


_WCODE = {0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "有雾", 48: "雾凇",
          51: "小毛雨", 53: "毛毛雨", 55: "大毛雨", 61: "小雨", 63: "中雨",
          65: "大雨", 66: "冻雨", 67: "强冻雨", 71: "小雪", 73: "中雪",
          75: "大雪", 77: "米雪", 80: "阵雨", 81: "强阵雨", 82: "暴雨",
          85: "阵雪", 86: "强阵雪", 95: "雷阵雨", 96: "雷阵雨伴冰雹",
          99: "强雷雨伴冰雹"}


def _code_cn(code):
    try:
        return _WCODE.get(int(code), "天况不明")
    except (TypeError, ValueError):
        return "天况不明"


def wants_weather(q):
    return any(w in str(q or "") for w in _WEATHER_WORDS)


# ---------------------------------------------------------------- 对外入口
def search(q, limit=5, engine=DEFAULT_ENGINE, key="", base="", timeout=12):
    """搜一把，返回 (ok, hits, engine_name, error)。

    hits 每项是 {"title","url","snippet"}，直接喂给模型当资料用。
    engine="auto" 时按可用性挑：配了 key 的 API > 自建 SearXNG > 360 > 百度。
    """
    q = " ".join(str(q or "").split())
    if not q:
        return False, [], "", "问题是空的"
    order = []
    engine = (engine or "auto").strip().lower()
    if engine in ("auto", ""):
        if key and engine not in ("bocha",):
            order.append("tavily")
        if base:
            order.append("searxng")
        order.extend(["so", "baidu"])
    else:
        order = [engine]
    last_err = ""
    for name in order:
        try:
            if name == "tavily":
                if not key:
                    last_err = "Tavily 需要 API 密钥"
                    continue
                used, hits, extra = _search_tavily(q, key, limit, timeout)
            elif name == "bocha":
                if not key:
                    last_err = "博查需要 API 密钥"
                    continue
                used, hits, extra = _search_bocha(q, key, limit, timeout)
            elif name == "searxng":
                if not base:
                    last_err = "SearXNG 需要填实例地址"
                    continue
                used, hits, extra = _search_searxng(q, base, limit, timeout)
            elif name == "baidu":
                used, hits, extra = _search_baidu(q, limit, timeout)
            else:
                used, hits, extra = _search_so(q, limit, timeout)
        except urllib.error.HTTPError as exc:
            last_err = "%s 返回 HTTP %d" % (name, exc.code)
            continue
        except Exception as exc:                   # noqa: BLE001
            last_err = "%s 连不上：%s" % (name, exc.__class__.__name__)
            continue
        if hits:
            if extra:
                hits.insert(0, {"title": "摘要", "url": "", "snippet": extra})
            return True, hits, used, ""
        last_err = "%s 没搜到结果" % name
    return False, [], "", last_err or "没有可用的搜索源"


def context_block(q, engine="auto", key="", base="", limit=4,
                  weather_city="", timeout=12):
    """给模型拼一段「最新资料」前言：天气直连 + 网页检索。

    返回 (text, meta)。text 为空表示什么都没拿到，调用方照原样问就行。
    """
    parts = []
    meta = {}
    if wants_weather(q):
        city = _guess_city(q, weather_city)
        ok, line, _detail = weather(city)
        if ok:
            parts.append("实时天气（Open-Meteo，%s）：%s"
                         % (time.strftime("%Y-%m-%d %H:%M"), line))
            meta["weather"] = line
    ok, hits, used, err = search(q, limit=limit, engine=engine, key=key,
                                 base=base, timeout=timeout)
    if ok:
        lines = []
        for i, h in enumerate(hits[:limit], 1):
            snip = (h.get("snippet") or "")[:200]
            lines.append("%d. %s%s" % (i, h.get("title") or "", ("：" + snip) if snip else ""))
        parts.append("网页检索（%s，%s）：\n%s"
                     % (used, time.strftime("%Y-%m-%d %H:%M"), "\n".join(lines)))
        meta.update({"engine": used, "results": len(hits)})
    elif err:
        meta["search_error"] = err
    if not parts:
        return "", meta
    head = ("下面是刚刚联网查到的真实资料。回答要优先依据这些资料，"
            "资料里没有的就直说不知道，不要编造细节和来源：\n\n")
    return head + "\n\n".join(parts), meta
