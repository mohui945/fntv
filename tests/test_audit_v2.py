"""审计报告 v2（2026-12-09）留下的回归点，按条目一一对应。

F-12 status/config 脱敏、F-13 /raw 点路径、F-19A unix 限速键、F-19B 直播源白名单、
F-19C 自定义协议来源校验。F-09/F-14/F-16/F-18 在别的用例里已经覆盖到函数级。
"""
import importlib.util
import io
import json
import os
import panel_source
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
WWW = os.path.join(ROOT, "app", "www")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_panel_conf_redaction():
    """F-12：status/config 里的 panel_pwd / nas_pass 必须是空串 + 存没存标记。"""
    if SERVER not in sys.path:
        sys.path.insert(0, SERVER)
    panel = load(os.path.join(SERVER, "panel.py"), "panel_audit_v2")
    conf = {"de": "tv", "user": "u", "panel_pwd": "PP", "nas_pass": "NN",
            "nas_user": "u"}
    out = panel.redact_conf(conf)
    assert out["panel_pwd"] == "" and out["nas_pass"] == ""
    assert out["panel_pwd_set"] is True and out["nas_pass_set"] is True
    assert "PP" not in json.dumps(out) and "NN" not in json.dumps(out)
    empty = panel.redact_conf({"de": "tv", "panel_pwd": "", "nas_pass": ""})
    assert empty["panel_pwd_set"] is False and empty["nas_pass_set"] is False


def test_panel_secret_keys_cover_all_password_fields():
    """新增密码字段必须进 SECRET_CONF_KEYS，否则又会在 status 里裸奔。"""
    if SERVER not in sys.path:
        sys.path.insert(0, SERVER)
    panel = load(os.path.join(SERVER, "panel.py"), "panel_audit_v2_b")
    pwd_keys = [k for k in panel.DEFAULTS if "pwd" in k or "pass" in k]
    for k in pwd_keys:
        assert k in panel.SECRET_CONF_KEYS, "漏脱敏的键：%s" % k


def test_files_safe_resolve_rejects_dot_paths():
    """F-13：文件服务的 /raw 不能再读 ~/.ssh、~/.cache/fnos-tv-album 之类。"""
    files_dir = os.path.join(WWW, "files")
    if files_dir not in sys.path:
        sys.path.insert(0, files_dir)
    server = load(os.path.join(files_dir, "server.py"), "files_server_audit_v2")
    assert server.safe_resolve("/etc/hostname") is None
    home = os.path.expanduser("~")
    assert server.safe_resolve(os.path.join(home, ".ssh", "id_ed25519")) is None
    assert server.safe_resolve(
        os.path.join(home, ".cache", "fnos-tv-album", "credentials.json")) is None
    # 正常数据卷路径不受影响
    if os.path.isdir("/vol1/1000"):
        assert server.safe_resolve("/vol1/1000") is not None


def test_panel_login_key_keeps_unix_peers_apart():
    """F-19A：unix 连接不能共用一个限速键（否则一个进程就能锁死所有人）。"""
    if SERVER not in sys.path:
        sys.path.insert(0, SERVER)
    panel = load(os.path.join(SERVER, "panel.py"), "panel_audit_v2_c")
    assert panel._login_key("192.168.1.10") == "192.168.1.10"
    assert panel._login_key("unix:0:111") == "unix:0:111"
    assert panel._login_key("unix:0:222") != panel._login_key("unix:0:111")
    # IPv6 仍按 /64 聚合
    a = panel._login_key("2408:8207:1234:5678::1")
    b = panel._login_key("2408:8207:1234:5678::2")
    assert a == b


