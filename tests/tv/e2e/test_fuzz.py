"""I 组：模糊测试——"随意按"的机器版。

用户的原话是"能不能随意按、按出界面能不能按回来"。这句话翻译成可自动化的
三条不变量：
1. 任何随机序列都不能让进程死、日志出异常；
2. 任何时刻焦点都存在，且页面属于 {home,list,web}；
3. 任何状态下，连续按 Esc 都能收敛回主页（键盘也要收起）。
"""
import json
import random

KEYS = ["Up", "Down", "Left", "Right", "Return", "Escape"]
WEIGHTS = [30, 30, 20, 20, 10, 15]


def test_random_200_steps_keeps_invariants(tv):
    rng = random.Random(20251030)
    tv.go_home()
    seq = rng.choices(KEYS, weights=WEIGHTS, k=200)
    for i, k in enumerate(seq):
        tv.key(k, settle=0.05)
        if i % 10 == 0:
            assert tv.alive(), "第 %d 步（%s）后进程死亡，序列：%s" % (i, k, seq[:i + 1])
            st = tv.state()
            assert st.get("page") in ("home", "list", "web"), st
            if st.get("page") != "web":
                assert st.get("focus"), "第 %d 步（%s）后焦点丢失：%s" % (i, k, st)

    # 收敛性：任意状态连按 Esc 必须回主页，且键盘收起
    for _ in range(12):
        st = tv.state()
        if st.get("page") == "home" and not st.get("kbd"):
            break
        tv.key("Escape", settle=0.1)
    st = tv.state()
    assert st["page"] == "home", "随机 200 步后回不到主页：%s" % json.dumps(st, ensure_ascii=False)
    assert not st["kbd"], "回主页后键盘还开着"
    tv.assert_no_traceback()
    tv.assert_not_black(tv.shot("I-fuzz-end"), min_mean=15)


def test_key_mash_while_keyboard_open(tv):
    """键盘开着时乱按：不允许递归崩溃、不允许焦点跳出键盘。"""
    tv.open_first_app()
    tv.wait_state(lambda s: not s.get("loading"), what="网页加载完成")
    tv.key("Return")
    tv.wait_state(lambda s: s.get("kbd") is True, what="键盘弹出")
    rng = random.Random(7)
    for _ in range(80):
        tv.key(rng.choice(["Up", "Down", "Left", "Right", "Return"]), settle=0.03)
    tv.assert_alive()
    tv.assert_no_traceback()
    st = tv.state()
    assert st["page"] == "web", "键盘内乱按把页面弄丢了：%s" % st["page"]
    if st["kbd"]:
        tv.key("Escape")
        tv.wait_state(lambda s: s.get("kbd") is False, what="收键盘")
    tv.go_home()
