#!/usr/bin/env python3
# coding: utf-8
"""2026-11-28 挖 BUG 审计的修复回归测试（BUG-1/2/3/4/5/6/7/8）。

每个用例对应 BUG_REPORT.md 里的一条发现，修复前必红、修复后必绿。
跑法：python3 -m pytest tests/test_bugfix_regression.py -q
"""

import importlib.util
import json
import os
import panel_source
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="bugfix-panel-")
    # 目录名必须叫 fnos-desktop：panel._env_dir 有归属校验，名字不对会
    # 回退到真机 /var/apps/...（2026-11-28 审计 PoC 踩过，绝不能碰真配置）
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel, tmp


panel, _TMP = _load_panel()


@pytest.fixture()
def panel_env(tmp_path, monkeypatch):
    """把面板的配置路径全部指到临时目录，屏蔽碰真机的副作用。"""
    etc = tmp_path / "etc" / "fnos-desktop"
    etc.mkdir(parents=True)
    monkeypatch.setattr(panel, "CONF_PATH", str(etc / "desktop.conf"))
    monkeypatch.setattr(panel, "TV_APPS_CONF", str(etc / "tv_apps.json"))
    monkeypatch.setattr(panel, "INITIAL_PWD_PATH", str(etc / "initial-pwd"))
    monkeypatch.setattr(panel, "apply_album_creds", lambda conf: True)
    monkeypatch.setattr(panel, "ensure_lightdm", lambda *a, **k: None)
    monkeypatch.setattr(panel, "apply_autostart", lambda *a, **k: None)
    monkeypatch.setattr(panel, "sync_tv_conf_mirror", lambda *a, **k: None)
    panel.TOKENS.clear()
    panel._LOGIN_FAILS.clear()
    return etc


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def _http(method, url, body=None, cookie=None, form=False):
    r = urllib.request.Request(url, method=method)
    r.add_header("Content-Type",
                 "application/x-www-form-urlencoded" if form else "application/json")
    if cookie:
        r.add_header("Cookie", cookie)
    data = body.encode() if isinstance(body, str) else (
        json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(r, data, timeout=10) as resp:
            return resp.status, resp.read().decode(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers


def _login(base, pwd):
    # 302 的 Set-Cookie 在跳转响应上，必须禁止跟随重定向才拿得到
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    r = urllib.request.Request(base + "/login", method="POST",
                               data=("p=" + pwd).encode())
    r.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        resp = opener.open(r, timeout=10)
    except urllib.error.HTTPError as e:
        resp = e
    return resp.headers.get("Set-Cookie", "").split(";")[0]


def _set_pwd(pwd):
    conf, err = panel.validate({"panel_pwd": pwd})
    assert err is None, err
    panel.write_conf(conf)


# ---------------------------------------------------------------- BUG-1

def test_bug1_validate_rejects_newlines(panel_env):
    conf, err = panel.validate({"nas_user": "a", "nas_pass": "p\npanel_pwd="})
    assert conf is None and "换行" in err
    conf, err = panel.validate({"nas_user": "a\nuser=zz", "nas_pass": "p"})
    assert conf is None and "换行" in err
    conf, err = panel.validate({"nas_user": "a", "nas_pass": "x" * 257})
    assert conf is None and "过长" in err
    # 正常值不受影响
    conf, err = panel.validate({"nas_user": "a", "nas_pass": "正常密码"})
    assert err is None


def test_bug1_write_conf_guard(panel_env):
    with pytest.raises(ValueError):
        panel.write_conf({"nas_pass": "p\npanel_pwd="})


def test_bug1_purge_plan_user_whitelist(panel_env):
    """配置被污染时 purge-plan-user 必须输出空串（卸载 heredoc 的输入闸）。"""
    with open(panel.CONF_PATH, "w", encoding="utf-8") as fh:
        fh.write("user=zz$(touch /tmp/should-not-run)\n")
    env = dict(os.environ, TRIM_PKGETC=os.path.dirname(panel.CONF_PATH),
               TRIM_PKGVAR=os.environ["TRIM_PKGVAR"])
    out = subprocess.run([sys.executable, os.path.join(ROOT, "app", "server", "panel.py"),
                          "purge-plan-user"], capture_output=True, text=True, env=env)
    assert out.stdout.strip() == ""
    with open(panel.CONF_PATH, "w", encoding="utf-8") as fh:
        fh.write("user=tvuser\n")
    out = subprocess.run([sys.executable, os.path.join(ROOT, "app", "server", "panel.py"),
                          "purge-plan-user"], capture_output=True, text=True, env=env)
    assert out.stdout.strip() == "tvuser"


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_bug1_uninstall_init_has_shell_guard():
    text = open(os.path.join(ROOT, "cmd", "uninstall_init"), encoding="utf-8").read()
    assert "grep -Eq '^[a-z_][a-z0-9_-]{0,31}$'" in text
    assert "tr -cd 'a-zA-Z0-9.+- '" in text


# ---------------------------------------------------------------- BUG-4

def test_bug4_password_change_revokes_old_token(panel_env):
    # 口令统一走 8 位下限（审计 V4-A1）：这里用长口令，测的是「改密即吊销旧 token」。
    _set_pwd("Passw0rdA")
    srv, base = _serve(panel.Handler)
    try:
        old_cookie = _login(base, "Passw0rdA")
        assert _http("GET", base + "/api/config", cookie=old_cookie)[0] == 200
        # A → B（带旧 Cookie 的合法改密）
        assert _http("POST", base + "/api/panel/change-password",
                     {"old": "Passw0rdA", "new": "Passw0rdB"},
                     cookie=old_cookie)[0] == 200
        # 用 B 登录再改回 A
        cookie_b = _login(base, "Passw0rdB")
        assert _http("POST", base + "/api/panel/change-password",
                     {"old": "Passw0rdB", "new": "Passw0rdA"},
                     cookie=cookie_b)[0] == 200
        # 改密前泄露的旧 Cookie 必须失效（修复前会复活）
        assert _http("GET", base + "/api/config", cookie=old_cookie)[0] == 401
    finally:
        srv.shutdown()


def test_bug4_cli_path_write_conf_also_revokes(panel_env):
    """不经 HTTP、直接 write_conf 改密（CLI apply/setup 路径）同样要吊销。"""
    _set_pwd("A")
    h = panel.Handler.__new__(panel.Handler)
    tok = h._issue_token()
    h.headers = {"Cookie": "fdpwd=" + tok}
    assert h._auth_ok()
    _set_pwd("B")
    _set_pwd("A")
    assert not h._auth_ok(), "直写配置改密再改回，旧 token 仍复活"


# ---------------------------------------------------------------- BUG-3

def test_bug3_get_tv_apps_is_read_only(panel_env, monkeypatch):
    # 2026-12-11：面板不再有「空密码内网免密」，这里改成先设口令再登录拿 Cookie。
    _set_pwd("s3cret")
    apps = [{"name": "A", "url": "http://a.example/"},
            {"name": "B", "url": "http://b.example/"}]
    with open(panel.TV_APPS_CONF, "w", encoding="utf-8") as fh:
        json.dump({"home": ["A", "B"], "apps": apps}, fh)
    monkeypatch.setattr(panel, "backfill_app_icons", lambda apps: 1)
    srv, base = _serve(panel.Handler)
    try:
        cookie = _login(base, "s3cret")
        assert cookie, "登录没拿到 Cookie"
        mt0 = os.stat(panel.TV_APPS_CONF).st_mtime_ns
        time.sleep(0.01)
        code, body, _ = _http("GET", base + "/api/tv-apps", cookie=cookie)
        assert code == 200 and json.loads(body)["ok"]
        assert os.stat(panel.TV_APPS_CONF).st_mtime_ns == mt0, "GET 仍在写盘"
    finally:
        srv.shutdown()


def test_bug3_sync_does_not_clobber_concurrent_save(panel_env, monkeypatch):
    apps = [{"name": "A", "url": "http://a.example/"},
            {"name": "B", "url": "http://b.example/"}]
    with open(panel.TV_APPS_CONF, "w", encoding="utf-8") as fh:
        json.dump({"home": ["A", "B"], "apps": apps}, fh)
    monkeypatch.setattr(panel, "backfill_app_icons", lambda a: 0)
    monkeypatch.setattr(panel, "migrate_tv_apps", lambda a: (0, 0))

    in_discover = threading.Event()
    let_sync_finish = threading.Event()

    def fake_backfill(apps):
        # sync 已持锁、读完旧快照，在这里停住等 POST 来抢锁。
        # （精简版 sync 不再调 discover，改在补图标这一步卡住同一个窗口。）
        in_discover.set()
        assert let_sync_finish.wait(5)
        return 0

    monkeypatch.setattr(panel, "backfill_app_icons", fake_backfill)
    t_sync = threading.Thread(target=panel.sync_new_apps_into_conf)
    t_sync.start()
    assert in_discover.wait(5)

    saved = []

    def post_save():
        # 模拟 POST /api/tv-apps 的写盘段：必须等 sync 出锁才能写
        with panel._TV_APPS_LOCK:
            panel._tv_apps_write(["C"], [{"name": "C", "url": "http://c.example/"}])
            saved.append(True)

    t_post = threading.Thread(target=post_save)
    t_post.start()
    time.sleep(0.15)
    assert not saved, "POST 没被锁挡住？"
    let_sync_finish.set()
    t_sync.join(5)
    t_post.join(5)
    final = json.load(open(panel.TV_APPS_CONF, encoding="utf-8"))
    assert [a["name"] for a in final["apps"]] == ["C"], "用户保存仍被覆盖"


# ---------------------------------------------------------------- BUG-6

def test_bug6_ipv6_rate_limit_aggregates_64(panel_env):
    for i in range(5):
        panel._login_note("2001:db8:1:2:%x::1" % i, False)
    assert panel._login_locked("2001:db8:1:2:ffff::9") is True
    assert panel._login_locked("2001:db8:1:3::1") is False   # 另一个 /64
    assert panel._login_locked("192.168.1.50") is False      # IPv4 不受牵连


# ---------------------------------------------------------------- BUG-5

def test_bug5_m3u_fetch_total_deadline(panel_env, monkeypatch):
    class Trickle(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "99999999")
            self.end_headers()
            try:
                for _ in range(300):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass

    srv, base = _serve(Trickle)
    monkeypatch.setattr(panel, "M3U_FETCH_DEADLINE", 1)
    try:
        t0 = time.time()
        n = panel.count_live_channels(base + "/slow.m3u")
        elapsed = time.time() - t0
        assert n == -1
        assert elapsed < 8, "慢速响应仍拖了 %.1fs" % elapsed
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- BUG-7

def test_bug7_upgrade_fallback_is_tv():
    """升级兜底必须落到 TV 桌面，且不再出现 xfce 的默认值。"""
    up = open(os.path.join(ROOT, "cmd", "upgrade_callback"), encoding="utf-8").read()
    ins = open(os.path.join(ROOT, "cmd", "install_callback"), encoding="utf-8").read()
    cfg = open(os.path.join(ROOT, "cmd", "config_callback"), encoding="utf-8").read()
    assert "apply --de tv" in up
    assert ":-xfce" not in ins and "--de tv" in ins
    assert ":-xfce" not in cfg and "--de tv" in cfg


# ---------------------------------------------------------------- BUG-2 / BUG-8

def _load_album():
    src = os.path.join(ROOT, "app", "www", "album")
    sys.path.insert(0, src)
    spec = importlib.util.spec_from_file_location(
        "album_server_bugfix", os.path.join(src, "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


album = _load_album()


@pytest.fixture()
def album_env(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(album, "_CACHE_DIR_MEMO", {"path": ""})
    with album._URLS_LOCK:
        album._URLS.clear()
        album._URLS[1] = {"m": "http://127.0.0.1:9/never",
                          "o": "http://127.0.0.1:9/never-o", "s": "", "xs": "", "v": ""}

    class FakeClient:
        def stream(self, target):
            return b"REAL-PHOTO-BYTES"

        def list_photos(self, start, end, limit=300, offset=0):
            return {"code": 0, "data": {"list": []}}

    monkeypatch.setattr(album, "AlbumClient", FakeClient)
    return xdg


def test_bug2_cache_dir_is_private(album_env):
    # 公共 /tmp 下即使有人抢注了同名目录，也绝不能被选用
    squatted = os.path.join(tempfile.gettempdir(), "fnos-tv-album-cache")
    os.makedirs(squatted, exist_ok=True)
    d = album._cache_dir()
    assert d != squatted
    assert d.startswith(str(album_env))
    st = os.stat(d)
    assert st.st_uid == os.geteuid()
    assert stat.S_IMODE(st.st_mode) == 0o700
    try:
        os.rmdir(squatted)   # 测试自己建的空目录，随手清掉
    except OSError:
        pass


def test_bug2_cache_files_0600_and_size_whitelist(album_env):
    srv, base = _serve(album.Handler)
    try:
        code, body, _ = _http("GET", base + "/thumb?id=1&s=m")
        assert code == 200 and body == "REAL-PHOTO-BYTES"
        cf = os.path.join(album._cache_dir(), "1-m.bin")
        assert stat.S_IMODE(os.stat(cf).st_mode) == 0o600
        # s 参数带路径分量：被白名单收编成 m，绝不在缓存目录外落文件
        evil = os.path.join(os.path.dirname(str(album_env)), "evil.bin")
        code, _, _ = _http("GET", base + "/thumb?id=1&s=../../evil")
        assert code == 200
        assert not os.path.exists(evil)
    finally:
        srv.shutdown()


def test_bug8_photos_bad_params_400(album_env):
    srv, base = _serve(album.Handler)
    try:
        code, body, _ = _http("GET", base + "/api/photos?limit=abc")
        assert code == 400
        code, body, _ = _http("GET", base + "/api/photos?offset=-5")
        assert code in (200, 401, 503)   # 夹取后正常走流程，不再 500(ValueError)
    finally:
        srv.shutdown()


def test_bug8_cache_eviction(album_env, monkeypatch):
    monkeypatch.setattr(album, "_CACHE_MAX_BYTES", 20)
    srv, base = _serve(album.Handler)
    try:
        _http("GET", base + "/thumb?id=1&s=m")
        time.sleep(0.02)
        _http("GET", base + "/orig?id=1")
        files = [f for f in os.listdir(album._cache_dir()) if f.endswith(".bin")]
        total = sum(os.path.getsize(os.path.join(album._cache_dir(), f)) for f in files)
        assert total <= 20, "缓存未限额：%s" % files
    finally:
        srv.shutdown()

# ---------------------------------------------------------------- 包用户模式回调

def test_package_mode_validate_allows_bundle_user(panel_env, monkeypatch):
    """包用户 uid 在系统号段（<1000），但它是应用自己的沙箱账号。

    2026-12-21 真机升级 2.7.144 失败：install_callback 在 PACKAGE_MODE 下把
    user 归一成 fnos-desktop 后，又被「uid<1000 视为系统账号」拒绝，
    validate 返回错误，应用中心报 APP_UPDATE_FAILED_INSTALL_CALLBACK_SCRIPT_EXCEPTION。
    """
    class _Pw:
        pw_name = "fnos-desktop"
        pw_uid = 947
        pw_gid = 901
        pw_dir = "/nonexistent"

    monkeypatch.setattr(panel, "PACKAGE_MODE", True)
    monkeypatch.setattr(panel, "BUNDLE_USER", "fnos-desktop")
    monkeypatch.setattr(panel.pwd, "getpwnam", lambda name: _Pw())
    conf, err = panel.validate({"user": "mohui945"})
    assert err is None, err
    assert conf["user"] == "fnos-desktop"

    # 非包用户时仍然拒绝系统账号
    monkeypatch.setattr(panel, "PACKAGE_MODE", False)
    conf, err = panel.validate({"user": "fnos-desktop"})
    assert conf is None and "系统账号" in err
