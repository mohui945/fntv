"""飞牛 fnOS 服务端登录（纯 Python，不依赖浏览器）。

逆向结论（来自前端 bundle + 真机验证）：

1. WebSocket 登录通道：wss://<nas>/websocket?type=main
2. 先发 util.crypto.getRSAPub（明文），响应里同时给 RSA 公钥和 si（会话 id）。
3. 登录请求要**加密**成信封：
     {reqid, req:"encrypted", iv: b64(16B), rsa: b64(RSA(key)), aes: b64(AES-256-CBC(json))}
   - key 是 32 个随机字母数字组成的字符串（直接当字节当 AES 密钥）
   - rsa 用 **PKCS#1 v1.5** 填充（前端走 JSEncrypt，不是 WebCrypto 的 OAEP）
   - aes 用 AES-256-CBC + PKCS7，IV 就是信封里的 iv
4. 明文负载：{reqid, req:"user.login", si, user, password}
5. 成功响应：{result:"succ", uid, admin, token, secret, backId, machineId}
6. **token 就是 ost cookie 的值**（实测带 ost=<token> 调 /v/api/v1/user/info
   已经通过鉴权，只差 authx 签名）。

有了 ost 就能直接调相册/影视接口，也可以用 CDP 写进 Chromium，让三个应用
打开即已登录——完全不需要登录页。
"""

import asyncio
import base64
import json
import os
import random
import ssl
import string

try:
    import tls_pin
except ImportError:  # 部署缺文件时退回旧行为
    tls_pin = None

KEYCHARS = string.digits + string.ascii_lowercase + string.ascii_uppercase


def _b64(data):
    return base64.b64encode(data).decode()


async def _ws_login(host, port, user, password, timeout=10.0):
    import websockets
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    url = "wss://%s:%s/websocket?type=main" % (host, port)
    # 自签证书：不做 CA 校验，改用 tls_pin 的 TOFU 指纹固定（见 tls_pin.py）。
    # 审计 FNTV-04（2026-12-10）：tls_pin 缺失时**不许**退化成 CERT_NONE ——
    # 那等于把 NAS 明文口令（sha256 后仍是等价凭据）送给同网段任何中间人。
    # 部署缺文件就该明确报错，而不是静默降级。
    if tls_pin is None:
        raise RuntimeError("tls_pin 模块缺失：拒绝在无指纹固定下登录 NAS"
                           "（重新安装本应用即可恢复）")
    ctx = tls_pin.make_context()

    async with websockets.connect(url, ssl=ctx, max_size=16 * 1024 * 1024,
                                  open_timeout=timeout) as ws:
        if tls_pin is not None:
            tls_pin.verify_websocket(ws, host)

        async def recv(t=timeout):
            raw = await asyncio.wait_for(ws.recv(), timeout=t)
            return json.loads(raw)

        await ws.send(json.dumps({"reqid": "1", "req": "util.crypto.getRSAPub"}))
        first = await recv()
        pub_pem = first.get("pub") or ""
        si = first.get("si") or ""
        if not pub_pem:
            raise RuntimeError("getRSAPub 失败：%r" % (first,))

        key = "".join(random.choice(KEYCHARS) for _ in range(32))
        iv = os.urandom(16)
        pub = serialization.load_pem_public_key(pub_pem.encode())
        rsa = _b64(pub.encrypt(key.encode(), padding.PKCS1v15()))

        payload = {"reqid": "2", "req": "user.login", "si": si,
                   "user": user, "password": password}
        data = json.dumps(payload, separators=(",", ":")).encode()
        pad = 16 - len(data) % 16
        data += bytes([pad]) * pad
        enc = Cipher(algorithms.AES(key.encode()), modes.CBC(iv)).encryptor()
        aes = _b64(enc.update(data) + enc.finalize())

        await ws.send(json.dumps({"reqid": "2", "req": "encrypted",
                                  "iv": _b64(iv), "rsa": rsa, "aes": aes}))
        return await recv()


def login(nas_url, user, password, timeout=10.0):
    """登录并返回 'ost=<token>' 形式的 Cookie 头；失败返回空串。"""
    from urllib.parse import urlparse

    if not user or not password:
        return ""
    parsed = urlparse(nas_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        return ""
    try:
        resp = asyncio.run(_ws_login(host, port, user, password, timeout=timeout))
    except Exception:
        return ""
    if (resp or {}).get("result") != "succ":
        return ""
    token = resp.get("token") or ""
    if not token:
        return ""
    return "ost=%s" % token

# ---------------------------------------------------------------- 应用级 token
#
# 影视（trimemedia）和音乐各自还有一层自己的 token，跟 NAS 的 ost 不是一回事：
#
#   影视：POST /v/api/v2/user/loginByPassword
#         {"username": u, "password": sha256(pwd), "app_name": "trimemedia-web"}
#         → {"data": {"token": "..."}}   → cookie  Trim-MC-token
#
#   音乐：POST /music/api/v1/user/password-login
#         {"username": u, "password": sha256(pwd), "deviceId": "<uuid>"}
#         → {"data": {"userToken": "..."}} → cookie  music-token
#
# 两个都是纯 HTTP，实测 0.2 秒内完成，不需要浏览器。


def _sha256_hex(text):
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _post_json(url, payload, timeout=10.0):
    import urllib.request

    # 审计 FNTV-04：tls_pin 缺失时不再静默退化成 CERT_NONE。宁可这次登录
    # 失败（调用方把异常吞掉返回空 token，界面提示重新登录），也不把口令
    # 送给一个没有固定指纹的连接。
    if tls_pin is None:
        raise RuntimeError("tls_pin 模块缺失：拒绝在无指纹固定下请求 NAS 接口")
    opener = tls_pin.pinned_opener()
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def media_token(nas_url, user, password):
    """影视的 Trim-MC-token；失败返回空串。"""
    if not user or not password:
        return ""
    try:
        data = _post_json(nas_url.rstrip("/") + "/v/api/v2/user/loginByPassword",
                          {"username": user, "password": _sha256_hex(password),
                           "app_name": "trimemedia-web"})
    except Exception:
        return ""
    return ((data or {}).get("data") or {}).get("token") or ""


def music_token(nas_url, user, password, device_id=""):
    """音乐的 music-token；失败返回空串。"""
    if not user or not password:
        return ""
    import uuid
    if not device_id:
        device_id = str(uuid.uuid4()).replace("-", "")
    try:
        data = _post_json(nas_url.rstrip("/") + "/music/api/v1/user/password-login",
                          {"username": user, "password": _sha256_hex(password),
                           "deviceId": device_id})
    except Exception:
        return ""
    return ((data or {}).get("data") or {}).get("userToken") or ""


def app_cookies(nas_url, user, password):
    """返回影视/音乐需要的 cookie 字典（值为空的不返回）。"""
    out = {}
    mt = media_token(nas_url, user, password)
    if mt:
        out["Trim-MC-token"] = mt
    mu = music_token(nas_url, user, password)
    if mu:
        out["music-token"] = mu
    return out
