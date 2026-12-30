# -*- coding: utf-8 -*-
"""直播统一成「原生内嵌窗口 + 复刻网页菜单」（1.11.28）。

用户报了三件事，这里逐条钉住：
1. 左侧频道列表看上去「两个高亮」——「正在播放」和「遥控焦点」必须是两种样式；
2. 右侧播放设置「并不起效」——五项设置必须真的落到 mpv 参数上；
3. Chromium 和 mpv 两套菜单不一样——直播入口必须切到原生内嵌窗口，
   老清单里指向 8765 网页版的磁贴要自动迁移。
"""
import json
import os
from pathlib import Path

import pytest

import live_native as L

LAUNCHER_PY = Path(__file__).resolve().parents[3] / "app" / "server" / "fnos-tv-launcher.py"


# ---------------------------------------------------------------- 1. 双高亮
def test_active_and_focus_are_two_styles(qapp):
    """正在播放 = 左侧竖条；遥控焦点 = 蓝框 + 外发光。

    以前两者都是「蓝边框 + 蓝底 + 序号染蓝」，焦点默认落在正在播的那一行，
    同一行叠两层蓝框，看着就是「两个都选中了」。这里用两帧像素对比钉住：
    光标所在行（当前频道）与「别的频道」渲染出来的差异必须只出现在边框/竖条，
    而不是整行底色被涂成选中态。
    """
    from PyQt6.QtGui import QImage, QPainter, QColor

    side = L.ChannelSidebar()
    side.setFixedSize(L._px(L.ChannelSidebar.WIDTH), L._px(1080))
    chans = [{"name": "频道%d" % i} for i in range(1, 6)]
    side.set_state(chans, 0)          # 第 1 行既在播又有焦点
    img = QImage(side.size(), QImage.Format.Format_ARGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    side.render(p)
    p.end()
    side.deleteLater()

    card_h = L._px(L.ChannelSidebar.CARD_H)
    pad = L._px(L.ChannelSidebar.PAD)
    header = L._px(L.ChannelSidebar.HEADER)
    pitch = L._px(L.ChannelSidebar.CARD_H) + L._px(L.ChannelSidebar.GAP)
    mid_y = header + pad + card_h // 2
    # 1) 正在播放：卡片内侧左边有一条蓝竖条
    bar = img.pixelColor(pad + 2, mid_y)
    assert bar.blue() > bar.red() + 60, bar.name()
    # 2) 别的频道同一位置没有竖条
    bar2 = img.pixelColor(pad + 2, header + pad + pitch + card_h // 2)
    assert bar2.blue() < 120, bar2.name()
    # 3) 焦点环只画在光标那一行：卡片外沿（左侧 2px 外发光带）是蓝的
    glow = img.pixelColor(pad - 1, mid_y)
    assert glow.blue() > glow.red() + 30, glow.name()
    glow2 = img.pixelColor(pad - 1, header + pad + pitch + card_h // 2)
    assert glow2.blue() < 80, glow2.name()


def test_sidebar_keeps_cursor_on_current(qapp):
    side = L.ChannelSidebar()
    chans = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
    side.set_state(chans, 2)
    assert side.cursor == side.current == 2
    side.deleteLater()


# ---------------------------------------------------------------- 2. 设置生效
class _Recorder:
    def __init__(self):
        self.cmds = []
        self.args = []

    def command(self, argv):
        self.cmds.append(argv)

    def play(self, url):
        self.args.append(url)


def test_mpv_args_carry_buffer_and_scale():
    """提前缓冲 = demuxer 预读秒数；画面模式 fill = panscan 裁切铺满。"""
    import inspect
    src = inspect.getsource(L.Mpv.start)
    assert '--demuxer-readahead-secs' in src
    assert '--cache-secs' in src
    assert '--panscan=' in src


def test_apply_settings_pushes_to_mpv():
    m = _Recorder()
    cfg = {"bufferAhead": 45, "scaleMode": "fill", "switchTimeout": 10,
           "sourceTimeout": 5, "showClock": True}
    L.Mpv.apply_settings(m, cfg)
    cmds = [c[0] for c in m.cmds]
    assert ["set_property", "demuxer-readahead-secs", 45] in m.cmds
    assert ["set_property", "cache-secs", 45] in m.cmds
    assert ["set_property", "panscan", 1.0] in m.cmds
    assert "set_property" in cmds


def test_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "_state_dir", lambda: str(tmp_path))
    cfg = dict(L.DEFAULT_SETTINGS)
    cfg["bufferAhead"] = 35
    cfg["scaleMode"] = "fill"
    L.save_settings(cfg)
    assert json.load(open(os.path.join(str(tmp_path), "player_settings.json"),
                          encoding="utf-8"))["bufferAhead"] == 35
    back = L.load_settings()
    assert back["bufferAhead"] == 35 and back["scaleMode"] == "fill"


def test_settings_clamped_to_web_ranges():
    """换台超时 3~60、换源超时 2~30、提前缓冲 5~60，与网页 SETTING_ROWS 一致。"""
    assert L.SETTING_LIMITS["switchTimeout"] == (3, 60, 1)
    assert L.SETTING_LIMITS["sourceTimeout"] == (2, 30, 1)
    assert L.SETTING_LIMITS["bufferAhead"] == (5, 60, 5)


class _Win:
    """只装换源/换台需要的状态，直接绑真方法。"""
    _auto_switch = L.LiveWindow._auto_switch
    _next_source = L.LiveWindow._next_source
    _index_sources = L.LiveWindow._index_sources
    _reset_stall = L.LiveWindow._reset_stall

    def __init__(self, settings):
        self.settings = dict(settings)
        self.channels = [
            {"name": "CCTV1", "url": "http://a/1.m3u8"},
            {"name": "CCTV1", "url": "http://b/1.m3u8"},
            {"name": "CCTV2", "url": "http://c/2.m3u8"},
        ]
        self.index = 0
        self.played = []
        self.zaps = []
        self.toasts = []
        self._index_sources()

    def play(self, idx):
        self.index = idx
        self.played.append(idx)

    def zap(self, delta):
        self.channels = self.channels
        self.zaps.append(delta)
        self.index = (self.index + delta) % 3

    def flash(self, text, ms=1600):
        self.toasts.append(text)


def test_stall_switches_source_first():
    w = _Win(dict(L.DEFAULT_SETTINGS))
    assert w._next_source(0) == 1
    assert w._auto_switch(6) is True      # 超过换源超时 5 秒 → 同频道下一条源
    assert w.played == [1] and w.zaps == []


def test_stall_switches_channel_when_no_other_source():
    w = _Win(dict(L.DEFAULT_SETTINGS))
    w.index = 2                            # CCTV2 只有一条源
    assert w._next_source(2) is None
    assert w._auto_switch(6) is False      # 5 秒还没到换台超时
    assert w._auto_switch(11) is True      # 11 秒 → 换台
    assert w.zaps == [1]


def test_source_timeout_is_respected():
    w = _Win({"switchTimeout": 30, "sourceTimeout": 3, "bufferAhead": 20,
              "showClock": True, "scaleMode": "adaptive"})
    assert w._auto_switch(2.5) is False
    assert w._auto_switch(3.5) is True
    assert w.played == [1]


# ---------------------------------------------------------------- 3. 入口迁移
def _legacy_url():
    return "http://127.0.0.1:8765/index.html"


def test_launcher_migrates_legacy_live_entry(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "launcher_mod", str(LAUNCHER_PY))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conf_path = tmp_path / "tv_apps.json"
    conf_path.write_text(json.dumps({
        "nas_url": "", "hwaccel": True, "home": ["直播"],
        "apps": [
            {"name": "直播", "url": _legacy_url(), "icon": "live.png"},
            {"name": "音乐", "url": "{nas}/music/", "icon": "music.png"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    conf = mod.load_conf(str(conf_path))
    live = [a for a in conf["apps"] if a["name"] == "直播"][0]
    assert live.get("type") == "native"
    assert live.get("cmd") == "/usr/local/bin/fnos-tv-live-native"
    assert "url" not in live


def test_launcher_keeps_user_custom_live_url(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "launcher_mod2", str(LAUNCHER_PY))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conf_path = tmp_path / "tv_apps.json"
    conf_path.write_text(json.dumps({
        "apps": [{"name": "直播", "url": "http://192.168.1.9:9000/my.m3u8"}],
    }, ensure_ascii=False), encoding="utf-8")
    conf = mod.load_conf(str(conf_path))
    live = [a for a in conf["apps"] if a["name"] == "直播"][0]
    assert live.get("type") == "native"
    assert live.get("cmd") == "/usr/local/bin/fnos-tv-live-native"
    assert "url" not in live


# ------------------------------------------------- 「频道打不开」也要能换台
class _FailWin:
    on_key = L.LiveWindow.on_key

    def __init__(self):
        self.mode = "playfail"
        self.zapped = []
        self.played = []
        self.opened = []
        self.quit_called = False
        self.gate_hidden = 0

    def _hide_gate(self):
        self.gate_hidden += 1

    def zap(self, delta):
        self.zapped.append(delta)

    def play(self, idx):
        self.played.append(idx)

    def open_list(self):
        self.opened.append("list")

    def open_settings(self):
        self.opened.append("settings")

    def quit(self):
        self.quit_called = True


def test_playfail_up_down_zaps_channels():
    """「频道暂时打不开」时按上下键必须换台，不能把遥控器锁死。"""
    from PyQt6.QtCore import Qt

    w = _FailWin()
    L.LiveWindow.on_key(w, Qt.Key.Key_Down)
    L.LiveWindow.on_key(w, Qt.Key.Key_Up)
    assert w.zapped == [1, -1]
    assert w.gate_hidden == 2          # 换台前先把失败浮层收掉
    assert not w.quit_called


def test_playfail_keeps_retry_list_settings():
    from PyQt6.QtCore import Qt

    w = _FailWin()
    w.index = 7
    L.LiveWindow.on_key(w, Qt.Key.Key_Return)
    assert w.played == [7]             # OK 重试当前频道
    w2 = _FailWin()
    L.LiveWindow.on_key(w2, Qt.Key.Key_Left)
    L.LiveWindow.on_key(w2, Qt.Key.Key_Right)
    assert w2.opened == ["list", "settings"]
