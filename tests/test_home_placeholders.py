"""首页 5×4 = 20 格：占位、插件自己定格子数、绝不越界。

用户规格（2026-12-10）：
1. 屏幕等分成 20 格，横 4 排、竖 5 列；
2. 插件自己定占几格，但只能落进一块完整的连续空格，压住别人或撑出屏幕都不行；
3. 插件只住首页，全部应用页里不放插件磁贴、也不放宠物。

这里锁规划逻辑（纯函数）和几条源码级约定，真机上按遥控器验代价太高。
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")

sys.path.insert(0, os.path.join(ROOT, "app", "server"))
_spec = importlib.util.spec_from_file_location("launcher_placeholders", SRC)
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


def _cat(names):
    return [{"name": n} for n in names]


def _cells(placed):
    used = set()
    for p in placed:
        for y in range(p["y"], p["y"] + p["h"]):
            for x in range(p["x"], p["x"] + p["w"]):
                assert (x, y) not in used, "两张卡压在同一格：(%d,%d)" % (x, y)
                used.add((x, y))
    return used


def test_grid_is_5_by_4():
    assert (launcher.HOME_COLS, launcher.HOME_ROWS) == (5, 4)
    assert launcher.MAX_HOME_TILES == 20


def test_empty_home_is_all_holes():
    placed, holes = launcher.plan_home_grid([], _cat("A"))
    assert placed == []
    assert len(holes) == 20


def test_plain_apps_fill_row_major():
    placed, holes = launcher.plan_home_grid(list("ABCDEFG"), _cat("ABCDEFG"))
    assert [(p["app"]["name"], p["x"], p["y"]) for p in placed] == [
        ("A", 0, 0), ("B", 1, 0), ("C", 2, 0), ("D", 3, 0), ("E", 4, 0),
        ("F", 0, 1), ("G", 1, 1),
    ]
    assert len(holes) == 13


def test_user_order_kept_and_dangling_skipped():
    placed, _ = launcher.plan_home_grid(
        ["相册", "已卸载的应用", "影视TV"], _cat(["影视TV", "直播", "相册"]))
    assert [p["app"]["name"] for p in placed] == ["相册", "影视TV"]


def test_duplicate_names_ignored():
    placed, _ = launcher.plan_home_grid(["A", "A", "B"], _cat(["A", "B"]))
    assert [p["app"]["name"] for p in placed] == ["A", "B"]


def test_slot_index_points_into_catalog():
    catalog = _cat(["X", "Y", "Z"])
    placed, _ = launcher.plan_home_grid(["Z"], catalog)
    assert placed[0]["idx"] == 2 and placed[0]["app"] is catalog[2]


def test_plugin_takes_its_declared_cells():
    catalog = [{"name": "A"}, {"name": "B"},
               {"name": "W", "type": "plugin", "plugin": "w", "size": [2, 2]}]
    placed, _ = launcher.plan_home_grid(["A", "B", "W"], catalog)
    w = [p for p in placed if p["app"]["name"] == "W"][0]
    assert (w["w"], w["h"]) == (2, 2)
    assert (w["x"], w["y"]) == (2, 0), "前两格被 A、B 占了，宽卡从第 3 列起"
    assert len(_cells(placed)) == 6


def test_plugin_never_covers_taken_cells():
    """2×2 的卡遇到第 2 排只有零散空格时要往后挪，不能压住已放的应用。"""
    catalog = _cat(list("ABCDEFG")) + [
        {"name": "W", "type": "plugin", "plugin": "w", "size": [2, 2]}]
    placed, _ = launcher.plan_home_grid(list("ABCDEFG") + ["W"], catalog)
    w = [p for p in placed if p["app"]["name"] == "W"][0]
    assert (w["x"], w["y"]) == (2, 1)
    _cells(placed)


def test_plugin_shrinks_when_no_room_for_declared_size():
    """塞不下就往下退（先减行后减列），退到能放下的最大矩形为止。"""
    catalog = _cat(list("ABCDEFGH")) + [
        {"name": "W", "type": "plugin", "plugin": "w", "size": [5, 4]}]
    placed, holes = launcher.plan_home_grid(list("ABCDEFGH") + ["W"], catalog)
    w = [p for p in placed if p["app"]["name"] == "W"][0]
    # 前 8 个占满第 1、2 排，剩第 3、4 排整两排 → 5×4 放不下，5×2 正好
    assert (w["w"], w["h"]) == (5, 2)
    assert (w["x"], w["y"]) == (0, 2)
    assert len(holes) == 20 - 8 - 10
    _cells(placed)


def test_plugin_dropped_when_grid_full():
    names = ["A%d" % i for i in range(20)]
    catalog = _cat(names) + [
        {"name": "W", "type": "plugin", "plugin": "w", "size": [2, 2]}]
    placed, holes = launcher.plan_home_grid(names + ["W"], catalog)
    assert "W" not in [p["app"]["name"] for p in placed]
    assert len(placed) == 20 and holes == []


def test_size_cells_of_plugin_uses_span_fallback():
    assert launcher.tile_size_cells({"type": "plugin", "size": [3, 2]}) == (3, 2)
    assert launcher.tile_size_cells({"type": "plugin", "span": 2}) == (2, 1)
    assert launcher.tile_size_cells({"name": "普通应用"}) == (1, 1)
    # 越界的声明被夹回网格里
    assert launcher.tile_size_cells(
        {"type": "plugin", "size": [99, 99]}) == (5, 4)


def test_home_metrics_is_twenty_cells():
    for w, h in ((3840, 2160), (1920, 1080)):
        m = launcher.home_metrics(w, h)
        total = (launcher.HOME_COLS * m["cell_w"]
                 + (launcher.HOME_COLS - 1) * m["gap"] + 2 * m["mx"])
        assert abs(total - w) < 2, "5 列 + 间距 + 留白 必须正好等于屏宽"
        total_h = (launcher.HOME_ROWS * m["cell_h"]
                   + (launcher.HOME_ROWS - 1) * m["gap"] + 2 * m["my"])
        assert abs(total_h - h) < 2, "4 排 + 间距 + 留白 必须正好等于屏高"


def test_empty_slots_stay_out_of_the_focus_chain():
    """空格不进焦点链，也不进导航列表（用户规格 2026-12-11）。

    以前占位是 StrongFocus 又混在 tile_btns 里，遥控器一路按下去全落在空环上，
    「焦点落到没有磁贴的网格里」。现在方向键只在真有磁贴的格子之间走。
    """
    src = open(SRC, encoding="utf-8").read()
    body = src.split("def _paint_placeholder", 1)[1].split("    def ", 1)[0]
    assert "NoFocus" in body, "空格必须显式 NoFocus"
    assert "StrongFocus" not in body
    holes = src.split("for (x, y) in holes:", 1)[1].split("v.addLayout(grid", 1)[0]
    assert "NoFocus" in holes, "构建占位时就要设 NoFocus，不能只靠绘制函数"
    assert "tile_btns.append(ph)" not in holes, \
        "占位一旦进 tile_btns，方向键又会走进去"


def test_empty_slots_draw_no_ghost_grid():
    """空格不许画虚影网格（用户规格 2026-12-10）。

    20 格里没放满时，淡虚线边框会让整屏浮着一层格子；现在空格什么都不画，
    也不再有焦点环——它只负责撑住版式。
    """
    src = open(SRC, encoding="utf-8").read()
    body = src.split("def _paint_placeholder", 1)[1].split("    def ", 1)[0]
    assert "dashed" not in body, "空格不能再画虚线"
    assert "border:none" in body, "空格的常态边框必须是 none"
    assert "QToolButton:focus" not in body, "空格不接焦点，就不该再留焦点样式"


def test_plugins_stay_off_the_all_apps_page():
    """用户规格：全部应用页只放原生应用入口，插件磁贴/旧网页入口都不许进去。"""
    src = open(SRC, encoding="utf-8").read()
    build = src.split("def _build_listpage", 1)[1].split("    def ", 1)[0]
    assert '== "native"' in build
    render = src.split("def _render_list_page", 1)[1].split("    def ", 1)[0]
    assert "PluginTile" not in render, "列表页不许再创建插件磁贴"
    assert "_catalog_index" in render, "列表要按全局下标打开应用"
