"""面板 CSP 必须允许跨源 iframe：飞牛桌面（5666）嵌面板（18620）是跨源的。

2.7.50 把入口从统一网关（/app/<app> 子路径，同源）改成裸端口，
`frame-ancestors 'self'` 就把整个页面拦掉了，浏览器只报「拒绝了我们的
连接请求」，看起来像端口不通——2.7.52 才查出来。
"""
from __future__ import annotations

import re
from pathlib import Path

PANEL = Path(__file__).resolve().parents[1] / "app" / "server" / "panel.py"


def _csp_value() -> str:
    src = PANEL.read_text(encoding="utf-8")
    # 取 send_header("Content-Security-Policy", "...") 拼接起来的那几行
    m = re.search(r'"Content-Security-Policy",\s*(.*?)\)\s*\n\s*self\.end_headers',
                  src, re.S)
    assert m, "panel.py 里找不到 Content-Security-Policy 响应头"
    return " ".join(re.findall(r'"([^"]*)"', m.group(1)))


def test_frame_ancestors_allows_cross_origin():
    csp = _csp_value()
    fa = csp.split("base-uri")[0]
    assert "frame-ancestors" in fa
    # 裸端口部署下，父页面与面板端口不同，必须放行 http/https 源
    assert "http:" in fa, f"frame-ancestors 没有放行 http 源：{fa}"
    assert "https:" in fa, f"frame-ancestors 没有放行 https 源：{fa}"
    # 不能只剩 'self'
    assert fa.strip() != "frame-ancestors 'self'", "frame-ancestors 仍只限同源"


def test_other_hardening_kept():
    csp = _csp_value()
    assert "base-uri 'none'" in csp
    assert "object-src 'none'" in csp
    assert "form-action 'self'" in csp
