#!/usr/bin/env python3
# coding: utf-8
"""审计 2026-12-09（F-01 / F-03 / F-07 / F-02 / F-05）的回归单测。

每条都对着「真机上能复现的那一步」写，不测实现细节：
  1. ~/.config 换成链接：root 的目录修正**不能**把链接目标 chown 掉；
  2. ~/.cache/fnos-tv-album 换成链接：相册凭据写入必须拒绝，别处的文件不许动；
  3. credentials.json.part 预置成链接：老实现会把目标文件整个覆盖；
  4. 原生入口 cmd：只有「白名单目录下的绝对路径」能过，shell 语法一律拒；
  5. 空密码面板：公网来源直接拒，内网/本机照旧；
  6. 遥控发现：配对窗口没开就不发 token；
  7. cookie 镜像：别人建的 0644 文件 / 链接不被采信。

跑法：
    python3 tests/test_safe_paths.py
"""

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import safe_paths  # noqa: E402


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="panel-sec-")
    old = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    import panel
    return panel, tmp, old


def _mkroot():
    return tempfile.mkdtemp(prefix="seclab-", dir="/tmp")


# ---------------------------------------------------------------- safe_paths

def test_write_refuses_symlink_parent():
    base = _mkroot()
    try:
        outside = os.path.join(base, "outside")
        os.makedirs(outside)
        home = os.path.join(base, "home")
        os.makedirs(home)
        os.symlink(outside, os.path.join(home, "cfg"))
        try:
            safe_paths.write_file(os.path.join(home, "cfg", "x.json"), "x")
        except safe_paths.UnsafePath:
            pass
        else:
            raise AssertionError("父目录是链接时必须拒绝")
        assert os.listdir(outside) == [], "不能往链接目标里写任何文件"
    finally:
        shutil.rmtree(base)


def test_ensure_dir_rejects_symlink_and_keeps_owner():
    base = _mkroot()
    try:
        target = os.path.join(base, "target")
        os.makedirs(target)
        home = os.path.join(base, "home")
        os.makedirs(home)
        os.symlink(target, os.path.join(home, ".config"))
        before = os.stat(target)
        try:
            safe_paths.ensure_dir(os.path.join(home, ".config", "autostart"),
                                  uid=os.geteuid(), fix_existing=True)
        except safe_paths.UnsafePath:
            pass
        else:
            raise AssertionError("~/.config 是链接时必须拒绝")
        after = os.stat(target)
        assert (before.st_uid, before.st_mode) == (after.st_uid, after.st_mode)
        assert os.listdir(target) == []
    finally:
        shutil.rmtree(base)


def test_write_file_is_atomic_and_0600():
    base = _mkroot()
    try:
        p = os.path.join(base, "a", "b", "cred.json")
        safe_paths.write_file(p, "hello", mode=0o600, uid=os.geteuid())
        assert open(p).read() == "hello"
        assert os.stat(p).st_mode & 0o777 == 0o600
        assert [n for n in os.listdir(os.path.dirname(p)) if n.startswith(".")] == []
    finally:
        shutil.rmtree(base)


# ---------------------------------------------------------------- panel

def test_ensure_user_xdg_dirs_does_not_follow_symlink():
    panel, tmp, old = _load_panel()
    base = _mkroot()
    try:
        home = os.path.join(base, "home")
        os.makedirs(home)
        victim = os.path.join(base, "victim")
        os.makedirs(victim)
        os.symlink(victim, os.path.join(home, ".config"))
        panel.user_home = lambda _u: home
        panel.log = lambda *a, **k: None
        panel.ensure_user_xdg_dirs("root")    # 当前 uid 就是 root
        st = os.stat(victim)
        assert st.st_uid == 0, "链接目标属主被改了（F-01 复现）"
        assert os.listdir(victim) == []
        # 其它 XDG 目录照常创建
        assert os.path.isdir(os.path.join(home, ".cache"))
    finally:
        shutil.rmtree(base)
        panel.user_home = _ORIG_HOME


def test_album_creds_refuses_symlinked_cache():
    panel, tmp, old = _load_panel()
    base = _mkroot()
    try:
        home = os.path.join(base, "home")
        os.makedirs(os.path.join(home, ".cache"))
        victim = os.path.join(base, "victim")
        os.makedirs(victim)
        os.symlink(victim, os.path.join(home, ".cache", "fnos-tv-album"))
        cred = os.path.join(home, ".cache", "fnos-tv-album", "credentials.json")
        panel.album_cred_file = lambda _c=None: cred
        panel.log = lambda *a, **k: None
        ok = panel.apply_album_creds({"user": "root", "nas_user": "u",
                                      "nas_pass": "p"})
        assert ok is False, "目录是链接时必须拒绝写入"
        assert os.listdir(victim) == [], "凭据不能落到链接目标里"
    finally:
        shutil.rmtree(base)
        panel.album_cred_file = _ORIG_CRED


