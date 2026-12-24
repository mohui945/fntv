"""点「开启桌面」必须先补自动登录，否则电视上看到的是登录框。

真机铁证（laomi 2.5.11）：autostart=0 时 apply_autostart(0) 会 strip_autologin，
再点「开启桌面」只 start lightdm，起来的是 lightdm 自己的 greeter（session c466），
屏幕一片登录界面——用户看到的就是「没有画面」。
"""

import pytest
import os
import panel_source
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")


def _src():
    return panel_source.read_all()


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_start_writes_autologin_dropin():
    src = _src()
    start = src.index("def desktop_action(action):")
    end = src.index("    if action == \"stop\":", start)
    seg = src[start:end]
    assert "lightdm_dropin_body(" in seg, "启动前要按配置重写 drop-in（含 autologin）"
    assert "ensure_session_entry(" in seg, "启动前要保证会话入口存在"
    assert seg.index("lightdm_dropin_body(") < seg.index('systemctl("start", "lightdm"'), \
        "必须在 start lightdm 之前补"
