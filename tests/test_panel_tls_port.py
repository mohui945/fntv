"""面板端口同时接受 http / https。

真机 2026-12-12：别人首次装完，从飞牛 App 点「飞牛TV桌面」只有一屏
「192.168.1.22 拒绝连接」。服务是好的：同一时刻 curl 18620 回 200，5666/5667
的网关入口也回 200。坏在 scheme —— App 从 https 的主界面点进来会照抄 https，
去连 https://<nas>:18620，而面板只讲明文，TLS 握手被 RST，浏览器就报「拒绝连接」。

这里钉住三条：
1. 只有明文时行为不变（http 照常，https 连不上是预期）；
2. 挂上证书后，同一个端口 http 和 https 都能用；
3. 半截 TLS / 垃圾字节不会把 accept 循环搞挂，后面的明文请求照样能服务。
"""
import importlib.util
import os
import panel_source
import socket
import ssl
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "panel_tls_under_test", os.path.join(SRC, "panel.py"))
PANEL = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PANEL)


class _Handler(PANEL.BaseHTTPRequestHandler):
    def do_GET(self):                    # noqa: N802
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):            # 静音
        pass


def _make_cert(tmpdir):
    crt = os.path.join(tmpdir, "c.crt")
    key = os.path.join(tmpdir, "c.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", key, "-out", crt, "-days", "1",
                    "-subj", "/O=fnOS/CN=fnOS"],
                   check=True, capture_output=True, timeout=60)
    return crt, key


def _tls_ctx(crt, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    return ctx


def _serve(ctx=None):
    srv = PANEL._PanelHTTPServer(("127.0.0.1", 0), _Handler)
    srv.tls_context = ctx
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _is_ok(data):
    """accept 到一个 200（handler 默认讲 HTTP/1.0，别按 1.1 字面比）。"""
    return data.startswith(b"HTTP/1.") and b" 200 " in data[:32]


def _recv_all(sock):
    out = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            return out
        out += chunk


def _http_get(port):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    data = _recv_all(s)
    s.close()
    return data


def _https_get(port):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection(("127.0.0.1", port), timeout=5)
    s = ctx.wrap_socket(raw, server_hostname="fnOS")
    s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    data = _recv_all(s)
    s.close()
    return data


def test_plain_http_still_works_without_tls():
    srv, port = _serve(None)
    try:
        assert _is_ok(_http_get(port))
    finally:
        srv.shutdown()
        srv.server_close()


def test_https_direct_fails_without_tls():
    """没有证书时 https 连不上——这是修复前的真机现象，钉住别退化成"能连但报错"。"""
    srv, port = _serve(None)
    try:
        try:
            _https_get(port)
            raised = False
        except (ssl.SSLError, OSError):
            raised = True
        assert raised
    finally:
        srv.shutdown()
        srv.server_close()


def test_same_port_serves_http_and_https(tmp_path):
    crt, key = _make_cert(str(tmp_path))
    srv, port = _serve(_tls_ctx(crt, key))
    try:
        assert _is_ok(_http_get(port))
        assert _is_ok(_https_get(port))
        # 交替来几轮，确认嗅探没有把连接状态串掉
        for _ in range(3):
            assert _is_ok(_http_get(port))
            assert _is_ok(_https_get(port))
    finally:
        srv.shutdown()
        srv.server_close()


def test_broken_tls_does_not_kill_server(tmp_path):
    """半截握手（客户端发 ClientHello 头就断）不能把服务带崩。"""
    crt, key = _make_cert(str(tmp_path))
    srv, port = _serve(_tls_ctx(crt, key))
    try:
        for _ in range(3):
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            s.sendall(b"\x16\x03\x01\x00\x05")      # 假的 ClientHello，长度对不上
            s.close()
        assert _is_ok(_http_get(port))
    finally:
        srv.shutdown()
        srv.server_close()


def test_accept_queue_is_wider_than_default():
    """Linux 默认 backlog 5，App 一开就十几条请求，太窄会被内核丢成「拒绝连接」。"""
    assert PANEL._PanelHTTPServer.request_queue_size >= 64
