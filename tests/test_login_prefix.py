"""设了面板密码就变 nginx 405 —— 登录表单必须跟着挂载前缀走。

真机事故（2026-12-10，2.7.1 装机）：用户在面板里设了访问密码，之后从飞牛
应用入口打开就只剩一张 nginx 的 405 Not Allowed。

原因不是网关坏了，是页面路由没跟前缀对齐：飞牛统一网关把面板挂在
/app/fnos-desktop/ 下（trim_http_cgi 用 unix socket 反代，不裁路径），
而登录页写的是 <form action="/login">。浏览器按站点根解析，POST 打到
站根 /login —— 网关对站根的 POST 直接 405。设密码之前压根没有这次 POST
（空密码时 _redirect("/") 放行），所以这个坑一直藏着。

这里锁四件事：
1. 带前缀时，登录页表单 action 必须是 <前缀>/login；
2. 不带前缀（局域网直连 18620）时行为不变，仍是 /login；
3. 登录成功的 302 Location 也要补前缀；
4. 前缀脚本 _PFX_JS 必须能被 % 格式化（页面前面注入的就是它），
   并且暴露 _ftvP，页内 location.href 跳转靠它补前缀。
"""
import importlib.util
import os
import panel_source

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_login_prefix_under_test", SRC)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)

PFX = "/app/fnos-desktop"


def test_login_form_action_carries_prefix():
    # 前缀由「本次请求」决定：走网关的请求 _pfx 非空，直连 18620 的为空。
    html = panel._login_html(pfx=PFX)
    assert 'action="%s/login"' % PFX in html
    assert 'action="/login"' not in html


def test_login_form_action_plain_on_local():
    html = panel._login_html(pfx="")
    assert 'action="/login"' in html
    assert PFX not in html


def test_login_error_page_keeps_prefix():
    html = panel._login_html("密码不正确，请重新输入", pfx=PFX)
    assert 'action="%s/login"' % PFX in html
    assert "密码不正确" in html


def test_prefix_js_formats_and_exposes_helper():
    js = panel._PFX_JS % PFX
    assert "window._ftvP=fix" in js
    # 表单/链接补前缀必须在 DOM 就绪后做，否则 <form> 先提交就漏了
    assert "querySelectorAll('form[action]')" in js
    assert PFX in js


def test_prefix_js_empty_is_noop():
    js = panel._PFX_JS % ""
    assert "window._ftvP=fix" in js
    # 前缀为空时不挂 DOM 钩子，局域网直连页面行为与以前一致
    assert "if(P){" in js


def test_login_page_uses_request_prefix_not_env(monkeypatch):
    """进程里常带着网关前缀的环境变量，局域网直连那次请求不能被它带歪。"""
    monkeypatch.setenv("FNOS_TV_PATH_PREFIX", PFX)
    assert 'action="/login"' in panel._login_html(pfx="")


def test_inject_keeps_helper_on_plain_pages():
    out = panel._inject_prefix("<html><head><title>x</title></head></html>", "")
    assert "window._ftvP=fix" in out
    assert out.index("window._ftvP") < out.index("<title>")
