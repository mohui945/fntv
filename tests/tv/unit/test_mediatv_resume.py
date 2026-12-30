# -*- coding: utf-8 -*-
"""影视TV 续播回归：继续播放必须从一开始就定位到上次进度。

实际踩到的两个问题：
1. 起播后 mpv 的 IPC 刚连上时文件还没加载，立刻发 seek 会得到
   "error running command" 被静默忽略，继续播放每次从 0 开始；
   现在改为创建 mpv 时传 --start=，加载前就定位。
2. 剧集详情页拉「继续观看」的回调里引用了未定义的 best，每次都抛
   NameError，续播信息/按钮刷新走不到。
"""
import ast
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MPV = REPO / "app" / "native" / "media-tv" / "player" / "mpv.py"
PLAYER = REPO / "app" / "native" / "media-tv" / "ui" / "pages" / "player.py"
DETAIL = REPO / "app" / "native" / "media-tv" / "ui" / "pages" / "detail.py"


def _load_mpv_module(monkeypatch):
    root = REPO / "app" / "native" / "media-tv"
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location("test_mediatv_mpv", MPV)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "select_decoder", lambda: {
        "hwdec": "vaapi", "device": "/dev/dri/renderD128", "env": {}})
    monkeypatch.setattr(mod, "present_args", lambda: ["--x11-present=no",
                                                       "--opengl-swapinterval=0"])
    return mod


def test_mpv_start_arg_is_before_url(monkeypatch):
    mod = _load_mpv_module(monkeypatch)
    p = mod.MpvPlayer(1, "http://x/video.mp4", token="tok", start=298.5)
    args = p.build_args()
    assert "--start=298.500" in args
    assert args.index("--start=298.500") < args.index("http://x/video.mp4")
    # 构造参数不能叫 self.start，否则会覆盖 MpvPlayer.start() 方法
    assert callable(p.start)


def test_mpv_omits_start_arg_for_zero_or_none(monkeypatch):
    mod = _load_mpv_module(monkeypatch)
    for start in (None, 0, 0.5, 1.0):
        args = mod.MpvPlayer(1, "http://x/video.mp4", start=start).build_args()
        assert not any(a.startswith("--start=") for a in args)


def test_player_passes_resume_position_into_mpv_start():
    src = PLAYER.read_text(encoding="utf-8")
    start = src.index("def start_mpv(self)")
    end = src.index("def _restart_mpv(self)")
    seg = src[start:end]
    assert "start = self.position if self.position > 1.0 else None" in seg
    assert "start=start" in seg
    # 不能再在 mpv.start() 后立刻 seek 碰运气
    assert "self.mpv.seek_absolute(self.position)" not in seg


def test_detail_tv_resume_callback_uses_defined_record():
    src = DETAIL.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_load_resume":
            used = {n.id for n in ast.walk(node)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
            assert "best" not in used, "done_tv 引用了未定义的 best"
            seg = ast.get_source_segment(src, node) or ""
            assert "rec = self._match_resume(data, guid)" in seg
            assert "if rec:" in seg
            break
    else:
        raise AssertionError("找不到 _load_resume")
