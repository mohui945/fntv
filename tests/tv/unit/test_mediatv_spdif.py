# -*- coding: utf-8 -*-
"""电影音频源码透传（bitstream）：面板要存得住，影视TV 起播要真带上。

背景（2026-12-11 用户要求「在面板加源码透传开关」）：
面板里其实早有一个「音频直通」下拉，影视TV 播放页也有同样的开关，但两处
都只在**用户手动切换那一刻** set_prop —— `start_mpv()` 构造 mpv 时压根没传
`--audio-spdif`。结果就是：面板里开着、重开应用、换部片，直通就没了，看着
像「设了没用」。这里锁两条：
  1. 面板写进影视TV 用户配置的 audio_spdif 能原样读回来；
  2. 影视TV 每次起播都按配置重新决定 `--audio-spdif`（顺带重读配置，
     面板改完下一次起播就生效，不用退出应用）。
"""
import importlib.util
import os
import pwd
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PANEL = REPO / "app" / "server" / "panel.py"
PLAYER = REPO / "app" / "native" / "media-tv" / "ui" / "pages" / "player.py"
ROUTES_MEDIA = REPO / "app" / "server" / "panel_routes_media.py"
STATIC = REPO / "app" / "server" / "panel_static.py"


def _pick_test_user():
    for ent in pwd.getpwall():
        if 1000 <= ent.pw_uid < 60000 and ent.pw_dir.startswith("/home/"):
            return ent.pw_name
    return ""


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    etc = tmp_path / "fnos-desktop"
    var = tmp_path / "fnos-desktop-var"
    etc.mkdir()
    var.mkdir()
    monkeypatch.setenv("TRIM_PKGETC", str(etc))
    monkeypatch.setenv("TRIM_PKGVAR", str(var))
    monkeypatch.setenv("TRIM_APPDEST", str(tmp_path / "fnos-desktop-dest"))
    for name in [n for n in sys.modules if n.startswith("panel_spdif")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location("panel_spdif", PANEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_mediatv_config_roundtrips_audio_spdif(panel, tmp_path, monkeypatch):
    """面板写入 audio_spdif=1/0，读回来必须一致（影视TV 就从这里取）。"""
    cfg = tmp_path / "media-home" / ".config" / "fn-media-tv" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('{"server": "http://127.0.0.1:5666"}', encoding="utf-8")
    user = _pick_test_user()
    if not user:
        pytest.skip("本机没有普通用户，改不了属主")
    monkeypatch.setattr(panel, "media_tv_config_path",
                        lambda create=False: (str(cfg), user))

    panel.write_media_tv_config({"audio_spdif": 1})
    data, _u, path = panel.read_media_tv_config()
    assert path == str(cfg)
    assert data["audio_spdif"] == 1
    assert data["server"] == "http://127.0.0.1:5666", "其它字段不能被顺手清掉"

    panel.write_media_tv_config({"audio_spdif": 0})
    assert panel.read_media_tv_config()[0]["audio_spdif"] == 0

    # 属主必须是桌面用户：root 写完不交还，应用（普通用户）读不到
    ent = pwd.getpwnam(user)
    assert os.stat(cfg).st_uid == ent.pw_uid, "配置文件的属主没交还给桌面用户"


def test_media_save_accepts_spdif_flag():
    """面板 /api/mediatv/save 必须把 audio_spdif 收下来（前端提交的就是它）。"""
    routes = ROUTES_MEDIA.read_text(encoding="utf-8")
    static = STATIC.read_text(encoding="utf-8")
    assert 'patch["audio_spdif"] = _flag("audio_spdif", "0")' in routes
    # 前端读取与提交也要在（否则页面显示永远「关」、保存又把它刷回 0）
    assert "$('tvSpdif').value=d.audio_spdif?'1':'0'" in static
    assert "audio_spdif:$('tvSpdif').value" in static


def test_player_passes_spdif_on_every_start():
    """影视TV 每次起播都要按配置把 --audio-spdif 带上。"""
    src = PLAYER.read_text(encoding="utf-8")
    assert 'SPDIF_FORMATS = "ac3,eac3,dts,dts-hd,truehd"' in src
    assert '"--audio-spdif=" + SPDIF_FORMATS' in src

    start = src.index("def start_mpv(self)")
    seg = src[start:start + 3500]
    assert "config.load()" in seg, "起播前没重读配置，面板改了要重开应用才生效"
    assert "extra_args=extra" in seg, "起播没把直通参数交给 mpv"
    # 输出口不是 HDMI 时不能硬送原码（往模拟口塞 EAC3 = 静音），要退回 PCM 并提示
    assert "sink = pulse_default_sink()" in seg
    assert "sink_supports_spdif(sink)" in seg
    assert "已按 PCM 输出" in seg