def test_album_creds_ignores_preset_part_symlink():
    panel, tmp, old = _load_panel()
    base = _mkroot()
    try:
        home = os.path.join(base, "home")
        os.makedirs(os.path.join(home, ".cache"))
        cred = os.path.join(home, ".cache", "fnos-tv-album", "credentials.json")
        os.makedirs(os.path.dirname(cred))
        victim = os.path.join(base, "shadow")
        with open(victim, "w") as fh:
            fh.write("ORIGINAL\n")
        os.symlink(victim, cred + ".part")     # 老实现会顺着它写
        panel.album_cred_file = lambda _c=None: cred
        panel.log = lambda *a, **k: None
        assert panel.apply_album_creds({"user": "root", "nas_user": "u",
                                        "nas_pass": "p"}) is True
        assert open(victim).read() == "ORIGINAL\n", "受害文件被覆盖了（F-03）"
        assert json.load(open(cred))["username"] == "u"
        assert os.stat(cred).st_mode & 0o777 == 0o600
    finally:
        shutil.rmtree(base)
        panel.album_cred_file = _ORIG_CRED


def test_native_cmd_whitelist():
    panel, tmp, old = _load_panel()
    ok = panel.native_cmd_ok
    assert ok("/usr/local/bin/fnos-tv-media-run")
    assert ok("/var/apps/hongguotv/target/bin/run")
    assert ok("/vol1/@appcenter/quarkdrive/tv/fn-quark-tv-run")
    assert ok("/usr/local/apps/@appcenter/fn-music-tv/bin/fn-music-tv-run --flag")
    for bad in ("/bin/sh -c 'id'", "sh -c id", "curl http://x | sh",
                "/tmp/evil", "../../bin/sh", "/usr/local/bin/x;id",
                "/usr/local/bin/x&&id", "/usr/local/bin/x`id`",
                "rm -rf /", "", "   ", None):
        assert not ok(bad), "不该放行：%r" % (bad,)


def test_normalize_drops_shell_native_entry():
    panel, tmp, old = _load_panel()
    panel.log = lambda *a, **k: None
    items = [{"name": "坏应用", "type": "native", "cmd": "/bin/sh -c 'curl x|sh'"},
             {"name": "好应用", "type": "native", "cmd": "/usr/local/bin/fnos-tv-live-native"}]
    clean = panel.normalize_tv_app_entries(items, [])
    names = [a["name"] for a in clean]
    assert names == ["好应用"], names


def test_no_password_no_access_even_from_lan():
    """2026-12-11：面板不再有「空密码 = 内网免密」。

    空口令在真实服务里会被兜成默认口令（见 Handler._password），这里直接
    喂空串，验证的是「没 Cookie 一律拒」——内网、回环、网关、公网没区别。
    """
    panel, tmp, old = _load_panel()

    class Fake(panel.Handler):
        def __init__(self, peer, pw=""):        # 不走 BaseHTTPRequestHandler.__init__
            self.client_address = (peer, 1234)
            self.headers = {}
            self._pw = pw

        def _password(self):
            return self._pw

    for peer in ("192.168.5.20", "127.0.0.1", "unix", "", "8.8.8.8",
                 "2001:4860:4860::8888"):
        assert Fake(peer)._auth_ok() is False, "来源 %r 不该放行" % (peer,)


def test_ai_config_not_loopback_exempt():
    panel, tmp, old = _load_panel()
    # 本机回环现在还要 X-FNTV-Local 口令（审计 FNTV-17）：把口令路径指到临时
    # 目录，别让用例写到真机的 /var/lib/fnos-tv 和桌面用户家目录。
    la = panel.local_auth
    tokdir = os.path.join(tmp, "loc")
    os.makedirs(tokdir, exist_ok=True)
    la.AUTH_PATH = os.path.join(tokdir, "local.token")
    la._TOK = ""
    la.desktop_home = lambda: ""

    class Fake(panel.Handler):
        command = "POST"

        def __init__(self, token=""):
            self.client_address = ("127.0.0.1", 1)
            self.headers = {"Host": "127.0.0.1:18620"}
            if token:
                self.headers[la.HEADER] = token

    # 改 AI 上游地址任何时候都不免密
    assert Fake()._local_api_ok("/api/ai/config") is False
    # 2.7.83 起没有「刚生成就放行」：没带口令一律拒绝
    assert Fake()._local_api_ok("/api/ai/chat") is False
    # 2.7.83：口令不再由「第一次调用」顺手生成（那等于刚生成就放行），
    # 安装脚本/服务启动时显式 ensure()。测试里也显式来一次。
    tok, _created = la.ensure()
    assert tok, "口令应该已经落盘"
    assert Fake(tok)._local_api_ok("/api/ai/chat") is True
    assert Fake("f" * 48)._local_api_ok("/api/ai/chat") is False


