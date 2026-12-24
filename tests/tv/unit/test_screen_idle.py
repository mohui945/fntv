# -*- coding: utf-8 -*-
"""桌面息屏时间：面板能改、启动器真按新值判。

2026-12-11 用户要求「TV 面板加桌面息屏时间调整的入口」。
原来阈值写死在启动器里（SCREEN_IDLE_SEC，默认 600 秒），面板上没有任何入口，
想改成 30 分钟只能去 ssh 改环境变量、还得重启整个桌面。

第一版把值写进了 desktop.conf，面板显示保存成功、真机却照旧 10 分钟关屏——
conf 是 root 0600（里面还有面板口令），读它的启动器跑在桌面用户下，一读就被
权限挡回来，函数静默回落默认值。所以现在存独立文件 screen.json（0644），
跟 display.json 一个路子。这里锁住的正是「面板写的地方 = 启动器读的地方」。
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PANEL = REPO / "app" / "server" / "panel.py"
LAUNCHER = REPO / "app" / "server" / "fnos-tv-launcher.py"
DISPLAY = REPO / "app" / "server" / "fnos_tv_launcher_display.py"


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    etc = tmp_path / "fnos-desktop"
    var = tmp_path / "fnos-desktop-var"
    etc.mkdir()
    var.mkdir()
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    monkeypatch.setenv("TRIM_PKGVAR", str(var))
    monkeypatch.setenv("TRIM_APPDEST", str(tmp_path / "fnos-desktop-dest"))
    monkeypatch.setenv("FNOS_TV_SCREEN_CONF", str(tmp_path / "screen.json"))
    for name in [n for n in sys.modules if n.startswith("panel_idle")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location("panel_idle", PANEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_default_is_ten_minutes(panel):
    """没设置时必须等于改造前写死的 600 秒，升级不能悄悄改变原有行为。"""
    assert panel.SCREEN_IDLE_DEFAULT == 600
    assert panel.read_screen_idle() == 600


@pytest.mark.parametrize("value", [0, 300, 900, 3600])
def test_write_then_read_roundtrip(panel, value):
    panel.write_screen_idle(value)
    assert panel.read_screen_idle() == value
    assert json.loads(Path(panel.SCREEN_CONF).read_text())["idle_sec"] == value


def test_write_clamps_and_is_world_readable(panel):
    panel.write_screen_idle(99999)
    assert panel.read_screen_idle() == panel.SCREEN_IDLE_MAX
    panel.write_screen_idle(-30)
    assert panel.read_screen_idle() == 0
    # 启动器跑在桌面用户下，文件必须是可读的（别又踩 0600 那个坑）
    assert Path(panel.SCREEN_CONF).stat().st_mode & 0o444 == 0o444


def test_broken_file_falls_back_to_default(panel):
    Path(panel.SCREEN_CONF).write_text("{ not json", encoding="utf-8")
    assert panel.read_screen_idle() == 600
    Path(panel.SCREEN_CONF).write_text('{"idle_sec": "abc"}', encoding="utf-8")
    assert panel.read_screen_idle() == 600


def test_panel_wires_both_ends():
    # panel.py 现已拆分为路由与静态页模块：页面、接口各自在对应模块中。
    routes = (REPO / "app" / "server" / "panel_routes_system.py").read_text(encoding="utf-8")
    static = (REPO / "app" / "server" / "panel_static.py").read_text(encoding="utf-8")
    # 页面真有这个下拉，前端读取与提交都带着它
    assert '<select id="idleSec">' in static
    assert 'value="0">不自动息屏' in static
    assert 'value="600">10 分钟（默认）' in static
    assert "c.screen_idle_sec" in static
    assert "screen_idle_sec:($('idleSec')" in static
    # GET 注入、POST 单独校验落盘（不进 desktop.conf）
    assert 'conf["screen_idle_sec"] = str(_P.read_screen_idle())' in routes
    assert '_P.write_screen_idle(idle_sec)' in routes
    # 曾经把它塞进 desktop.conf 的键表/白名单，现在不能再回去
    for src in (PANEL.read_text(encoding="utf-8"), routes, static):
        assert '"screen_idle_sec": "600"' not in src


def test_launcher_reads_the_same_file():
    """启动器必须读 screen.json，而不是照模块常量、也不是读 0600 的 desktop.conf。"""
    src = LAUNCHER.read_text(encoding="utf-8")
    disp = DISPLAY.read_text(encoding="utf-8")
    # 读 screen.json 的底层实现已拆到显式显示模块
    assert "def desktop_conf_screen_idle()" in disp
    assert 'SCREEN_CONF = os.environ.get("FNOS_TV_SCREEN_CONF")' in disp
    assert "/usr/local/share/fnos-tv/screen.json" in disp
    assert 'json.load(fh).get("idle_sec")' in disp
    assert "DESKTOP_CONF_PATH" not in disp, "还在读 root 0600 的 desktop.conf"
    assert "desktop_conf_screen_idle" in src, "启动器必须显式导入显示模块的读取函数"

    start = src.index("def _screen_idle_tick(self)")
    seg = src[start:start + 2600]
    assert "sec = desktop_conf_screen_idle()" in seg
    assert "sec <= 0" in seg, "0 要真的跳过自动关屏"
    assert "idle >= sec * 1000" in seg
    assert "SCREEN_IDLE_SEC * 1000" not in seg, "还在用写死的常量"
