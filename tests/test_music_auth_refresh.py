"""音乐TV 会话失效后的自动重登与 mpv 鉴权头热更新回归。

真机 laomi 2026-12-18：语音点歌已经识别并开出音乐TV，音乐服务新 token
也已拿到，但 mpv 仍是旧 token 启动的，所有 track/stream 返回 401、
loading failed。这里锁住三件事：
1. 登录接口不携带旧 Authorization；
2. 并发 401 只触发一次重新登录，后续请求复用新 token；
3. mpv 运行时通过 IPC 改写 http-header-fields，而不是只改 Python 字典。
"""
import ast
import io
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MUSIC_DIR = ROOT / "app" / "native" / "music-tv"
sys.path.insert(0, str(MUSIC_DIR))

from core import api as api_mod
from player.mpv import MpvAudio


class _Resp:
    def __init__(self, payload, status=200):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self, *_a):
        return self._body


def test_password_login_does_not_send_stale_authorization(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["headers"] = dict(req.header_items())
        return _Resp({"code": 0, "msg": "", "data": {"userToken": "new-token", "user": {}}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    api = api_mod.MusicApi("http://nas/music", token="stale-token")
    data = api.login("mohui945", "pw", "dev-1")
    assert data["userToken"] == "new-token"
    assert api.token == "new-token"
    assert "Authorization" not in seen["headers"]


def test_request_retries_with_new_token_after_unauthorized_code(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        auth = req.get_header("Authorization")
        calls.append(auth)
        if auth == "old-token":
            return _Resp({"code": 99999, "msg": "INVALID TOKEN", "data": None})
        return _Resp({"code": 0, "msg": "", "data": {"ok": True}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    api = api_mod.MusicApi("http://nas/music", token="old-token")
    logins = []

    def relogin():
        logins.append(1)
        api.token = "fresh-token"

    api.relogin = relogin
    assert api.get("track/stream") == {"ok": True}
    assert calls == ["old-token", "fresh-token"]
    assert len(logins) == 1


def test_concurrent_relogin_runs_once_and_reuses_fresh_token():
    api = api_mod.MusicApi("http://nas/music", token="old-token")
    calls = []
    entered = threading.Event()

    def relogin():
        calls.append(1)
        entered.set()
        time.sleep(0.15)
        api.token = "fresh-token"

    api.relogin = relogin
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(api._try_relogin, "track/stream", "old-token")
                for _ in range(4)]
        assert [f.result(timeout=2) for f in futs] == [True, True, True, True]
    assert calls == [1]
    assert api.token == "fresh-token"


def test_http_401_retries_with_fresh_token(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        auth = req.get_header("Authorization")
        calls.append(auth)
        if auth == "old-token":
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))
        return _Resp({"code": 0, "msg": "", "data": ["ok"]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    api = api_mod.MusicApi("http://nas/music", token="old-token")
    api.relogin = lambda: setattr(api, "token", "fresh-token")
    assert api.get("playlist/list") == ["ok"]
    assert calls == ["old-token", "fresh-token"]


class _Proc:
    def __init__(self, alive=True):
        self.alive = alive

    def poll(self):
        return None if self.alive else 1


def test_mpv_set_headers_hot_updates_running_process(monkeypatch):
    mpv = MpvAudio()
    assert mpv.set_headers({"Authorization": "old-token"})
    assert "--http-header-fields=Authorization: old-token" in mpv.build_args()

    sent = []

    def fake_command_raw(*args, timeout=3.0):
        sent.append(args)
        return {"error": "success", "data": None}

    monkeypatch.setattr(mpv, "command_raw", fake_command_raw)
    mpv.proc = _Proc(alive=True)
    mpv._sock = object()

    assert mpv.set_headers({"Authorization": "fresh-token"})
    assert sent == [("set_property", "http-header-fields", ["Authorization: fresh-token"])]
    assert "--http-header-fields=Authorization: fresh-token" in mpv.build_args()

    # 相同头不重复发 IPC
    assert mpv.set_headers({"Authorization": "fresh-token"})
    assert len(sent) == 1


def test_mpv_set_headers_reports_ipc_failure(monkeypatch):
    mpv = MpvAudio()
    mpv.set_headers({"Authorization": "old-token"})
    monkeypatch.setattr(mpv, "command_raw",
                        lambda *a, **kw: {"error": "property unavailable"})
    mpv.proc = _Proc(alive=True)
    mpv._sock = object()
    assert mpv.set_headers({"Authorization": "fresh-token"}) is False


def test_voice_finished_drains_stdout_before_clearing_process():
    src = (ROOT / "app" / "server" / "fnos-tv-launcher.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    func = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_voice_finished":
            func = node
            break
    assert func is not None
    body = ast.get_source_segment(src, func)
    assert "_voice_read_stdout()" in body
    assert body.index("_voice_read_stdout()") < body.index("_voice_proc = self._voice_proc, None")
