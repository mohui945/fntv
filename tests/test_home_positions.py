"""首页格子：用户钉的位置优先，但越界/重叠照样不算数。

面板拖动的落位和电视上画的必须是同一份算法（tv_home_grid.py），所以这里
测的是那个模块本身，而不是启动器里的拷贝。
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "tv_home_grid", os.path.join(SRC, "tv_home_grid.py"))
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)


def _app(name, pos=None, size=None, type_="url"):
    a = {"name": name, "type": type_}
    if pos is not None:
        a["pos"] = pos
    if size is not None:
        a["size"] = size
    return a


def _at(placed, name):
    for p in placed:
        if p["app"]["name"] == name:
            return p["x"], p["y"], p["w"], p["h"]
    return None


def test_grid_is_4_rows_5_cols():
    assert (G.HOME_COLS, G.HOME_ROWS) == (5, 4)
    assert G.HOME_COLS * G.HOME_ROWS == 20


def test_pinned_position_wins():
    cat = [_app("A"), _app("B")]
    placed, _holes = G.plan_home_grid(["A", "B"], cat)
    cat2 = [_app("A", pos=[4, 3]), _app("B")]
    placed2, _ = G.plan_home_grid(["A", "B"], cat2)
    assert _at(placed2, "A") == (4, 3, 1, 1)
    assert placed2[0]["pinned"] is True
    # B 不再抢 (0,0)：自动排还是从第一块空格开始
    assert _at(placed2, "B") == (0, 0, 1, 1)


def test_pinned_plugin_keeps_its_cells():
    cat = [_app("天气", pos=[3, 2], size=[2, 2], type_="plugin"), _app("A")]
    placed, holes = G.plan_home_grid(["天气", "A"], cat)
    assert _at(placed, "天气") == (3, 2, 2, 2)
    assert (3, 2) not in holes and (0, 0) not in holes   # A 落在 (0,0)
    assert _at(placed, "A") == (0, 0, 1, 1)


def test_overlapping_pin_is_ignored():
    cat = [_app("A", pos=[0, 0]), _app("B", pos=[0, 0])]
    placed, _ = G.plan_home_grid(["A", "B"], cat)
    assert _at(placed, "A") == (0, 0, 1, 1)
    # B 的 pos 撞人 → 当没钉，自动排到下一格
    assert _at(placed, "B") == (1, 0, 1, 1)
    assert placed[1]["pinned"] is False


def test_out_of_bounds_pin_is_ignored():
    cat = [_app("天气", pos=[4, 3], size=[2, 2], type_="plugin")]
    placed, _ = G.plan_home_grid(["天气"], cat)
    assert _at(placed, "天气") == (0, 0, 2, 2)     # 4+2>5、3+2>4 → 退回自动


def test_full_grid_drops_extra_and_keeps_pins():
    names, cat = [], []
    for i in range(20):
        names.append("A%d" % i)
        cat.append(_app("A%d" % i))
    cat[7]["pos"] = [4, 3]
    placed, holes = G.plan_home_grid(names, cat)
    assert holes == []
    assert _at(placed, "A7") == (4, 3, 1, 1)
    cat.append(_app("多余"))
    placed2, _ = G.plan_home_grid(names + ["多余"], cat)
    assert len(placed2) == 20                     # 20 格满了，第 21 个不上首页


def test_can_place_rejects_overlap_and_bounds():
    cat = [_app("A", pos=[0, 0]), _app("B")]
    placed, _ = G.plan_home_grid(["A", "B"], cat)
    key = lambda p: "n:" + p["app"]["name"]
    assert G.can_place(placed, key, "n:B", 1, 1, 0, 0)[0] is False
    assert G.can_place(placed, key, "n:B", 1, 1, 1, 0)[0] is True
    assert G.can_place(placed, key, "n:B", 1, 1, 5, 0)[0] is False
    assert G.can_place(placed, key, "n:B", 1, 1, -1, 0)[0] is False


def test_plugin_size_clamped_to_grid():
    cat = [_app("大", size=[99, 99], type_="plugin")]
    placed, _ = G.plan_home_grid(["大"], cat)
    assert _at(placed, "大") == (0, 0, 5, 4)


def test_load_conf_keeps_pos(tmp_path):
    """load_conf 是白名单重建，漏一个键 = 面板拖完电视上不动（2.7.0 真机踩到）。"""
    import importlib.util as _iu
    import json as _json

    spec = _iu.spec_from_file_location(
        "launcher_layout", os.path.join(SRC, "fnos-tv-launcher.py"))
    L = _iu.module_from_spec(spec)
    spec.loader.exec_module(L)

    conf_path = tmp_path / "tv_apps.json"
    conf_path.write_text(_json.dumps({
        "home": ["A", "B", "天气"],
        "apps": [
            {"name": "A", "type": "native", "cmd": "/usr/local/bin/fnos-tv-a",
             "pos": [2, 1]},
            {"name": "B", "type": "native", "cmd": "/usr/local/bin/fnos-tv-live",
             "pos": [0, 3]},
        ],
    }), encoding="utf-8")

    conf = L.load_conf(str(conf_path))
    by_name = {a["name"]: a for a in conf["apps"]}
    assert by_name["A"]["pos"] == [2, 1]
    assert by_name["B"]["pos"] == [0, 3]

    placed, _ = G.plan_home_grid(conf["home"], conf["apps"])
    assert _at(placed, "A") == (2, 1, 1, 1)
    assert _at(placed, "B") == (0, 3, 1, 1)
