"""「全部应用」网格导航：左右键走到行尾/行首直接翻页。

真机反馈（2026-11-29）：左右键只在格子里挪，翻页必须按到末行再按下，很别扭。
现在行尾再按右 → 下一页同一排，行首再按左 → 上一页同一排。
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def nav(tvmod, idx, dx=0, dy=0, count=15, cols=5, rows=2, page=0, pages=2):
    return tvmod.plan_list_nav(idx, cols, rows, count, page, pages, dx, dy)


def test_right_at_row_end_turns_to_next_page_same_row(tvmod):
    # 第 1 页第 1 排最后一格（下标 4）再按右 → 第 2 页、第 1 排
    assert nav(tvmod, 4, dx=1, page=0) == ("page", 1, 0)
    # 第 1 页第 2 排最后一格（下标 9）再按右 → 第 2 页、第 2 排
    assert nav(tvmod, 9, dx=1, page=0) == ("page", 1, 1)


def test_left_at_row_start_turns_to_previous_page_same_row(tvmod):
    # 第 2 页第 1 排第一格再按左 → 回第 1 页、第 1 排
    assert nav(tvmod, 0, dx=-1, page=1) == ("page", -1, 0)


def test_moves_inside_page_do_not_flip(tvmod):
    assert nav(tvmod, 2, dx=1, page=0) == ("focus", 3)
    assert nav(tvmod, 3, dx=-1, page=0) == ("focus", 2)
    assert nav(tvmod, 2, dy=1, page=0) == ("focus", 7)
    assert nav(tvmod, 7, dy=-1, page=0) == ("focus", 2)


def test_edges_on_single_page_do_nothing(tvmod):
    # 只有一页时不能翻页，也不能越界
    assert nav(tvmod, 4, dx=1, page=0, pages=1) is None
    assert nav(tvmod, 0, dx=-1, page=0, pages=1) is None


def test_last_item_of_last_page_does_not_turn(tvmod):
    # 末页只剩 5 个（下标 0..4），最后一格再按右不应翻页
    assert nav(tvmod, 4, dx=1, page=1, count=5) is None
    # 末页最后一格按左正常格内移动
    assert nav(tvmod, 4, dx=-1, page=1, count=5) == ("focus", 3)


def test_vertical_paging_keeps_working(tvmod):
    # 第一页最后一行再按下 → 下一页
    assert nav(tvmod, 9, dy=1, page=0) == ("page", 1, None)
    # 上一页第一行再按上 → 上一页（不是回桌面）
    assert nav(tvmod, 2, dy=-1, page=1) == ("page", -1, None)
    # 第二排按上只是回到第一排
    assert nav(tvmod, 7, dy=-1, page=1) == ("focus", 2)
    # 第一页第一行再按上 → None（调用方据此回桌面）
    assert nav(tvmod, 2, dy=-1, page=0) is None


def test_partial_last_row_down_at_last_item_turns_page(tvmod):
    # 一页 7 个（第 2 排只有 2 个），按下标 6（最后一格）按下 → 下一页
    assert nav(tvmod, 6, dy=1, page=0, count=7) == ("page", 1, None)
