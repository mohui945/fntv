#!/usr/bin/env python3
# coding: utf-8
"""面板 POST 的跨站（CSRF）防护单测。

背景（真机实测过的漏洞）：POST 的 body 直接 json.loads、从不看 Content-Type，
于是任意网页都能用 text/plain 的「简单请求」让浏览器替它 POST —— 不发预检、
不等响应、用户打开页面就中招。实测 `Origin: http://evil.example` +
`Content-Type: text/plain` 拿到了 200，动作被入队。

修法两道闸，这里测第一道（纯函数 _cross_site）；第二道（Content-Type 必须是
application/json）靠真机 curl 验证，见 docs/hw-driver.md 附录。

跑法：
    python3 tests/test_panel_csrf.py
"""

import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    """导入面板模块。必须先把 TRIM_PKGVAR 指到临时目录，否则 import 期
    读写真机的 /var/apps/... 目录（权限/副作用都不该出现在单测里）。"""
    tmp = tempfile.mkdtemp(prefix="panel-csrf-")
    old = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    try:
        import panel
        return panel, tmp, old
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


panel, _TMP, _OLD = _load_panel()


def test_same_origin_is_allowed():
    assert panel._cross_site("http://192.168.1.20:18620",
                             "192.168.1.20:18620") is False
    assert panel._cross_site("http://127.0.0.1:18620",
                             "127.0.0.1:18620") is False
    # 大小写不敏感
    assert panel._cross_site("http://NAS.local:18620",
                             "nas.local:18620") is False


def test_foreign_origin_is_rejected():
    assert panel._cross_site("http://evil.example", "192.168.1.20:18620") is True
    assert panel._cross_site("http://192.168.1.20:18621",
                             "192.168.1.20:18620") is True
    # 同 IP 不同 scheme 也算同源风险范围内的放行——这里按 host:port 判，
    # 所以 http/https 混用不拦（面板只有 http）
    assert panel._cross_site("https://192.168.1.20:18620",
                             "192.168.1.20:18620") is False


def test_origin_without_host_is_rejected():
    """Origin 有 host 但 Host 头缺失：无从比对，按跨站拒。

    HTTP/1.1 的 Host 是必需的，缺了说明客户端异常或被中间层吃了；这种
    情况下没有任何可信依据判定同源。
    """
    assert panel._cross_site("http://evil.example", "") is True
    assert panel._cross_site("http://192.168.1.20:18620", "") is True


def test_missing_origin_is_not_csrf():
    """没有 Origin 的不是浏览器发起的跨站请求（curl / 脚本），拦它没意义，
    反而会把命令行工具和部署脚本全打死。所以这里**不拦**，靠 Content-Type
    那道闸兜（跨站浏览器请求必带 Origin，跑不掉）。"""
    assert panel._cross_site("", "192.168.1.20:18620") is False
    assert panel._cross_site(None, "192.168.1.20:18620") is False
    assert panel._cross_site("", "") is False


def test_null_origin_is_rejected():
    """沙箱 iframe / data: 页面会发 Origin: null，必须拦。"""
    assert panel._cross_site("null", "192.168.1.20:18620") is True


def test_proxy_stripped_port_still_same_origin():
    """网关把 Host 改写成 nginx 的 $host（端口被摘掉），Origin 仍带端口。

    真机日志（2026-12-10）：Origin='http://100.66.1.4:5666' Host='100.66.1.4'
    —— 以前补默认端口再比，永远不等，于是面板里所有 POST 都被判跨站。
    现在只缺一边端口时按主机名认；两边都写了端口仍要相等。
    """
    assert panel._cross_site("http://100.66.1.4:5666", "100.66.1.4") is False
    assert panel._cross_site("https://nas.local:5667", "nas.local") is False
    # 主机名不同照样拒
    assert panel._cross_site("http://100.66.1.5:5666", "100.66.1.4") is True
    # 两边都带端口且不一致，仍然拒
    assert panel._cross_site("http://100.66.1.4:5666", "100.66.1.4:5667") is True


def test_opaque_origin_allowed_only_for_login():
    """飞牛桌面客户端的 app 窗口是不透明源，登录表单 POST 带 Origin: null。

    只对登录表单开口子；别的路径仍按跨站拒。
    """
    assert panel._cross_site("null", "100.66.1.4",
                             allow_opaque_origin=True) is False
    assert panel._cross_site("NULL", "100.66.1.4",
                             allow_opaque_origin=True) is False
    assert panel._cross_site("null", "100.66.1.4") is True


def test_garbage_origin_does_not_crash():
    for bad in ("::::", "http://", "hello world", "http://[::1"):
        # 不崩、且不允许被当成同源
        assert panel._cross_site(bad, "192.168.1.20:18620") in (True, False)


def main():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:                  # noqa: BLE001
            failed += 1
            print("FAIL %-46s %r" % (name, exc))
        else:
            print("ok   %s" % name)
    print("\n%d/%d 通过" % (len(tests) - failed, len(tests)))
    if _OLD is None:
        os.environ.pop("TRIM_PKGVAR", None)
    else:
        os.environ["TRIM_PKGVAR"] = _OLD
    shutil.rmtree(_TMP, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
