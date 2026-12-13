"""架构第 6 项回归：安全判定必须 fail-closed，不允许「出错就当通过」。

覆盖三处曾经 fail-open 的点：
  * 面板响应头 frame-ancestors 曾经是 http: https:（任何站点都能嵌）
  * tls_pin 取不到证书只告警、指纹目录退到 /tmp、写盘失败静默
  * 接口没登记时落到 if/elif 链里「碰运气」
"""
import importlib.util
import json
import os
import re
import ssl
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SERVER)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


panel = _load("panel_failclosed", os.path.join(SERVER, "panel.py"))
tls_pin = _load("tls_pin_failclosed", os.path.join(SERVER, "tls_pin.py"))
contracts_api = _load(
    "fntv_contracts_api_fc",
    os.path.join(ROOT, "app", "lib", "fntv_contracts", "api.py"))


# --------------------------------------------------------- frame-ancestors

def test_frame_ancestors_is_host_scoped_not_wildcard(monkeypatch):
    monkeypatch.delenv("FNTV_FRAME_ANCESTORS", raising=False)
    val = panel._frame_ancestors("192.168.5.17:18620")
    # 「http: https:」这种源列表等于全开，必须消失
    assert " http: " not in " %s " % val
    assert " https: " not in " %s " % val
    assert val.split()[0] == "'self'"
    assert "http://192.168.5.17:5666" in val
    # 别的机器/别的源不在白名单
    assert "192.168.5.18" not in val


def test_frame_ancestors_extra_must_be_explicit(monkeypatch):
    monkeypatch.setenv("FNTV_FRAME_ANCESTORS", "https://tv.example.com")
    val = panel._frame_ancestors("nas.lan:18620")
    assert "https://tv.example.com" in val


def test_panel_send_uses_helper():
    src = open(os.path.join(SERVER, "panel.py"), encoding="utf-8").read()
    assert "frame-ancestors http: https:" not in src
    assert "_frame_ancestors(self.headers.get(\"Host\")" in src


# ---------------------------------------------------------------- tls_pin

def test_pin_path_never_falls_back_to_tmp(tmp_path, monkeypatch):
    monkeypatch.delenv("FNOS_TLS_PIN_FILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / ".cache").mkdir(parents=True, exist_ok=True)
    path = tls_pin._pin_path()
    # 只禁止「候选目录就是 /tmp 本身」这条历史回退；测试目录本身在 /tmp 下无妨
    assert "/tmp/fnos-tv-" not in path
    # 家目录不可写时只能退到 /var/lib/fnos-desktop；两个都不行就返回空，
    # 由 verify 拒绝连接（绝不退到世界可写的 /tmp）
    monkeypatch.setenv("HOME", "/proc/self")   # 不可写
    fallback = tls_pin._pin_path()
    assert fallback in ("", "/var/lib/fnos-desktop/tls_pins.json"), fallback


def test_verify_refuses_without_certificate(monkeypatch):
    monkeypatch.delenv("FNOS_TLS_INSECURE", raising=False)
    with pytest.raises(ssl.SSLError):
        tls_pin.verify("nas", None)
    # 曾经的兼容分支（strict=False 仅告警）也必须拒
    with pytest.raises(ssl.SSLError):
        tls_pin.verify("nas", b"", strict=False)


def test_verify_refuses_when_pin_cannot_be_saved(tmp_path, monkeypatch):
    """指纹写不进去时必须拒绝：否则每次连接都是「首次」，固定形同虚设。"""
    monkeypatch.delenv("FNOS_TLS_INSECURE", raising=False)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")     # 父路径是普通文件 → ENOTDIR
    monkeypatch.setenv("FNOS_TLS_PIN_FILE", str(blocker / "pins.json"))
    with pytest.raises(ssl.SSLError):
        tls_pin.verify("nas", b"der-bytes")


def test_verify_tofu_records_then_checks(tmp_path, monkeypatch):
    monkeypatch.delenv("FNOS_TLS_INSECURE", raising=False)
    pin = tmp_path / "pins.json"
    monkeypatch.setenv("FNOS_TLS_PIN_FILE", str(pin))
    tls_pin.verify("nas:5667", b"a" * 16)
    tls_pin.verify("nas:5667", b"a" * 16)
    assert json.load(open(pin, encoding="utf-8"))
    with pytest.raises(ssl.SSLError):
        tls_pin.verify("nas:5667", b"b" * 16)


def test_websocket_without_ssl_object_is_rejected():
    ws = types.SimpleNamespace(transport=None)
    with pytest.raises(ssl.SSLError):
        tls_pin.verify_websocket(ws, "nas")


# -------------------------------------------------------------- 路由权限表

def test_unregistered_api_path_is_404():
    class Fake:
        command = "POST"
        headers = {}
        client_address = ("127.0.0.1", 1)

        def _json(self, obj, code=200):
            self.sent = (code, obj)

    h = Fake()
    assert panel.Handler._route_gate(h, "POST", "/api/definitely-not-a-route") is False
    assert h.sent[0] == 404
    # 已登记的接口交给后面的既有判定，不在这里拦
    assert panel.Handler._route_gate(h, "GET", "/api/status") is True
    # 静态资源不进表
    assert panel.Handler._route_gate(h, "GET", "/static/app.js") is True


def test_every_api_path_in_panel_is_registered():
    """面板里出现的每个 /api/... 字面量都必须在契约表里，且有公开或受保护类别。"""
    src = open(os.path.join(SERVER, "panel.py"), encoding="utf-8").read()
    paths = set(re.findall(r'"/api/[A-Za-z0-9_\-/]+"', src))
    paths = {p.strip('"') for p in paths}
    known = {r[1] for r in contracts_api.ROUTES} if isinstance(
        contracts_api.ROUTES, (list, tuple)) else set(contracts_api.ROUTES)
    # 只拿 /api/ 开头的条目做比对：表里的 "/"（站点首页）一旦参与前缀匹配，
    # 任何 "/api/..." 都会被判成「已覆盖」，这条校验就永远通过（2.7.89 复核）。
    api_known = {k for k in known if k.startswith("/api/")}
    # 源码里的说明性字面量，不是真实路由
    explained = {"/api/x"}
    missing = []
    for p in sorted(paths):
        if p in api_known or p in explained:
            continue
        # 模板拼接出来的前缀（"/api/ai/" 这类）按「已知路由以它开头」认
        if p.endswith("/") and any(k.startswith(p) for k in api_known):
            continue
        # 带占位/动态段的路径只校验前缀
        if "<" in p or "%s" in p:
            continue
        missing.append(p)
    assert not missing, "未登记进权限表的接口：%s" % missing
    # 安装入口必须在表里：2.7.83 漏登它，首装「开始安装」直接 404。
    assert contracts_api.route_class("POST", "/api/install") == "session"
