# coding: utf-8 -*-
"""管理面板：影视TV 登录与播放设置分开，保存设置不覆盖登录信息。"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

import panel  # noqa: E402
from panel_static import PAGE  # noqa: E402


def _card(title):
    m = re.search(r'<div class="card" data-tab="media">\s*<h2>%s</h2>(.*?)\n</div>'
                  % re.escape(title), PAGE, re.S)
    assert m, "找不到卡片：%s" % title
    return m.group(1)


def test_tv_login_card_and_settings_card_are_separate():
    login = _card("影视TV 连接")
    settings = _card("影视TV 播放设置")
    assert "tvServer" in login and "tvUser" in login and "tvPass" in login
    assert 'id="tvLogin">保存并登录</button>' in login
    assert "tvDecode" not in login and "tvSave" not in login
    assert 'id="tvSave">保存设置</button>' in settings
    assert "tvServer" not in settings and "tvUser" not in settings and "tvPass" not in settings
    assert "tvLogin" not in settings
    # 字幕清空也能保存：空串照样提交，由后端决定怎么落盘
    assert "subtitle_language:($('tvSubLang').value||'').trim()" in settings or \
           "subtitle_language:($('tvSubLang').value||'').trim()" in PAGE


def test_tv_save_does_not_touch_login_credentials():
    stored = {"server": "http://192.168.5.17:5666", "username": "alice",
              "password": "pw", "token": "tok"}
    captured = []

    def read_cfg():
        return dict(stored), "alice", "/tmp/config.json"

    def write_cfg(patch):
        captured.append(dict(patch))
        stored.update(patch)
        return dict(stored), "alice", "/tmp/config.json"

    def state():
        return dict(stored, ok=True)

    old = (panel.read_media_tv_config, panel.write_media_tv_config, panel.media_tv_state)
    panel.read_media_tv_config = read_cfg
    panel.write_media_tv_config = write_cfg
    panel.media_tv_state = state
    try:
        h = panel.Handler.__new__(panel.Handler)
        out = []
        h._json = lambda body, code=200: out.append((code, body))
        h._post_mediatv_save(data={"decode_mode": "hw", "quality": "720",
                                   "aspect": "default", "audio_channels": "auto",
                                   "image_mode": "auto", "audio_spdif": "1",
                                   "auto_next": "1", "show_play_info": "0",
                                   "subtitle_language": "zh-CN",
                                   "audio_language": "zh-CN"})
    finally:
        panel.read_media_tv_config, panel.write_media_tv_config, panel.media_tv_state = old
    assert out and out[-1][0] == 200
    patch = captured[-1]
    assert patch["decode_mode"] == "hw" and patch["quality"] == "720"
    assert "server" not in patch and "username" not in patch
    assert "password" not in patch and "token" not in patch
    assert stored["server"].endswith(":5666") and stored["username"] == "alice"
    assert stored["password"] == "pw" and stored["token"] == "tok"
