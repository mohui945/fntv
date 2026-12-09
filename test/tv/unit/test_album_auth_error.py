"""相册客户端把上游 401 映射成 AlbumAuthError 的回归测试。

真机教训：上游会话过期时 urllib 直接抛 HTTPError，服务端把它当内部错误返回 500，
相册页就显示「服务未就绪」而不是弹登录面板。这里锁住 401 -> AlbumAuthError 的映射。
"""

import os
import sys
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "app", "server"))

import pytest  # noqa: E402

from album_client import AlbumAuthError, AlbumClient  # noqa: E402


class _FakeOpener:
    def __init__(self, code):
        self.code = code

    def open(self, req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, self.code, "err", {}, None)


def _client_with_status(code):
    c = AlbumClient()
    c.opener = _FakeOpener(code)
    return c


def test_request_401_raises_auth_error():
    c = _client_with_status(401)
    with pytest.raises(AlbumAuthError):
        c.request("/p/api/v1/gallery/getList", params={"limit": 1})


def test_request_403_raises_auth_error():
    c = _client_with_status(403)
    with pytest.raises(AlbumAuthError):
        c.request("/p/api/v1/gallery/getList", params={"limit": 1})


def test_request_500_is_not_auth_error():
    c = _client_with_status(500)
    with pytest.raises(urllib.error.HTTPError):
        c.request("/p/api/v1/gallery/getList", params={"limit": 1})


def test_stream_401_raises_auth_error():
    c = _client_with_status(401)
    with pytest.raises(AlbumAuthError):
        c.stream("/p/api/v1/stream/p/t/3/s/abc")