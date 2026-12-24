"""B-07 / C-04：清单条目为 0 与 20 时的鲁棒性（独立会话，配置不同）。

主页一行只放得下 5 张大卡片：超过 5 个必须给提示并引导到「全部应用」，
而不是把卡片挤出屏幕——那样焦点会跑到看不见的地方，遥控器就"按丢了"。

「全部应用」页是**固定网格 + 分页**（每页 cols*rows 个，最后一行再按 Down
翻页），不是一屏铺完。所以「20 项全部可达」要跨页验证，这是本文件下面两条
用例的契约。
"""
import pytest

from harness import TV


def _goto_top(tv, limit=30):
    """把列表焦点挪回第一项：Up 会一页一页往上退，顶到头就不动了。

    列表页会记住上次焦点（Escape 回首页再 Down 进来还在原处），所以凡是要
    「从第一个开始扫」的用例都得先回顶，否则起始位置不同结果就飘。
    """
    for _ in range(limit):
        cur = tv.state().get("focus")
        tv.key("Up", settle=0.05)
        if tv.state().get("focus") == cur:
            return


def _walk_list(many_tv, target=None, limit=200):
    """把列表页能聚焦到的条目走一遍（会跨页），返回按访问顺序的焦点名。

    遍历规则要对齐产品的导航语义：Down 会**保留列号**（从行尾按 Down 落到
    下一行同列），Left 到列首只是 clamp（不会翻页）。所以「先回行首 → 扫到
    行尾 → 再下一行」才能覆盖每个格子；只按 Right/Down 一路走会漏掉每行前几项
    （第一版就是这么错的：20 项只走到 12 项）。
    """
    seen = []
    steps = 0

    def focus():
        return many_tv.state().get("focus")

    def press(key, cur):
        """按一下键，返回 (新焦点, 是否发生变化)。"""
        nonlocal steps
        steps += 1
        if steps > limit:
            return cur, False
        many_tv.key(key, settle=0.04)
        nxt = focus()
        return nxt, nxt != cur

    while steps <= limit:
        # 1) 回本行行首
        cur = focus()
        while True:
            cur, moved = press("Left", cur)
            if not moved or steps > limit:
                break
        # 2) 扫到行尾，沿途记录
        cur = focus()
        while True:
            if cur and cur not in seen:
                seen.append(cur)
            if target and cur == target:
                return seen
            cur, moved = press("Right", cur)
            if not moved or steps > limit:
                break
        # 3) 下一行（到最后一页最后一行时 Down 不动，结束）
        cur = focus()
        cur, moved = press("Down", cur)
        if not moved:
            break
    return seen


@pytest.fixture(scope="module")
def empty_tv():
    t = TV()
    t.start(apps=[])
    t.wait_state(lambda s: s.get("page") == "home", what="空清单主页")
    yield t
    t.stop()


@pytest.fixture(scope="module")
def many_tv():
    t = TV()
    t.start(apps=[{"name": "应用%02d" % i, "url": "PAGE/index.html#%d" % i, "icon": ""}
                  for i in range(20)])
    t.wait_state(lambda s: s.get("page") == "home", what="20 项主页")
    yield t
    t.stop()


def test_empty_apps_no_crash(empty_tv):
    st = empty_tv.state()
    # 清单为空时主页一张卡都不许画；状态里的 apps 恒含「语音助手」入口
    # （启动器把它并进 catalog，见 _build_home），所以是 1 不是 0 —— 它只活在
    # 「全部应用」里，不进首页。
    assert st["tiles"] == 0, "空清单还画了 %d 张卡片" % st["tiles"]
    assert st["apps"] == 1, "空清单只该剩语音助手入口，实际 %d" % st["apps"]
    for k in ("Down", "Up", "Left", "Right", "Return", "Escape"):
        empty_tv.key(k, settle=0.1)
    empty_tv.assert_alive()
    empty_tv.assert_no_traceback()
    shot = empty_tv.shot("B07-empty")
    empty_tv.assert_not_black(shot, min_mean=10)


def test_many_apps_home_capped(many_tv):
    st = many_tv.state()
    assert st["apps"] == 21, "20 项 + 语音助手入口，实际 %d" % st["apps"]
    assert st["tiles"] == 5, "主页应只放 5 张卡片，其余提示进全部应用（实际 %d）" % st["tiles"]
    shot = many_tv.shot("C04-home-20apps")
    many_tv.assert_not_black(shot, min_mean=20)
    many_tv.assert_focus_visible(shot)


def test_many_apps_list_reaches_last(many_tv):
    many_tv.key("Down")
    st = many_tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    per_page = st["list_items"]
    assert per_page >= 1, "列表页一个条目都没渲染出来"
    assert per_page <= 20, "单页渲染了 %d 项，分页失效了" % per_page
    # 跨页把所有条目走一遍，断言 20 项全部可达——不能有"看不见也选不到"的死角
    _goto_top(many_tv)
    seen = _walk_list(many_tv)
    assert len(seen) == 21, "列表页只能走到 %d/21 项：%s" % (len(seen), seen)
    assert seen[-1] == "语音助手", "列表末尾应是语音助手：%s" % seen[-3:]
    assert "应用19" in seen, "最后一条网页应用不可达：%s" % seen[-3:]
    many_tv.assert_alive()
    many_tv.assert_no_traceback()
    many_tv.key("Escape")
    many_tv.wait_state(lambda s: s.get("page") == "home", what="回主页")


def test_many_apps_open_last_entry(many_tv):
    many_tv.key("Down")
    many_tv.wait_state(lambda s: s.get("page") == "list", what="列表页")
    # 列表会记住上一次的焦点：上一条用例把焦点留在了最末的「语音助手」上，
    # 直接从那儿走会漏掉前面所有行（第一版就是这么「走不到应用19」的）。
    _goto_top(many_tv)
    # 不写死行列/每页数量：直接走到「应用19」再确认
    _walk_list(many_tv, target="应用19")
    st = many_tv.state()
    assert st["focus"] == "应用19", "走不到最后一项，当前焦点：%s" % st["focus"]
    many_tv.key("Return")
    st = many_tv.wait_state(lambda s: s.get("page") == "web", what="打开最后一项")
    assert "#19" in st["url"], st["url"]
    many_tv.go_home()
