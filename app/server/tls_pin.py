"""自签证书下的 TLS 指纹固定（TOFU: trust on first use）。

飞牛 NAS 的 5667 用自签证书，CA 校验必然失败；早期实现直接把
verify_mode 设为 CERT_NONE，等于对同网段中间人完全敞开——登录走 wss，
信封内是明文账号口令，被截获即可解密。

折中方案：
  - 首次连接：接受证书，并把 SHA-256 指纹记到本地（0600）。
  - 之后连接：只接受同一指纹；证书被替换（含 MITM）直接报错。
  - 应急：FNOS_TLS_INSECURE=1 完全跳过（仅排障用）。

不做完整 CA/hostname 校验的原因：官方自签证书没有可分发 CA，且机器上
常用裸 IP 访问，hostname 校验也无法通过。
"""

import hashlib
import hmac
import http.client
import json
import os
import ssl
import threading
import urllib.request

_LOCK = threading.Lock()
_PIN_NAME = "tls_pins.json"


def _pin_path():
    override = (os.environ.get("FNOS_TLS_PIN_FILE") or "").strip()
    if override:
        return override
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".cache", "fnos-tv-album", _PIN_NAME),
        "/var/lib/fnos-desktop/" + _PIN_NAME,
        "/tmp/fnos-tv-" + _PIN_NAME,
    ]
    for path in candidates:
        directory = os.path.dirname(path)
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError:
            continue
        if os.access(directory, os.W_OK):
            return path
    return ""


def _load():
    path = _pin_path()
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(pins):
    path = _pin_path()
    if not path:
        return
    try:
        tmp = path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(pins, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


def insecure():
    return (os.environ.get("FNOS_TLS_INSECURE") or "") == "1"


def make_context():
    """返回不做 CA 校验、由 verify() 负责指纹固定的 TLS 上下文。"""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def verify(host, der_cert):
    """核对对端证书指纹：首次记录，之后必须一致。不一致抛 ssl.SSLError。"""
    if insecure() or not der_cert:
        return
    fingerprint = hashlib.sha256(der_cert).hexdigest()
    key = (host or "").lower()
    with _LOCK:
        pins = _load()
        recorded = pins.get(key)
        if not recorded:
            pins[key] = fingerprint
            _save(pins)
            return
        if hmac.compare_digest(recorded, fingerprint):
            return
    raise ssl.SSLError(
        "TLS 证书指纹与首次记录不一致（%s）：疑似中间人攻击或证书被更换。"
        "确认无误后可删除 %s 重新信任。" % (key, _pin_path()))


def verify_websocket(ws, host):
    """websockets 连接建立后校验对端证书；取不到证书时放行（保持兼容）。"""
    try:
        transport = getattr(ws, "transport", None)
        sslobj = transport.get_extra_info("ssl_object") if transport else None
        der = sslobj.getpeercert(binary_form=True) if sslobj else None
    except Exception:
        der = None
    verify(host, der)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, **kwargs):
        kwargs.setdefault("context", make_context())
        super().__init__(host, **kwargs)

    def connect(self):
        super().connect()
        try:
            der = self.sock.getpeercert(binary_form=True)
        except Exception:
            der = None
        verify(self.host, der)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PinnedHTTPSConnection, req, context=make_context())


def pinned_opener():
    return urllib.request.build_opener(_PinnedHTTPSHandler)
