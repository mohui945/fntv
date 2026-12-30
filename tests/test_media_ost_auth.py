"""影视TV 纯原生登录态回归：fnos_login 取 ost cookie + 401 热更新 mpv 请求头。"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import types
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "app" / "native" / "media-tv"


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, MEDIA / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_mpv_module():
    saved_core = sys.modules.get("core")
    saved_va = sys.modules.get("core.vaapi_gpu")
    fake_core = types.ModuleType("core")
    fake_va = types.ModuleType("core.vaapi_gpu")
    fake_va.select_decoder = lambda: {"hwdec": "no", "device": "", "env": {}}
    fake_va.present_args = lambda: []
    sys.modules["core"] = fake_core
    sys.modules["core.vaapi_gpu"] = fake_va
    try:
        return _load("media_mpv_ost_test", "player/mpv.py")
    finally:
        if saved_core is None:
            sys.modules.pop("core", None)
        else:
            sys.modules["core"] = saved_core
        if saved_va is None:
            sys.modules.pop("core.vaapi_gpu", None)
        else:
            sys.modules["core.vaapi_gpu"] = saved_va


def test_login_gateway_url_uses_https_5667_for_media_gateway():
    session = _load("media_session_gateway_test", "core/session.py")
    assert session.login_gateway_url("http://192.168.5.17:5666") == "https://192.168.5.17:5667"
    assert session.login_gateway_url("192.168.5.17:5666") == "https://192.168.5.17:5667"
    assert session.login_gateway_url("https://192.168.5.17:5667") == "https://192.168.5.17:5667"
    assert session.login_gateway_url("") == ""


def test_ost_session_uses_fnos_login_and_caches():
    session = _load("media_session_ost_test", "core/session.py")
    calls = []

    def fake_login(server, user, password, timeout=10.0):
        calls.append((server, user, password, timeout))
        return "ost=tok-%d" % len(calls)

    sess = session.OstSession("http://192.168.5.17:5666", "u", "p", login_fn=fake_login)
    assert sess.refresh() == "ost=tok-1"
    assert sess.refresh() == "ost=tok-1"          # 缓存命中
    assert len(calls) == 1
    assert sess.refresh(force=True) == "ost=tok-2"  # 401 强制刷新
    assert calls[0][:3] == ("http://192.168.5.17:5666", "u", "p")


def test_ost_session_rejects_invalid_login_result():
    session = _load("media_session_ost_bad_test", "core/session.py")
    sess = session.OstSession("http://nas:5666", "u", "p", login_fn=lambda *a, **k: "bad")
    assert sess.refresh() == ""
    sess2 = session.OstSession("http://nas:5666", "u", "p",
                               login_fn=lambda *a, **k: "ost=")
    assert sess2.refresh() == ""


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


def test_fsapi_401_relogin_retries_once(monkeypatch):
    api_mod = _load("media_api_ost_test", "core/api.py")
    calls = []

    def fake_urlopen(req, timeout=None):
        auth = req.get_header("Authorization")
        calls.append(auth)
        if auth == "old-token":
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))
        return _Resp({"code": 0, "msg": "", "data": {"ok": True}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    api = api_mod.FsApi("http://nas:5666", token="old-token")
    logins = []

    def relogin():
        logins.append(1)
        api.token = "fresh-token"

    api.relogin = relogin
    assert api.get("/v/api/v1/user/info") == {"ok": True}
    assert calls == ["old-token", "fresh-token"]
    assert len(logins) == 1


def test_mpv_headers_include_ost_cookie_and_ipc_hot_update(monkeypatch):
    mpv_mod = _load_mpv_module()
    mpv = mpv_mod.MpvPlayer(123, "http://nas/v/play/1", token="tok",
                            headers={"Authorization": "tok", "Cookie": "ost=old"})
    arg = next(a for a in mpv.build_args() if a.startswith("--http-header-fields="))
    assert "Authorization: tok" in arg and "Cookie: ost=old" in arg

    sent = []
    monkeypatch.setattr(mpv, "command_raw",
                        lambda *a, **kw: sent.append(a) or {"error": "success", "data": None})
    mpv.proc = types.SimpleNamespace(poll=lambda: None)
    mpv._sock = object()
    assert mpv.set_headers({"Authorization": "new", "Cookie": "ost=new"}) is True
    assert sent == [("set_property", "http-header-fields",
                     ["Authorization: new", "Cookie: ost=new"])]
    arg2 = next(a for a in mpv.build_args() if a.startswith("--http-header-fields="))
    assert "Cookie: ost=new" in arg2


def test_player_401_self_heals_via_ipc_headers():
    """模拟 mpv 报 401：重新登录拿新 ost，IPC 热更新并续播当前位置。

    子进程运行，避免 media-tv 的顶层 ui/core/player 包污染其他套件的模块缓存。
    """
    import os
    import subprocess

    script = r"""
import os, sys, types
ROOT = os.environ["FNTV_ROOT"]
MEDIA = os.path.join(ROOT, "app", "native", "media-tv")
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))
sys.path.insert(0, MEDIA)
from ui.pages.player import PlayerPage
from ui import async_bg

class FakeMpv:
    def __init__(self):
        self.headers = {"Authorization": "old", "Cookie": "ost=old"}
        self.events = [{"event": "end-file", "reason": "error",
                        "error": "HTTP error 401 Unauthorized"}]
        self.calls = []
    def drain_events(self):
        ev, self.events = self.events, []
        return ev
    def read_new_log(self):
        return ""
    def set_headers(self, headers):
        self.calls.append(("set_headers", dict(headers)))
        self.headers = dict(headers)
        return True
    def loadfile(self, url, start=None):
        self.calls.append(("loadfile", url, start))
        return True

class Dummy:
    _is_auth_error_text = staticmethod(PlayerPage._is_auth_error_text)
    _check_mpv_auth_error = PlayerPage._check_mpv_auth_error
    _trigger_stream_auth_refresh = PlayerPage._trigger_stream_auth_refresh
    _on_stream_auth_ok = PlayerPage._on_stream_auth_ok
    _on_stream_auth_err = PlayerPage._on_stream_auth_err
    def __init__(self):
        self.mpv = FakeMpv()
        self._auth_refreshing = False
        self._auth_retry_count = 0
        self.play_url = "http://nas/v/play/1"
        self.position = 42.5
        self._idle_since = 9.0
        self.toasts = []
        self.fails = []
        self.ctx = types.SimpleNamespace(
            refresh_stream_auth=lambda: {"Authorization": "new",
                                          "Cookie": "ost=new"})
    def toast(self, text, ms=0):
        self.toasts.append(text)
    def _fail(self, text):
        self.fails.append(text)

async_bg.run_bg = lambda fn, ok=None, err=None, *a, **kw: ok(fn()) if ok else None
d = Dummy()
assert d._check_mpv_auth_error() is True
assert d.fails == []
assert d._auth_retry_count == 1
assert d.mpv.calls[0][0] == "set_headers"
assert d.mpv.calls[0][1] == {"Authorization": "new", "Cookie": "ost=new"}
assert d.mpv.calls[1] == ("loadfile", "http://nas/v/play/1", 42.5)
assert d.mpv.headers["Cookie"] == "ost=new"
print("OK")
"""
    env = dict(os.environ)
    env.update({"QT_QPA_PLATFORM": "offscreen", "FNTV_ROOT": str(ROOT)})
    proc = subprocess.run([sys.executable, "-c", script],
                          capture_output=True, text=True, timeout=25, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "OK" in proc.stdout
