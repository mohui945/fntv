#!/usr/bin/env python3
# coding: utf-8
"""首页布局的「钉位」语义单测。

背景（真机 2026-12-12 反馈「安装后图标默认在第三行」）：相册条目里留着
pos=[0,2]。这不是默认值——默认排法是行优先，全新安装必然落在 (0,0) 起。
pos 是某次拖动保存时把「当时的自动位置」写成了钉子：那时前两行被天气(2×2)
和仪表盘(1×2)占着，相册被挤到第三行，一存就永远钉在那儿，插件后来卸了它也
不回来。

所以这里测三件事：
  1. _layout_auto_pos 能算出「一条钉子都没有时会落在哪」；
  2. 拖到那个位置时不写 pos（不留钉子，历史脏钉子拖回原位就自愈）；
  3. _layout_reset 把应用与插件的位置一把清空，回到默认排法。

跑法：
    python3 tests/test_home_layout_reset.py
"""

import importlib.util
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="panel-layout-")
    old = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    try:
        import panel
        return panel, tmp, old
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


panel, _TMP, _OLD = _load_panel()


_spec = importlib.util.spec_from_file_location(
    "tv_home_grid", os.path.join(SRC, "tv_home_grid.py"))
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)
panel.home_grid = G


class _FakePlugin:
    """只实现 _layout_reset / _layout_move 用到的那两个方法。"""

    def __init__(self, entries):
        self.entries = entries            # [{id, pos}]，就地改
        self.calls = []

    def enabled_plugins(self, path=None):
        return [dict(e) for e in self.entries]

    def app_records(self, path=None):
        """网格清单里也要有插件记录，这里只测应用位置，插件留空即可。"""
        return []

    def set_pos(self, pid, pos, path=None):
        self.calls.append((pid, pos))
        for e in self.entries:
            if e["id"] == pid:
                if pos is None:
                    e.pop("pos", None)
                else:
                    e["pos"] = list(pos)
                return e
        return None


def _setup(monkeypatch, apps, home=None, plugins=None):
    conf = {"home": home if home is not None else [a["name"] for a in apps],
            "apps": apps}
    writes = []

    monkeypatch.setattr(panel, "_tv_conf_load", lambda: conf, raising=True)
    monkeypatch.setattr(panel, "_tv_apps_write",
                        lambda home, apps: writes.append((home, apps)) or True,
                        raising=True)
    fake = _FakePlugin(plugins or [])
    monkeypatch.setattr(panel, "tv_plugin", fake, raising=True)
    return conf, writes, fake


def test_auto_pos_ignores_existing_pins(monkeypatch):
    """相册被钉在 (0,2)，算「一条钉子都没有」时它该回到第 1 行的第 3 格。"""
    apps = [
        {"name": "影视TV", "type": "native"},
        {"name": "直播", "type": "native"},
        {"name": "相册", "type": "url", "pos": [0, 2]},
    ]
    _setup(monkeypatch, apps)
    assert panel._layout_auto_pos("n:相册") == (2, 0)


def test_dragging_back_to_auto_pos_drops_the_pin(monkeypatch):
    """拖到「本来就会自动落」的格子，不该写 pos。"""
    apps = [
        {"name": "影视TV", "type": "native"},
        {"name": "直播", "type": "native"},
        {"name": "相册", "type": "url", "pos": [0, 2]},
    ]
    _conf, writes, _fake = _setup(monkeypatch, apps)
    ok, why = panel._layout_move("n:相册", [2, 0])
    assert ok, why
    assert "pos" not in apps[2]          # 钉子被摘掉
    assert writes                        # 确实落了一次盘


def test_dragging_elsewhere_keeps_the_pin(monkeypatch):
    """拖到别的地方还是钉子：那是用户的意思，不能自作聪明抹掉。"""
    apps = [{"name": "影视TV", "type": "native"},
            {"name": "相册", "type": "url"}]
    _conf, _writes, _fake = _setup(monkeypatch, apps)
    ok, why = panel._layout_move("n:相册", [4, 3])
    assert ok, why
    assert apps[1]["pos"] == [4, 3]


def test_reset_clears_app_and_plugin_pins(monkeypatch):
    apps = [{"name": "影视TV", "type": "native"},
            {"name": "相册", "type": "url", "pos": [0, 2]}]
    plugins = [{"id": "weather", "pos": [3, 0]}, {"id": "sysmon"}]
    _conf, writes, fake = _setup(monkeypatch, apps, plugins=plugins)
    ok, why, cleared = panel._layout_reset()
    assert ok, why
    assert "pos" not in apps[1]
    assert all("pos" not in e for e in plugins)
    assert cleared == 2                  # 应用一个 + 插件一个
    assert writes


def test_reset_is_idempotent(monkeypatch):
    """已经全是默认排法时，再点一次不报错、也不算清掉东西。"""
    apps = [{"name": "影视TV", "type": "native"}]
    _conf, _writes, _fake = _setup(monkeypatch, apps)
    ok, why, cleared = panel._layout_reset()
    assert ok, why
    assert cleared == 0


def test_new_install_lands_on_first_row(monkeypatch):
    """全新安装（默认三条、无插件、无钉子）一定从第一行开始。"""
    apps = [{"name": "影视TV", "type": "native"},
            {"name": "直播", "type": "native"},
            {"name": "相册", "type": "url"}]
    _setup(monkeypatch, apps)
    for name, x in (("影视TV", 0), ("直播", 1), ("相册", 2)):
        assert panel._layout_auto_pos("n:" + name) == (x, 0)


def test_teardown():
    shutil.rmtree(_TMP, ignore_errors=True)
    if _OLD is None:
        os.environ.pop("TRIM_PKGVAR", None)
    else:
        os.environ["TRIM_PKGVAR"] = _OLD


if __name__ == "__main__":
    import inspect
    fns = [(n, f) for n, f in sorted(globals().items())
           if n.startswith("test_") and callable(f)]

    class _MP:
        """极简 monkeypatch，便于直接 python3 跑。"""

        def __init__(self):
            self._undo = []

        def setattr(self, obj, name, value, raising=True):
            self._undo.append((obj, name, getattr(obj, name, None)))
            setattr(obj, name, value)

        def undo(self):
            for obj, name, old in reversed(self._undo):
                setattr(obj, name, old)

    failed = 0
    for name, fn in fns:
        mp = _MP()
        args = [mp] if inspect.signature(fn).parameters else []
        try:
            fn(*args)
            print("PASS %s" % name)
        except AssertionError as exc:
            failed += 1
            print("FAIL %s %s" % (name, exc))
        finally:
            mp.undo()
    sys.exit(1 if failed else 0)
