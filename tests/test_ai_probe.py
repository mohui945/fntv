"""AI 助手「测试连接 / 获取模型」的地址拼接与返回解析。

真机痛点：模型名要手打，填错一个字符只得到 HTTP 404，看不出是地址错还是
模型名错。现在走 GET /v1/models，让用户从列表里挑。
"""
import importlib.util
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE = os.path.join(ROOT, "app", "server", "ai_bridge.py")


def _bridge():
    spec = importlib.util.spec_from_file_location("ai_bridge_t", BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_models_endpoint_join():
    b = _bridge()
    assert b._models_endpoint("https://x.test/v1") == "https://x.test/v1/models"
    assert b._models_endpoint("https://x.test/v1/") == "https://x.test/v1/models"
    assert b._models_endpoint("https://x.test") == "https://x.test/v1/models"
    assert (b._models_endpoint("https://x.test/v1/chat/completions")
            == "https://x.test/v1/models")


def _serve(body, code=200):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):                          # noqa: N802
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.server.path_seen = self.path

        def log_message(self, *a):                 # noqa: D401
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_probe_ok_and_sorted():
    b = _bridge()
    srv = _serve({"data": [{"id": "zz-model"}, {"id": "aa-model"}]})
    try:
        port = srv.server_address[1]
        ok, models, err, ms = b.probe("http://127.0.0.1:%d/v1" % port, "k")
        assert ok and models == ["aa-model", "zz-model"] and not err
        assert srv.path_seen == "/v1/models"
    finally:
        srv.shutdown()


def test_probe_401_is_readable():
    b = _bridge()
    srv = _serve({"error": "bad key"}, code=401)
    try:
        port = srv.server_address[1]
        ok, models, err, ms = b.probe("http://127.0.0.1:%d/v1" % port, "k")
        assert not ok and models == [] and "密钥被拒绝" in err
    finally:
        srv.shutdown()


def test_probe_second_call_uses_cache(tmp_path):
    """第二次「获取模型」不该再走 900KB 的网络请求。"""
    b = _bridge()
    b.set_conf_dir(str(tmp_path))
    srv = _serve({"data": [{"id": "m-one"}]})
    port = srv.server_address[1]
    base = "http://127.0.0.1:%d/v1" % port
    ok, models, err, ms = b.probe(base, "k")
    assert ok and models == ["m-one"]
    srv.shutdown()
    ok2, models2, err2, _ = b.probe(base, "k", use_cache=True)
    assert ok2 and models2 == ["m-one"] and not err2