def test_tv_channels_only_serves_configured_source():
    """F-19B：/api/channels 只认面板里配置的那一个源。"""
    tv_dir = os.path.join(WWW, "tv")
    tv = load(os.path.join(tv_dir, "server.py"), "tv_server_audit_v2")
    cfg = os.path.join(ROOT, "tests", ".tmp_live_source.json")
    tv.LIVE_SOURCE_FILE = cfg
    tv.PANEL_LIVE_API = "http://127.0.0.1:1/api/live-source"   # 必然失败，走文件
    with open(cfg, "w", encoding="utf-8") as fh:
        json.dump({"m3u": "http://example.com/live.m3u"}, fh)
    try:
        assert tv.configured_m3u() == "http://example.com/live.m3u"
    finally:
        os.unlink(cfg)


def test_tv_cross_host_redirect_rejected():
    """F-19B：远端 m3u 302 到本机面板必须被拒，否则就是 SSRF。"""
    tv_dir = os.path.join(WWW, "tv")
    tv = load(os.path.join(tv_dir, "server.py"), "tv_server_audit_v2_b")
    h = object.__new__(tv._NoCrossRedirect)
    fake_fp = io.BytesIO()
    req = types.SimpleNamespace(full_url="http://evil.example/x.m3u")
    try:
        h.redirect_request(req, fake_fp, 302, "Found", {},
                           "http://127.0.0.1:18620/api/config")
    except Exception as exc:            # noqa: BLE001 — 任何异常都算拒绝
        assert "跨主机跳转" in str(exc) or "拒绝" in str(exc)
    else:
        raise AssertionError("跨主机跳转没有被拒绝")


def test_native_scheme_origin_allowlist():
    """F-19C：fnosnative:// 只接受本地页和 NAS 域发起的请求。"""
    np = load(os.path.join(SERVER, "native_player.py"), "native_audit_v2")
    h = np.SchemeHandler.__new__(np.SchemeHandler)
    h._player = types.SimpleNamespace(
        win=types.SimpleNamespace(nas_host="192.168.1.10"))
    assert h._origin_allowed("127.0.0.1") is True
    assert h._origin_allowed("localhost") is True
    assert h._origin_allowed("192.168.1.10") is True
    assert h._origin_allowed("evil.example") is False
    assert h._origin_allowed("") is False


def test_peer_local_only_trusts_root_gateway():
    """_peer_local 只回答「是不是真·本机这一跳」（FNTV-01/05 起收紧）。

    app.sock 改成 0600 root-only 之后，能连上来的只有 trim_http_cgi（root），
    而它对 /app/fnos-desktop 要求管理员登录，所以 unix:0:* 可以按本机放行；
    其它 uid 的 unix 对端（本机普通账号伪造）一律不算本机。

    局域网私网来源不再算「本机」：空密码时它仍然能用面板（_peer_lan），
    但「改密钥 / 改密码 / 装包」这类动作只认本机（_secret_ok）。
    """
    panel = load(os.path.join(SERVER, "panel.py"), "panel_peer_local")
    h = object.__new__(panel.Handler)
    cases = [
        ("unix:0:12345", True),
        ("unix:1000:7", False),
        ("unix", False),
        ("127.0.0.1", True),
        ("::1", True),
        ("192.168.5.7", False),      # 局域网 ≠ 本机
        ("10.1.2.3", False),
        ("169.254.1.1", False),      # link-local 不算（FNTV-05）
        ("8.8.8.8", False),
        ("", False),
    ]
    for peer, want in cases:
        h.client_address = (peer, 0)
        assert h._peer_local() is want, (peer, want)


def test_peer_lan_keeps_lan_but_drops_link_local():
    """空密码的产品语义（局域网免密）保留，但公网与 link-local 不算内网。"""
    panel = load(os.path.join(SERVER, "panel.py"), "panel_peer_lan")
    h = object.__new__(panel.Handler)
    cases = [
        ("192.168.5.7", True),
        ("10.1.2.3", True),
        ("172.20.1.1", True),
        ("127.0.0.1", True),
        ("169.254.10.20", False),
        ("8.8.8.8", False),
        ("1.1.1.1", False),
        ("", False),
    ]
    for peer, want in cases:
        h.client_address = (peer, 0)
        assert h._peer_lan() is want, (peer, want)
