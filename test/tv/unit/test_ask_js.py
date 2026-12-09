"""交棒协议契约：方向键必须换成 ArrowXxx 再问页面（直播左右侧栏依赖它）。"""


def test_ask_js_maps_direction_names(tvmod):
    js = tvmod.MainWindow.ASK_JS
    for name in ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"):
        assert name in js, name
    # 不能把 'left' 这种语义名直接塞给播放页的 navigate()
    assert "up:'ArrowUp'" in js.replace(" ", "")


def test_ask_js_prefers_page_navigate_before_generic_remote(tvmod):
    js = tvmod.MainWindow.ASK_JS
    page_nav = js.index("p.navigate(dir)")
    generic = js.index("r.onKey(a)")
    assert page_nav < generic, "页面自己的导航必须先于通用遥控层"


def test_ask_js_keeps_seek_branch(tvmod):
    js = tvmod.MainWindow.ASK_JS
    assert "fwd" in js and "back" in js
    assert "currentTime" in js
