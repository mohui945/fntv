"""面板页面：JS 里引用的每个 id 都必须在同一份 HTML 里存在。

真机踩过的坑（2.5.9 之前）：模板改版把 <span id="curDe"> 删了，JS 里
`$('curDe').textContent=deTxt` 还留着。于是每一次 /api/status 成功都在
这里抛 TypeError（Cannot set properties of null），被 refresh 末尾的
catch 当成「连不上面板」，页面每 2 秒闪回一次「面板重启中」，面板本身
却是好好的——手机 App 里看着就是一个永远转不回来的面板。
"""
import os
import panel_source
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")


def _src():
    return panel_source.read_all()


def test_every_referenced_id_exists_in_page():
    src = _src()
    ids = set(re.findall(r'id="([A-Za-z0-9_-]+)"', src))
    refs = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", src))
    missing = sorted(refs - ids)
    assert not missing, "页面 JS 引用了不存在的元素 id：%s" % missing


def test_refresh_body_is_guarded():
    src = _src()
    # 一个缺失的元素不能把整页的在线状态一起废掉
    assert "}catch(err){" in src and "页面渲染报错（面板本身是好的）" in src


def test_desktop_control_uses_single_state_toggle_button():
    src = _src()
    assert 'id="btnDesktop"' in src
    assert 'id="btnStart"' not in src
    assert 'id="btnStop"' not in src
    assert "desktopRunning?'关闭桌面':'开启桌面'" in src
    assert "var action=desktopRunning?'stop':'start'" in src
    assert "setDesktopRunning(!!s.desktop_running)" in src
