# -*- coding: utf-8 -*-
"""光鸭云盘（8767）登录页的「自动点一下」（1.9.65）。

用户报的现象：管理面板里明明存了账号密码，打开光鸭云盘还是「不能启动」。
拆成三件事，这里钉住第三件（前两件是反代 socket 路径、面板回填）：

  1. 反代连不上 app.sock → 页面一片空白（见 guangya_proxy.resolve_socket_path）
  2. 面板不回填账号 → 用户看不出存没存（见 panel.py loadConf/applyNasState）
  3. **登录页没有二维码**：光鸭的二维码必须有人点「获取登录二维码」才生成，
     而电视上光标是隐藏的、遥控器没有指针 —— 只能启动器替用户点。

第 3 件事做过头会变成「每打开一次就重新生成二维码、页面反复刷新」，
所以判据和冷却都必须钉住。
"""
import re

import pytest


@pytest.fixture(scope="module")
def L(tvmod):
    return tvmod


def test_only_guangya_url_triggers(L):
    """只认 8767。相册 8766、影视 /v/ 都不该被注入。"""
    assert L.is_guangya_url("http://127.0.0.1:8767/app/guangyapan-tv/") is True
    assert L.is_guangya_url("http://127.0.0.1:8766/") is False
    assert L.is_guangya_url("https://nas.local/v/") is False
    assert L.is_guangya_url("") is False
    assert L.is_guangya_url(None) is False


def test_autologin_js_targets_login_api(L):
    js = L.GUANGYA_AUTOLOGIN_JS
    assert "/api/login/status" in js, "必须先问状态，不能盲点"
    assert "/api/login" in js, "没有二维码时才触发开始登录"
    assert "POST" in js


def test_autologin_js_skips_when_logged_in_or_pending(L):
    """已登录 / 已有二维码时什么都不做 —— 否则每次进应用都换一张二维码。"""
    js = L.GUANGYA_AUTOLOGIN_JS
    assert "logged_in" in js
    assert "pending" in js
    # 两个条件必须是「任一成立就 return」的短路写法
    assert re.search(r"logged_in\s*\|\|\s*l\.pending\s*\)\s*\{\s*return", js), js


def test_autologin_js_has_cooldown_and_guard(L):
    """必须有冷却 + 防重入，否则刷新后还是没二维码就会死循环。"""
    js = L.GUANGYA_AUTOLOGIN_JS
    assert "__fnosGuangyaAutoLogin" in js, "缺防重入守卫"
    assert "sessionStorage" in js, "缺每次会话内的冷却时间戳"
    assert re.search(r"<\s*20000", js), "冷却窗口应为 20 秒"
    assert "location.reload" in js, "触发后要刷新一次，页面才会渲染二维码"


def test_autologin_js_is_valid_iife(L):
    """结构自检：IIFE 包裹 + 全程 try/catch（注入脚本抛错会污染页面）。"""
    js = L.GUANGYA_AUTOLOGIN_JS.strip()
    assert js.startswith("(function(){")
    assert js.endswith("})();")
    assert js.count("catch") >= 3, "fetch/JSON/存储 三处都要兜住"


# ------------------------------------------------- 已登录却停在二维码界面（1.9.66）
# 用户报：「我已经扫码了。但他一直在二维码这个界面，没有转跳。」
# 根因是应用自己的 busy 竞态（applyLogin 在 state.busy=true 里调 loadCloud，
# 后者 `if (state.busy) return` 直接早退），改不了第三方包，只能在注入层兜底。

def test_unstick_polls_server_login_state(L):
    js = L.GUANGYA_UNSTICK_JS
    assert "/api/login/status?fresh=1" in js, "必须问服务端真实状态，不能只看 DOM"
    assert "logged_in" in js


def test_unstick_only_reloads_when_still_on_login_view(L):
    """服务端已登录 + 界面仍是登录页 才重载；两个条件缺一不可。"""
    js = L.GUANGYA_UNSTICK_JS
    assert "stillLoginView" in js
    assert "section.login-view" in js, "光鸭登录视图的根节点"
    assert re.search(r"l\.logged_in\s*&&\s*stillLoginView\(\)", js), js
    assert "location.reload" in js


def test_unstick_has_cooldown_and_guard(L):
    """必须有防重入 + 15 秒冷却，否则会变成刷新死循环。"""
    js = L.GUANGYA_UNSTICK_JS
    assert "__fnosGuangyaUnstick" in js
    assert "sessionStorage" in js
    assert re.search(r"<\s*15000", js), "冷却窗口应为 15 秒"


def test_unstick_is_periodic_not_one_shot(L):
    """扫码成功可能发生在页面打开很久之后，必须持续盯，不能只查一次。"""
    js = L.GUANGYA_UNSTICK_JS
    assert "setInterval(check" in js
    assert re.search(r"setInterval\(check,\s*3000\)", js)


def test_unstick_is_valid_iife(L):
    js = L.GUANGYA_UNSTICK_JS.strip()
    assert js.startswith("(function(){")
    assert js.endswith("})();")
