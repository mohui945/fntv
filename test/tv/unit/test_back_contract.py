"""返回键分层契约：页面声明根 / 页面自己处理，启动器不能乱退历史。"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def tvmod():
    import fnos_tv_launcher
    return fnos_tv_launcher


def test_back_probe_declares_page_hooks(tvmod):
    js = tvmod.BACK_PROBE_JS
    for hook in ("__fnosTvPlayerRemote", "__fnosTVNative", "__fnosTvBack",
                 "__fnosTvRoot", "fnosTvPlayer"):
        assert hook in js, hook
    assert "ROOT" in js and "HANDLED" in js


def test_player_page_defines_back_and_hides_history_black_hole():
    js = (ROOT / "app/www/tv/js/player.js").read_text(encoding="utf-8")
    assert "window.__fnosTvBack" in js
    # 不能再靠 history.back()：player 是 location.replace 进来的，退回去是空白页
    assert "index.html?list=1" in js


def test_grid_page_is_root():
    js = (ROOT / "app/www/tv/js/app.js").read_text(encoding="utf-8")
    assert "window.__fnosTvBack" in js
    assert "window.__fnosTvRoot = true" in js
