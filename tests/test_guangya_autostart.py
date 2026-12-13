"""光鸭云盘磁贴点开时，应用没在跑要能自己起来。

真机 laomi 2026-12-08：应用中心里 guangyapan-tv 是 stopped，TV 上点「光鸭云盘」
8767 反代连不上上游 socket，回一行 503 纯文本；用户反馈「这个光鸭我也启动不了它」。
电视上只有遥控器，没人会去网页应用中心点启动。

现在反代连不上上游时先请面板（root）代启，再等 socket；面板侧只认本机回环。
"""
import importlib.util
import os
import panel_source
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 面板靠同目录模块（local_auth 等）工作；单跑这个文件时没人替它把目录放进
# sys.path（全量跑时是别的用例的副作用），这里自己加，别依赖执行顺序。
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")
PROXY = os.path.join(ROOT, "app", "server", "guangya_proxy.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


panel = _load("panel_gystart", PANEL)
proxy = _load("guangya_gystart", PROXY)


def test_local_api_allows_app_start_from_loopback_only(tmp_path, monkeypatch):
    # 回环免密现在还要 X-FNTV-Local 口令（审计 FNTV-17）：这里把口令路径指到
    # 临时目录，别写进真机的 /var/lib/fnos-tv。
    la = panel.local_auth
    tok = "t" * 48
    monkeypatch.setattr(la, "AUTH_PATH", str(tmp_path / "local.token"))
    monkeypatch.setattr(la, "_TOK", tok)
    monkeypatch.setattr(la, "desktop_home", lambda: "")
    (tmp_path / "local.token").write_text(tok + "\n", encoding="utf-8")
    ok_headers = {"Host": "127.0.0.1:18620", la.HEADER: tok}

    h = types.SimpleNamespace(client_address=("127.0.0.1", 5555),
                              headers=dict(ok_headers), command="POST")
    assert panel.Handler._local_api_ok(h, "/api/app-start") is True
    assert panel.Handler._local_api_ok(h, "/api/app-start/x") is False
    # 只来自回环、不带口令 → 拒（插件就是这种身份）
    h4 = types.SimpleNamespace(client_address=("127.0.0.1", 5555), command="POST",
                               headers={"Host": "127.0.0.1:18620"})
    assert panel.Handler._local_api_ok(h4, "/api/app-start") is False
    h2 = types.SimpleNamespace(client_address=("192.168.5.4", 5555),
                               headers=dict(ok_headers))
    assert panel.Handler._local_api_ok(h2, "/api/app-start") is False
    h3 = types.SimpleNamespace(client_address=("127.0.0.1", 5555),
                               headers=dict(ok_headers,
                                            **{"X-Forwarded-For": "192.168.5.4"}))
    assert panel.Handler._local_api_ok(h3, "/api/app-start") is False


def test_proxy_asks_panel_to_start_once(monkeypatch):
    calls = []

    class FakeResp:
        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        calls.append((req.full_url, req.data))
        return FakeResp()

    monkeypatch.setattr(proxy.urllib.request, "urlopen", fake_urlopen)
    proxy._start_guard["t"] = 0.0
    proxy.request_panel_start()
    proxy.request_panel_start()          # 30 秒内不再重复请求
    assert len(calls) == 1
    assert calls[0][0].endswith("/api/app-start")
    assert b"guangyapan-tv" in calls[0][1]


def test_wait_socket_returns_when_socket_appears(monkeypatch):
    seq = {"n": 0}

    def fake_resolve():
        seq["n"] += 1
        return "/x/app.sock" if seq["n"] > 2 else ""

    monkeypatch.setattr(proxy, "resolve_socket_path", fake_resolve)
    monkeypatch.setattr(proxy.time, "sleep", lambda s: None)
    assert proxy.wait_socket(10) == "/x/app.sock"


def test_wait_socket_times_out(monkeypatch):
    """socket 一直不出现要按时放弃，不能死等（这里用假时钟推进）。"""
    clock = {"t": 1000.0}
    monkeypatch.setattr(proxy, "resolve_socket_path", lambda: "")
    monkeypatch.setattr(proxy.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(proxy.time, "time", lambda: clock["t"])
    assert proxy.wait_socket(10) == ""
    assert clock["t"] >= 1010.0


LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def test_desktop_probes_shell_backend_before_loading():
    """端口在听不等于上游活着：桌面打开壳型磁贴前要先探健康状态。

    这里不 import 启动器（要 PyQt），按本仓库对启动器的一贯做法查源码契约。
    """
    src = open(LAUNCHER, encoding="utf-8").read()
    # 端口与上游映射只有一份（契约包），启动器只是引用
    assert "LOCAL_BACKENDS_UPSTREAM = dict(C_APPS.LOCAL_PORT_PKGS)" in src
    contracts = open(os.path.join(ROOT, "app", "lib", "fntv_contracts",
                                  "apps.py"), encoding="utf-8").read()
    assert "ports.GUANGYA: \"guangyapan-tv\"" in contracts
    assert "def _ensure_upstream(self, url, port):" in src
    assert "def _probe_tile_url(self, url):" in src
    # 必须在 _ensure_backend 之后真的被调用，否则登记了也白登记
    assert "backend_ready = self._ensure_upstream(url, backend_port)" in src
    # 必须走面板的通用启动入口，不能自己 sudo / 直接调应用中心
    assert "C_API.P_APP_START" in src
    assert "appcenter-cli" not in src.split("LOCAL_BACKENDS_UPSTREAM")[1][:4000]
