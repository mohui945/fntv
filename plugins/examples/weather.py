#!/usr/bin/env python3
"""天气磁贴——单文件插件示例（标准库 + 桌面 SDK，一个文件搞定）。

装法：面板「桌面插件」里直接上传这个 .py，或者
    fnos-tv-plugin install plugins/examples/weather.py

数据走 Open-Meteo（免 key），失败就保留上一次的数据，绝不把磁贴刷成空白。
下面那个 PLUGIN 字典就是清单：面板静态读它（不执行代码）来知道叫什么、占几格。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request

PLUGIN = {
    "api": 1,
    "id": "weather",
    "name": "天气",
    "version": "1.3.5",
    "author": "老米",
    "desc": "按城市显示实时天气（带天气图标），OK 键手动刷新",
    "tile": {
        "layout": "custom",
        "refresh": 600,
        "canvas": [
            10,
            10
        ],
        "size": [
            2,
            2
        ]
    },
    "on_ok": {
        "type": "event",
        "name": "ok"
    },
    "config": [
        {
            "key": "city",
            "label": "城市",
            "type": "text",
            "default": "成都"
        }
    ],
    "permissions": [
        "net.internet"
    ],
    "voice": {
        "keywords": [
            "天气",
            "气温",
            "下雨",
            "温度"
        ]
    }
}


from fntv_plugin import Plugin

_WMO = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "阵雨", 82: "强阵雨",
    85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "雷阵雨伴冰雹",
}

# WMO 天气码 → 宿主内置矢量图标名（见 fnos_tv_plugin.ICONS）。
# 图标画在磁贴右上角那块空地，和左上那行「城市 · 天气 · 体感」不打架。
_ICON = {
    0: "sun", 1: "partly", 2: "cloudy", 3: "overcast",
    45: "fog", 48: "fog",
    51: "drizzle", 53: "drizzle", 55: "drizzle",
    61: "rain", 63: "rain", 65: "heavy-rain",
    66: "rain", 67: "rain",
    71: "snow", 73: "snow", 75: "snow", 77: "snow",
    80: "rain", 81: "rain", 82: "heavy-rain",
    85: "snow", 86: "snow",
    95: "thunder", 96: "thunder", 99: "thunder",
}

p = Plugin(PLUGIN["id"])
_state = {"lock": threading.Lock(), "data": {}, "err": "", "at": 0.0,
          "try": 0.0}


def _get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "fnos-tv-weather/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _fetch(city):
    """阻塞函数，只在后台线程里跑（渲染必须立刻返回）。"""
    geo = _get("https://geocoding-api.open-meteo.com/v1/search?"
               + urllib.parse.urlencode({"name": city, "count": 1,
                                         "language": "zh", "format": "json"}))
    hits = geo.get("results") or []
    if not hits:
        raise ValueError("找不到城市：%s" % city)
    hit = hits[0]
    fc = _get("https://api.open-meteo.com/v1/forecast?"
              + urllib.parse.urlencode({
                  "latitude": hit["latitude"], "longitude": hit["longitude"],
                  "current": "temperature_2m,apparent_temperature,"
                             "relative_humidity_2m,weather_code,is_day",
                  "daily": "temperature_2m_max,temperature_2m_min,"
                           "weather_code,precipitation_probability_max",
                  "timezone": "auto", "forecast_days": 2}))
    cur = fc.get("current") or {}
    daily = fc.get("daily") or {}
    code = int(cur.get("weather_code") or 0)
    # 夜里天晴画月亮（太阳挂在天黑了的卡上很出戏）；其余天气不区分昼夜。
    icon = _ICON.get(code, "cloudy")
    if icon == "sun" and int(cur.get("is_day") or 1) == 0:
        icon = "moon"
    # 磁贴讲的就是「现在」：底部那行只能给**今天**的高低温区间。以前这里取的是
    # daily[1]（明天），一张卡上两个日子并存，用户抬头第一眼就读成「这卡在报
    # 明天的天气」（2026-12-10 真机原话「谁让你显示个明天的」）。明天要问的时候
    # 直接问 AI，那儿答得更全。
    tmax = (daily.get("temperature_2m_max") or [None])[0]
    tmin = (daily.get("temperature_2m_min") or [None])[0]
    pop = (daily.get("precipitation_probability_max") or [None])[0]
    return {
        "city": hit.get("name") or city,
        "temp": cur.get("temperature_2m"),
        "feels": cur.get("apparent_temperature"),
        "humidity": cur.get("relative_humidity_2m"),
        "text": _WMO.get(code, "多云"),
        "icon": icon,
        # 只留温度区间和降水概率：今日那个 weather_code 是「全天最有代表性的
        # 天气」（今天=51 毛毛雨，全天累计才 0.6mm、最大概率 4%），跟此刻的
        # 「阴」摆一张卡上就成了两个天气，用户只会问「到底阴还是有雨」。
        "today": ("今天 %s~%s°" % (_fmt(tmin), _fmt(tmax))
                  + (" · 降水概率 %s%%" % _fmt(pop) if pop is not None else "")
                  if tmax is not None else ""),
        "pop": pop,
        "ts": time.time(),
    }


def _fmt(v):
    try:
        return "%d" % round(float(v))
    except (TypeError, ValueError):
        return "--"


def _refresh():
    with _state["lock"]:
        _state["try"] = time.time()
    city = str(p.ctx.get("city") or "成都")
    try:
        data = _fetch(city)
    except Exception as exc:                     # noqa: BLE001
        with _state["lock"]:
            _state["err"] = str(exc)[:60]
        p.log("weather fetch failed: %r" % (exc,), "warn")
        return
    with _state["lock"]:
        _state["data"] = data
        _state["err"] = ""
        _state["at"] = time.time()
    p.log("weather ok %s %s°" % (data["city"], _fmt(data["temp"])))
    p.push(_payload())


def _payload():
    with _state["lock"]:
        d = dict(_state["data"])
        err = _state["err"]
    if not d:
        return {"canvas": [10, 10], "blocks": [
            {"type": "text", "text": str(p.ctx.get("city") or "成都"),
             "pos": [0, 0, 10, 2], "style": "caption"},
            {"type": "text", "text": "正在获取天气…" if not err else "天气获取失败",
             "pos": [0, 3, 10, 4], "style": "body" if not err else "warn"},
        ]}
    hum = d.get("humidity")
    return {"canvas": [10, 10], "blocks": [
        # 一行只干一件事：这儿是哪儿、现在是什么天。下面那个大数字就是「现在几度」，
        # 所以这一行末尾只留「现在」，不再塞体感温度 —— 一度之差摆两个温度数字，
        # 人第一眼就会去比 6° 和 8° 哪个是今天的（2026-12-11 真机原话：
        # 「现在6度。中间又显示个8度。下边又显示个8~11度」）。
        {"type": "text", "text": "%s · %s · 现在" % (d["city"], d["text"]),
         "pos": [0, 0, 6, 2], "style": "caption"},
        {"type": "value", "value": _fmt(d.get("temp")), "unit": "°C",
         "pos": [0, 2, 10, 4], "style": "hero"},
        # 右上角那块空地：晴/多云/雨/雪/雷都在这里出图，靠矢量图标，
        # 不依赖系统 emoji 字体。
        {"type": "icon", "name": d.get("icon") or "cloudy",
         "pos": [6, 0, 4, 4]},
        {"type": "bar", "value": (float(hum) / 100.0) if hum is not None else 0.0,
         "label": "湿度", "text": "%s%%" % _fmt(hum),
         "pos": [0, 6, 10, 2]},
        # 底部只给「今天几度 + 会不会下」，不再写今日的天气名：现况「阴」和
        # 全天主导的「毛毛雨」并排放着，看上去就是自相矛盾。
        {"type": "text", "text": d.get("today") or "",
         "pos": [0, 8, 10, 2], "style": "caption"},
    ]}


@p.tile
def tile(ctx):
    if not _state["at"] and not _state["data"]:
        threading.Thread(target=_refresh, daemon=True).start()
    return _payload()


@p.on("ok")
def on_ok(ctx):
    threading.Thread(target=_refresh, daemon=True).start()
    p.toast("正在刷新天气…", 1200)
    return None


def _keep_fresh(ctx):
    """取数失败或放久了就自己再拉一次。

    只靠「渲染时拉一次」不够：开机那会儿网络还没起、或者 Open-Meteo 偶尔
    超时，磁贴就永远停在「正在获取天气…」，除非用户正好去按 OK。
    """
    now = time.time()
    with _state["lock"]:
        have = bool(_state["data"])
        age = now - _state["at"]
        tried = _state["try"]
    if (not have and now - tried >= 30) or (have and age >= 600):
        threading.Thread(target=_refresh, daemon=True).start()


# 注意 p.every 不是装饰器工厂：签名是 every(秒, 函数)。
p.every(30, _keep_fresh)

p.run()
