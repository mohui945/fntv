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
    # 不放 /tmp：/tmp 谁都能先建同名文件（含 .part），先把指纹写进去就等于
    # 让本地任意用户替我们「首次信任」——TOFU 从此失效。宁可没有位置，
    # 由 verify() 直接拒绝连接（fail-closed），也不退到公共目录。
    candidates = [
        os.path.join(home, ".cache", "fnos-tv-album", _PIN_NAME),
        "/var/lib/fnos-desktop/" + _PIN_NAME,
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


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(pins, path):
    """落盘失败必须抛：写不进去而假装记住了，下次连接就成了「永远首次」。"""
    tmp = path + ".part"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(pins, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        raise ssl.SSLError("TLS 指纹无法保存到 %s（%s）：拒绝在无法固定的连接上继续"
                           % (path, exc))


def insecure():
    return (os.environ.get("FNOS_TLS_INSECURE") or "") == "1"


_INSECURE_WARNED = False


def insecure():
    global _INSECURE_WARNED
    val = (os.environ.get("FNOS_TLS_INSECURE") or "") == "1"
    if val and not _INSECURE_WARNED:
        _INSECURE_WARNED = True
        # 排障开关必须留痕：否则「证书被换了也不报错」这件事永远没人发现。
        print("[tls] !!! FNOS_TLS_INSECURE=1：已跳过证书指纹校验，"
              "仅限排障使用，用完请删除该环境变量", flush=True)
    return val


def make_context():
    """返回不做 CA 校验、由 verify() 负责指纹固定的 TLS 上下文。"""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def verify(host, der_cert, strict=True):
    """核对对端证书指纹：首次记录，之后必须一致。不一致抛 ssl.SSLError。

    审计 FNTV-04（2026-12-10）：以前 `not der_cert` 直接 return —— 拿不到
    对端证书就等于「校验通过」。HTTPS 走的是这条路径，所以按失败处理；
    websocket 那条（取 ssl_object 受实现影响）用 strict=False 只告警。
    """
    if insecure():
        return
    if not der_cert:
        # 2.7.83：strict=False 也拒了。取不到证书时「仅告警继续」等于给中间人
        # 留了一条固定可用的降级路径；websockets 正常都能拿到 ssl_object，
        # 拿不到属于异常环境，应该显式失败而不是静默放行。
        raise ssl.SSLError("拿不到对端证书，拒绝在未校验的连接上继续（%s）"
                           % (host or "?"))
    fingerprint = hashlib.sha256(der_cert).hexdigest()
    key = (host or "").lower()
    with _LOCK:
        path = _pin_path()
        if not path:
            raise ssl.SSLError("没有可写的指纹目录（%s）：无法固定证书，拒绝连接"
                               % (key,))
        pins = _load(path)
        recorded = pins.get(key)
        if not recorded:
            pins[key] = fingerprint
            _save(pins, path)
            return
        if hmac.compare_digest(recorded, fingerprint):
            return
    raise ssl.SSLError(
        "TLS 证书指纹与首次记录不一致（%s）：疑似中间人攻击或证书被更换。"
        "确认无误后可删除 %s 重新信任。" % (key, _pin_path()))


def verify_websocket(ws, host):
    """websockets 连接建立后校验对端证书；取不到证书即失败（不再只告警）。"""
    der = None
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
