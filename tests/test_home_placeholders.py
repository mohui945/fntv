"""首页固定 5 格：没添加的位置要留占位，按 OK 提示去面板添加。

用户规格（原话）：首页就算没有添加齐 5 个应用，位置卡片也要留着；空位按 OK
弹「请在面板添加应用」。

以前空格直接不画，只添加 1 个应用时首页就孤零零一张卡，看着像「桌面只能放
一个」，焦点也没法移到空位上。这里锁住规划逻辑和两个交互入口。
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


def _names(slots):
    return [None if s is None else s[1]["name"] for s in slots]


def test_always_five_slots():
    slots = launcher.plan_home_slots(["A"], [{"name": "A"}, {"name": "B"}])
    assert len(slots) == 5
    assert _names(slots) == ["A", None, None, None, None]


def test_empty_home_is_five_placeholders():
    slots = launcher.plan_home_slots([], [{"name": "A"}])
    assert len(slots) == 5
    assert _names(slots) == [None] * 5


def test_user_order_kept_and_dangling_skipped():
    """首页按用户排的顺序走；清单里找不到的名字跳过，但格子数不变。"""
    catalog = [{"name": "影视TV"}, {"name": "直播"}, {"name": "相册"}]
    slots = launcher.plan_home_slots(["相册", "已卸载的应用", "影视TV"], catalog)
    assert _names(slots) == ["相册", "影视TV", None, None, None]


def test_duplicate_names_ignored():
    catalog = [{"name": "A"}, {"name": "B"}]
    slots = launcher.plan_home_slots(["A", "A", "B"], catalog)
    assert _names(slots) == ["A", "B", None, None, None]


def test_more_than_five_is_capped():
    catalog = [{"name": n} for n in "ABCDEFG"]
    slots = launcher.plan_home_slots(list("ABCDEFG"), catalog)
    assert len(slots) == 5
    assert _names(slots) == ["A", "B", "C", "D", "E"]


def test_slot_index_points_into_catalog():
    """真实格子的下标必须指向 catalog 自身，打开应用靠它。"""
    catalog = [{"name": "X"}, {"name": "Y"}, {"name": "Z"}]
    slots = launcher.plan_home_slots(["Z"], catalog)
    idx, app = slots[0]
    assert idx == 2 and app is catalog[2]


def test_placeholder_ok_shows_panel_hint():
    """占位格按 OK 只能提示，不能顺手打开别的应用。"""
    src = open(SRC, encoding="utf-8").read()
    assert '"未添加"' in src or "PLACEHOLDER_TEXT" in src
    assert "请在面板添加应用" in src
    act = src.split("def _activate_home_slot", 1)[1].split("def ", 1)[0]
    assert "placeholder" in act
    assert act.index("_home_add_hint") < act.index("open_app"), \
        "占位必须先弹提示再返回，不能走到 open_app"


def test_apply_conf_live_paints_placeholders():
    """清单热更新时空格也要重画成占位，而不是 hide 掉。"""
    src = open(SRC, encoding="utf-8").read()
    live = src.split("def _apply_conf_live", 1)[1].split("def ", 1)[0]
    assert "plan_home_slots" in live
    assert "_paint_home_slot" in live
    assert "btn.hide()" not in live
