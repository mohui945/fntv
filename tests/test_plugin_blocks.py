"""块 schema 与首页宽卡排布。

两条规则不能破：
1. 插件给的块再离谱也不能把整张卡画成空白——坏块单独丢掉，好块照画；
2. 首页永远是 5 个单位宽：宽卡吃 2 格，剩 1 格时必须降级成窄卡，
   否则 4K 上那一行会溢出到屏幕外（卡片宽度按比例算，没有自动换行）。
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")

sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_plugin", os.path.join(SRC, "fnos_tv_plugin.py"))
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)

_spec2 = importlib.util.spec_from_file_location(
    "launcher_plugins", os.path.join(SRC, "fnos-tv-launcher.py"))
launcher = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(launcher)


def test_payload_blocks_filters_bad_ones():
    cw, ch, blocks = P.payload_blocks({"canvas": [12, 8], "blocks": [
        {"type": "text", "text": "正常", "pos": [0, 0, 4, 2]},
        {"type": "nope", "pos": [0, 0, 1, 1]},          # 类型不认识
        {"type": "text", "text": "越界", "pos": [0, 0, 99, 2]},   # 超出画布
        "不是字典",
        {"type": "bar", "value": 2.5, "pos": [0, 4, 6, 2]},       # 值越界要夹住
    ]})
    assert (cw, ch) == (12, 8)
    assert [b["type"] for b in blocks] == ["text", "text", "bar"]
    # 超宽的块裁到画布内，不会压住别的块，也不会画到卡片外面
    assert blocks[1]["pos"] == [0, 0, 12, 2]
    assert blocks[2]["value"] == 1.0


def test_payload_blocks_handles_junk():
    assert P.payload_blocks(None)[2] == []
    assert P.payload_blocks({"blocks": "x"})[2] == []
    assert P.payload_blocks({"canvas": [1, 999], "blocks": []})[0:2] == (2, P.MAX_CANVAS)


def test_presets_compile_to_blocks():
    for layout in ("hero", "gauge", "list", "media", "spark"):
        payload = {"title": "标题", "value": 42, "unit": "%", "text": "说明",
                   "items": [{"label": "a"}, {"label": "b"}],
                   "points": [1, 3, 2], "image": "", "value_text": "42%"}
        payload["_layout"] = layout
        _cw, _ch, blocks = P.tile_blocks(dict(payload), layout)
        assert blocks, layout
        assert all(isinstance(b, dict) and b.get("type") for b in blocks)


def test_custom_layout_keeps_blocks_verbatim():
    payload = {"blocks": [{"type": "text", "text": "x", "pos": [0, 0, 2, 2]}]}
    _cw, _ch, blocks = P.tile_blocks(payload, "custom")
    assert len(blocks) == 1 and blocks[0]["text"] == "x"


# ---- 首页排布：宽卡占 2 格
def _names(slots):
    return [None if s is None else s[1]["name"] for s in slots]


def _placed_names(placed):
    return [p["app"]["name"] for p in placed]


def test_icon_block_whitelists_names():
    """icon 块只认内置图标名：认不出来的整块丢掉，不许画成空白。"""
    cw, ch, blocks = P.payload_blocks({"blocks": [
        {"type": "icon", "name": "partly", "pos": [7, 0, 3, 3]},
        {"type": "icon", "name": "SUN", "pos": [0, 0, 2, 2]},      # 大小写归一
        {"type": "icon", "name": "ufo", "pos": [0, 0, 2, 2]},      # 不认识
        {"type": "icon", "pos": [0, 0, 2, 2]},                     # 缺名字
    ]})
    assert [b["name"] for b in blocks] == ["partly", "sun"]


def test_every_icon_name_has_a_draw_branch():
    """白名单里每个名字都得有画法，否则磁贴上就是一个空洞。"""
    src = open(os.path.join(SRC, "fnos_tv_tile.py"), encoding="utf-8").read()
    body = src.split("def _draw_icon", 1)[1]
    for name in P.ICONS:
        assert '"%s"' % name in body or "'%s'" % name in body, name


def test_weather_plugin_emits_icon_block():
    """天气磁贴右上角必须出天气图标，码值要能映射到白名单里的名字。"""
    src = open(os.path.join(ROOT, "plugins", "examples", "weather.py"),
               encoding="utf-8").read()
    assert '"type": "icon"' in src
    assert '"icon": icon' in src
    spec = importlib.util.spec_from_file_location(
        "weather_plugin_mod", os.path.join(ROOT, "plugins", "examples", "weather.py"))
    # 只静态看清单与映射，不执行插件（插件 import 期就会 p.run()）
    assert '"version": "1.3.' in src
    table = src.split("_ICON = {", 1)[1].split("}", 1)[0]
    names = set(__import__("re").findall(r'"([a-z-]+)"', table))
    assert names <= set(P.ICONS), names


def test_plugin_uses_declared_cells_on_grid():
    cat = [{"name": "A"}, {"name": "B"},
           {"name": "W", "type": "plugin", "plugin": "w", "size": [2, 2]}]
    placed, holes = launcher.plan_home_grid(["A", "B", "W"], cat)
    assert _placed_names(placed) == ["A", "B", "W"]
    w = placed[-1]
    assert (w["w"], w["h"]) == (2, 2)
    assert len(holes) == 20 - 6


def test_plugin_degrades_instead_of_overflowing():
    """声明 5×4 但只剩零星空格：一路退到能放下的最大矩形，绝不压住别人。"""
    cat = [{"name": n} for n in "ABCDEFGHIJ"] + [
        {"name": "W", "type": "plugin", "plugin": "w", "size": [5, 4]}]
    placed, _ = launcher.plan_home_grid(list("ABCDEFGHIJ") + ["W"], cat)
    w = placed[-1]
    assert w["app"]["name"] == "W"
    assert (w["w"], w["h"]) == (5, 2), "第 3、4 排是空的，5×4 放不下但 5×2 可以"


def test_plugin_size_cells_helper():
    assert launcher.tile_size_cells({"type": "plugin", "size": [2, 3]}) == (2, 3)
    assert launcher.tile_size_cells({"type": "plugin", "span": 2}) == (2, 1)
    assert launcher.tile_size_cells({"type": "web"}) == (1, 1)


def test_app_entry_url_for_plugin_is_loopback():
    app = {"name": "P", "type": "plugin", "plugin": "p", "dir": "/tmp/p"}
    url = launcher._app_entry_url(app, "http://nas.local:5666")
    assert url == "" or url.startswith("http://127.0.0.1:")
