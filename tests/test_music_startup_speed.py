"""音乐TV 启动速度回归：首帧不被 mpv/语音索引/全量页面构建拖住。"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUSIC = ROOT / "app" / "native" / "music-tv"


def _src(rel):
    return (MUSIC / rel).read_text(encoding="utf-8")


def test_black_splash_is_short_and_finish_repaints():
    src = _src("main.py")
    tree = ast.parse(src)
    splash_ms = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "SPLASH_MS":
                    splash_ms = ast.literal_eval(node.value)
    assert splash_ms is not None and splash_ms <= 300
    finish = src[src.index("    def finish(self):"):src.index("    def hideEvent")]
    assert "repaint()" in finish


def test_pages_are_lazy_imported_and_built():
    src = _src("main.py")
    # 顶层不再导入非首页页面类，首次导航时在 _make_page 里按需导入
    top = src[:src.index("from ui.pages.home import HomePage")]
    for mod in ("me", "list", "artist", "album", "player", "settings", "eq", "login"):
        assert not re.search(r"^from ui\.pages\." + mod + r" import", top, re.M)
    build = src[src.index("    def _build_pages"):src.index("    def _make_page")]
    assert 'self._ensure_page("home")' in build
    assert "MePage" not in build
    make = src[src.index("    def _make_page"):src.index("    def _ensure_page")]
    assert "from ui.pages.player import PlayerPage" in make
    assert "from ui.pages.login import LoginPage" in make
    nav = src[src.index("    def _on_navigate"):src.index("    def _on_exit_request")]
    assert 'self._ensure_page(action) is not None' in nav
    assert "--arg" not in nav and "action in self.pages" not in nav


def test_voice_ctl_and_auth_do_not_block_first_paint():
    src = _src("main.py")
    tail = src[src.index("    run_bg(lambda: ensure_auth(ctx)"):]
    assert "QTimer.singleShot(80, _start_ctl_later)" in tail
    # ctl 不再在 app.exec() 之前同步启动
    exec_pos = tail.index("rc = app.exec()")
    sched_pos = tail.index("QTimer.singleShot(80, _start_ctl_later)")
    assert sched_pos < exec_pos
    assert "run_bg(ctx.login_if_needed" not in src


def test_mpv_is_started_lazily_on_first_play():
    src = _src("core/playback.py")
    init = src[src.index("    def __init__(self, ctx):"):src.index("    def _mpv_running")]
    assert "self.mpv.start()" not in init
    load = src[src.index("        def ok(playable):"):src.index("        def err(e):")]
    assert "_ensure_mpv()" in load
    assert "_mpv_started" in src
    assert "_pending_af" in src


def test_home_loads_playlists_and_favorites_in_parallel():
    src = _src("ui/pages/home.py")
    work = src[src.index("    def _load_work"):src.index("    def _on_data")]
    assert "ThreadPoolExecutor" in work
    assert "provider.playlists" in work
    assert "provider.favorites" in work