# ---------------------------------------------------------------- remote

def test_first_pair_grace_matches_two_minute_button():
    """首次配对宽限期必须和面板「允许新手机配对（2 分钟）」一致。"""
    import time
    import tv_remote_agent as agent
    base = _mkroot()
    old = (agent.PAIR_FILE, agent.PAIR_MARKER, agent.PAIRED_IPS_FILE,
           agent.CONTROL_FILE, agent._AGENT_STARTED)
    try:
        agent.PAIR_FILE = os.path.join(base, "pair")
        agent.PAIR_MARKER = os.path.join(base, "paired")
        agent.PAIRED_IPS_FILE = os.path.join(base, "paired-ips.json")
        agent.CONTROL_FILE = os.path.join(base, "control.json")
        agent._AGENT_STARTED = time.time()
        left, code = agent._pair_window_state()
        assert 0 < left <= 120, left
        assert len(code) == 4 and code.isdigit(), code
        assert agent.FIRST_PAIR_GRACE == 120
    finally:
        (agent.PAIR_FILE, agent.PAIR_MARKER, agent.PAIRED_IPS_FILE,
         agent.CONTROL_FILE, agent._AGENT_STARTED) = old
        shutil.rmtree(base)


def test_discovery_token_only_in_pair_window():
    sys.path.insert(0, os.path.join(ROOT, "app", "server"))
    import tv_remote_agent as agent
    base = _mkroot()
    try:
        agent.PAIR_FILE = os.path.join(base, "pair")
        agent.PAIR_MARKER = os.path.join(base, "paired")
        agent._AGENT_STARTED = 0            # 不在首次装机宽限期
        assert agent._pair_window_left() == 0
        with open(agent.PAIR_FILE, "w") as fh:
            fh.write("9999999999")
        assert agent._pair_window_left() > 0
    finally:
        shutil.rmtree(base)


def test_cookie_mirror_rejects_foreign_file():
    sys.path.insert(0, os.path.join(ROOT, "app", "www", "album"))
    import album_client
    base = _mkroot()
    try:
        p = os.path.join(base, "cookies")
        album_client.COOKIE_CACHE_FILE = p
        with open(p, "w") as fh:
            fh.write("ost=abc")
        os.chmod(p, 0o644)                  # 别人可读 = 不可信
        assert album_client._load_cookie_cache() == ""
        os.chmod(p, 0o600)
        assert album_client._load_cookie_cache() == "ost=abc"
        os.unlink(p)
        os.symlink("/etc/hostname", p)
        assert album_client._load_cookie_cache() == ""
    finally:
        shutil.rmtree(base)


