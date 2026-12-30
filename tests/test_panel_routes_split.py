# coding: utf-8
"""panel_routes 按业务域拆分后的结构约束。

Handler 只保留鉴权/解析/CSRF 与路由分发；具体处理函数按域放在
panel_routes_{system,media,ai,tv}.py 的 mixin 里。路由表必须与契约 API
表一致，任何登记过的 /api 路由都不能在分发时漏掉。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

import panel  # noqa: E402
from fntv_contracts import api as contracts_api  # noqa: E402


def test_every_mapped_route_is_registered_and_has_handler():
    handler = panel.Handler
    mapped = set(handler.GET_ROUTES) | set(handler.POST_RAW_ROUTES) | set(handler.POST_ROUTES)
    registered = {p for _m, p, _c in contracts_api.ROUTES}
    missing = mapped - registered
    assert not missing, "路由表含未登记接口：%r" % sorted(missing)
    # 权限表按 (方法, 路径) 匹配，只登记 GET 不够：2.7.83 漏登记 POST /api/install、
    # 2.7.128 漏登记 POST /api/hw-drivers 都是按钮直接吃 404「接口不存在」。
    for method, routes in (("GET", handler.GET_ROUTES),
                           ("POST", dict(list(handler.POST_RAW_ROUTES.items())
                                         + list(handler.POST_ROUTES.items())))):
        for path in routes:
            assert contracts_api.route_class(method, path) is not None, (
                "%s %s 未在权限表登记" % (method, path))
    for path, name in handler.GET_ROUTES.items():
        assert callable(getattr(handler, name, None)), (path, name)
    for path, name in list(handler.POST_RAW_ROUTES.items()) + list(handler.POST_ROUTES.items()):
        assert callable(getattr(handler, name, None)), (path, name)


def test_every_registered_api_route_is_dispatched():
    h = panel.Handler
    mapped_get = set(h.GET_ROUTES)
    mapped_post = set(h.POST_RAW_ROUTES) | set(h.POST_ROUTES)
    for method, path, cls in contracts_api.ROUTES:
        if not path.startswith("/api/"):
            continue
        # 登录/改密/退出属于 Handler 鉴权与账号域，单独实现
        if path in ("/login", "/api/panel/change-password", "/api/logout"):
            continue
        if method == "GET":
            assert path in mapped_get, "GET %s 未进分发路由表" % path
        elif method == "POST":
            assert path in mapped_post, "POST %s 未进分发路由表" % path


def test_raw_body_routes_stay_before_json_body_parse():
    import inspect
    src = inspect.getsource(panel.Handler.do_POST)
    assert src.index("POST_RAW_ROUTES") < src.index("data = self._body()")


def test_hw_driver_post_route_is_registered():
    """2.7.128：驱动卡「检测并安装 / 回滚」POST 必须过权限表，不再 404。"""
    assert contracts_api.route_class("POST", "/api/hw-drivers") == "session"
    assert contracts_api.route_class("GET", "/api/hw-drivers") == "session"
