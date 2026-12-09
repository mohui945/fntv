"""相册鉴权签名的回归测试。

样本来自真机抓包（相册页发出的 authx 头），算法若被改动这里会立刻失败。
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "app", "server"))

from album_client import sign_authx, _md5  # noqa: E402


def _sign_with_fixed_nonce(path, params, nonce, ts):
    """用抓包里的 nonce/时间戳复算签名（sign_authx 内部随机，这里手动拼）。"""
    from album_client import API_KEY, SALT, _hash_payload

    src = "&".join("%s=%s" % (k, params[k]) for k in sorted(params))
    payload = _hash_payload(src)
    return _md5("%s_%s_%s_%s_%s_%s" % (SALT, path, nonce, ts, payload, API_KEY))


def test_sign_no_params_matches_capture():
    """GET 无参数：/p/api/v1/file/task/list 的真实签名。"""
    got = _sign_with_fixed_nonce("/p/api/v1/file/task/list", {}, "270191", "1793623198252")
    assert got == "caf5d1a92403e460dfc3ab8646d82e2e"


def test_sign_with_query_matches_capture():
    """GET 带日期参数：/p/api/v1/gallery/getList 的真实签名。"""
    params = {
        "start_time": "2026:10:16 00:00:00",
        "end_time": "2026:10:16 23:59:59",
        "limit": "3",
        "offset": "0",
        "mode": "index",
    }
    got = _sign_with_fixed_nonce("/p/api/v1/gallery/getList", params, "429749", "1793623188928")
    assert got == "c91613da851fc3d1e4e9cf157ca8592e"


def test_authx_header_shape():
    """authx 头必须是 nonce/timestamp/sign 三段 & 连接。"""
    h = sign_authx("/p/api/v1/file/task/list", "GET", {})
    parts = h.split("&")
    assert len(parts) == 3
    assert parts[0].startswith("nonce=")
    assert parts[1].startswith("timestamp=")
    assert parts[2].startswith("sign=")
    nonce = parts[0].split("=", 1)[1]
    assert len(nonce) == 6 and nonce.isdigit()
    assert len(parts[2].split("=", 1)[1]) == 32