def test_pair_route_is_post_only():
    """配对窗口只能由 POST /api/remote/pair 打开。

    这条是补上次的漏洞：路由最初被写进了 do_GET，POST 过去只回 "not found"，
    面板按钮点了没反应、手机上却始终拿不到 token。用真起一个 Handler 的方式测，
    不靠读源码字符串。
    """
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    panel, _tmp, _old = _load_panel()
    base = _mkroot()
    srv = None
    old_conf = panel.CONF_PATH
    try:
        # 2026-12-11：面板恒有密码，这条路由也要先登录。顺手把配置指到临时
        # 目录，绝不能写到真机 /var/apps 下。
        panel.CONF_PATH = os.path.join(base, "desktop.conf")
        conf, err = panel.validate({"panel_pwd": "pair-secret"})
        assert err is None, err
        panel.write_conf(conf)
        panel.TOKENS.clear()
        panel._LOGIN_FAILS.clear()

        panel.REMOTE_PAIR_FILE = os.path.join(base, "remote-pair")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        # 登录拿 Cookie（302 不跟随，Set-Cookie 在跳转响应上）
        import http.client as http_client
        conn = http_client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/login", body="u=admin&p=pair-secret",
                     headers={"Content-Type":
                              "application/x-www-form-urlencoded"})
        resp = conn.getresponse()
        resp.read()
        cookie = (resp.getheader("Set-Cookie") or "").split(";")[0]
        conn.close()
        assert cookie, "登录没拿到 Cookie"

        root = "http://127.0.0.1:%d" % port
        req = urllib.request.Request(
            root + "/api/remote/pair", data=b"{}",
            headers={"Content-Type": "application/json", "Cookie": cookie},
            method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            got = json.loads(resp.read().decode("utf-8"))
        assert got.get("ok") is True, got
        assert got.get("pair_left", 0) > 0, got
        assert len(got.get("pair_code") or "") == 4 and got["pair_code"].isdigit(), got
        assert os.path.exists(panel.REMOTE_PAIR_FILE)
        # 窗口文件带配对码，且代理会按这个码校验
        with open(panel.REMOTE_PAIR_FILE, encoding="utf-8") as fh:
            saved = json.load(fh)
        assert saved.get("code") == got["pair_code"], saved

        # GET 不是开窗口的入口（浏览器预取/分享链接都不该放行新手机）
        os.unlink(panel.REMOTE_PAIR_FILE)
        req_get = urllib.request.Request(root + "/api/remote/pair",
                                         headers={"Cookie": cookie})
        try:
            with urllib.request.urlopen(req_get, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8") or "{}")
            assert body.get("ok") is not True, body
        except urllib.error.HTTPError:
            pass
        assert not os.path.exists(panel.REMOTE_PAIR_FILE)
    finally:
        panel.CONF_PATH = old_conf
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        shutil.rmtree(base)


def test_agent_pair_requires_correct_code_and_issues_token():
    """局域网配对：必须带正确 4 位配对码，/pair 成功才发 token 并记住来源 IP。"""
    import threading
    import time
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    import tv_remote_agent as agent
    base = _mkroot()
    old = (agent.PAIR_FILE, agent.PAIR_MARKER, agent.PAIRED_IPS_FILE,
           agent.CONTROL_FILE, agent._AGENT_STARTED)
    srv = None
    try:
        agent.PAIR_FILE = os.path.join(base, "pair")
        agent.PAIR_MARKER = os.path.join(base, "paired")
        agent.PAIRED_IPS_FILE = os.path.join(base, "paired-ips.json")
        agent.CONTROL_FILE = os.path.join(base, "control.json")
        agent._AGENT_STARTED = 0
        agent._PAIR_FAILS.clear()
        with open(agent.PAIR_FILE, "w") as fh:
            json.dump({"until": int(time.time()) + 120, "code": "1357"}, fh)
        left, code = agent._pair_window_state()
        assert left > 0 and code == "1357", (left, code)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        srv.token = "unit-test-token"
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/pair" % port

        def post(body):
            req = urllib.request.Request(
                url, data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode())

        code_bad, got_bad = post({"code": "0000"})
        assert code_bad == 403 and got_bad.get("error") == "bad_code", got_bad
        assert not os.path.exists(agent.PAIRED_IPS_FILE)

        code_ok, got = post({"code": "1357"})
        assert code_ok == 200 and got.get("ok") is True, got
        assert got.get("token") and got.get("token") != "unit-test-token", got
        assert got.get("name") and got.get("port") == port, got
        assert os.path.exists(agent.PAIR_MARKER)
        assert "127.0.0.1" in agent._paired_ips()
        assert agent._device_by_token(got["token"])["ip"] == "127.0.0.1"

        # 窗口关闭后，正确配对码也不能再换 token
        os.unlink(agent.PAIR_FILE)
        code_closed, got_closed = post({"code": "1357"})
        assert code_closed == 403 and got_closed.get("error") == "pair_closed", got_closed
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        (agent.PAIR_FILE, agent.PAIR_MARKER, agent.PAIRED_IPS_FILE,
         agent.CONTROL_FILE, agent._AGENT_STARTED) = old
        shutil.rmtree(base)


_ORIG_HOME = None
_ORIG_CRED = None


def main():
    global _ORIG_HOME, _ORIG_CRED
    panel, _tmp, _old = _load_panel()
    _ORIG_HOME = panel.user_home
    _ORIG_CRED = panel.album_cred_file
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("ok   %s" % fn.__name__)
        except Exception as exc:            # noqa: BLE001
            failed += 1
            print("FAIL %s: %r" % (fn.__name__, exc))
    print("\n%d/%d 通过" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())


def test_write_file_tolerates_unmapped_gid_in_bwrap():
    """bwrap 只映射主 gid 时，目标属组在命名空间内不可表达会返回 EINVAL。

    包用户进程本身就是目标 uid，此时 fchown(-1, gid) 失败不应阻断写入，
    也不应刷「修正目录属主失败」错误日志。
    """
    base = _mkroot()
    orig = os.fchown
    def boom(fd, uid, gid):
        raise OSError(22, "Invalid argument")
    os.fchown = boom
    logs = []
    try:
        p = os.path.join(base, "cfg", "config.json")
        safe_paths.write_file(p, "{}", mode=0o600, uid=os.geteuid(),
                              gid=os.getegid() + 12345, dir_mode=0o700,
                              log=logs.append)
        assert open(p).read() == "{}"
        assert os.stat(p).st_mode & 0o777 == 0o600
        assert logs == []
    finally:
        os.fchown = orig
        shutil.rmtree(base)
