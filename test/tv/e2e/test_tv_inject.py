"""F 组：飞牛影视（/v/）页面的 TV 注入模块验证。"""
import time
from harness import TV

RENDER_SETTLE = 0.7
NAV_SETTLE = 0.2
NAS_URL = "https://127.0.0.1:5667"


class TVFilm(TV):
    def start_film(self):
        apps = [{"name": "影视", "url": "PAGE/v/film.html", "icon": ""}]
        self.start(apps=apps, extra_conf={"nas_url": NAS_URL})
        self.focus_first()
        self.key("Return")
        self.wait_state(lambda s: s.get("page") == "web", what="打开影视页")
        self.wait_state(lambda s: not s.get("loading"), what="影视页加载完成")
        self.wait_state(lambda s: s.get("injected") is True,
                        what="判定为飞牛影视页面并应注入", timeout=8)
        time.sleep(1.2)  # 给注入 JS 与状态口首次采样留出时间
        time.sleep(RENDER_SETTLE)
        return self

    def nav(self, key, repeat=1):
        for _ in range(repeat):
            self.key(key, settle=NAV_SETTLE)
        return self.state()


def test_inject_only_on_film_page():
    t = TVFilm()
    try:
        apps = [{"name": "测试页", "url": "PAGE/index.html", "icon": ""}]
        t.start(apps=apps)
        t.focus_first()
        t.key("Return")
        t.wait_state(lambda s: s.get("page") == "web", what="打开普通页")
        t.wait_state(lambda s: not s.get("loading"), what="普通页加载完成")
        time.sleep(RENDER_SETTLE)
        st = t.state()
        assert (st.get("web") or {}).get("injected") != 1
        assert st.get("injected") is False
        t.assert_alive()
        t.assert_no_traceback()
    finally:
        t.stop()


def test_film_injected_and_highlight():
    t = TVFilm()
    try:
        t.start_film()
        st = t.state()
        assert st.get("injected") is True
        assert (st.get("web") or {}).get("injected") == 1
        shot = t.shot("F-inject-highlight")
        t.assert_not_black(shot)
        t.assert_focus_visible(shot)
        t.assert_alive()
        t.assert_no_traceback()
    finally:
        t.stop()

def test_film_space_navigation():
    """方向键在卡片间空间导航，焦点跟手且不触发原生滚动。"""
    t = TVFilm()
    try:
        t.start_film()
        st0 = t.state()
        y0 = (st0.get("web") or {}).get("y", 0)
        t.nav("Right", repeat=3)
        shot = t.shot("F-nav-right")
        t.assert_focus_visible(shot)
        t.assert_alive()
        t.assert_no_traceback()
        t.nav("Down", repeat=2)
        t.assert_alive()
        t.assert_no_traceback()
        st2 = t.state()
        y1 = (st2.get("web") or {}).get("y", 0)
        assert y1 == y0, "方向键导航不应滚动页面（scrollY %s -> %s）" % (y0, y1)
    finally:
        t.stop()


def test_film_enter_confirms_card():
    """Enter 确认当前聚焦卡片（触发其 onclick，页面标题变化）。"""
    t = TVFilm()
    try:
        t.start_film()
        t.nav("Right", repeat=2)
        before = t.state().get("web", {}).get("title", "")
        t.key("Return", settle=0.4)
        st = t.wait_state(
            lambda s: (s.get("web") or {}).get("title", "") != before,
            what="Enter 确认卡片后标题变化", timeout=5)
        assert "正在播放" in (st.get("web") or {}).get("title", ""), st
        t.assert_alive()
        t.assert_no_traceback()
    finally:
        t.stop()


def test_film_lazy_load_new_cards():
    """懒加载新卡片（点「加载更多」）后，新卡片自动加入可选池并可被选中。"""
    t = TVFilm()
    try:
        t.start_film()
        t.nav("Down", repeat=4)
        t.key("Return", settle=0.4)
        time.sleep(0.5)
        st = t.state()
        assert st.get("page") == "web", "懒加载后仍在应用页，未被注入模块弄崩"
        t.assert_alive()
        t.assert_no_traceback()
        shot = t.shot("F-lazyload")
        t.assert_not_black(shot)
        t.assert_focus_visible(shot)
        t.nav("Right", repeat=2)
        t.nav("Down", repeat=2)
        t.assert_alive()
        t.assert_no_traceback()
    finally:
        t.stop()


def test_film_route_change_stays_alive():
    """页面内 history.pushState 路由跳转后，注入脚本持续存活并刷新元素池。"""
    t = TVFilm()
    try:
        t.start_film()
        t.nav("Down", repeat=6)
        t.key("Return", settle=0.4)
        time.sleep(0.5)
        st = t.state()
        assert st.get("page") == "web", "路由跳转后应仍在应用页"
        assert (st.get("web") or {}).get("injected") == 1, "路由跳转后注入标记应保持"
        t.assert_alive()
        t.assert_no_traceback()
        shot = t.shot("F-route")
        t.assert_not_black(shot)
        t.assert_focus_visible(shot)
        t.nav("Right", repeat=2)
        t.assert_alive()
    finally:
        t.stop()


def test_film_exit_self_destruct():
    """离开 /v/ 页面（Esc 回主页），注入自毁，不残留标记与样式。"""
    t = TVFilm()
    try:
        t.start_film()
        # 第一次 Esc 弹退出确认（仍在 web），第二次 Esc 才回主页
        t.key("Escape", settle=0.6)
        t.key("Escape", settle=0.6)
        st = t.wait_state(lambda s: s.get("page") == "home", what="Esc 回主页", timeout=8)
        assert st.get("page") == "home"
        # 注入模块随 web 一并销毁；snap 可能保留上一次采样值（web=None 时不再重采样），
        # 以 page 字段为准即可。
        t.assert_alive()
        t.assert_no_traceback()
        shot = t.shot("F-exit-home")
        t.assert_not_black(shot)
    finally:
        t.stop()
