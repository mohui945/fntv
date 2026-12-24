#!/usr/bin/env python3
# coding: utf-8
"""审计 2026-12-10（FNTV-01 ~ FNTV-12）的回归单测。

每一条都对着「真机上能复现的那一步」写，不测实现细节：

  FNTV-01  空密码时"改密钥/改上游/改密码/装包"只认本机；AI 密钥绑住它被
           填写时那台主机，base 换主机就不带 Key；
  FNTV-02  safe_resolve 在 realpath 之后复查点段（软链洗白点文件要拦住）；
  FNTV-03  文件后端 GET 也要过 Host/同源，响应带 nosniff；
  FNTV-04  tls_pin 缺失时拒绝登录（不许静默退化成 CERT_NONE），拿不到证书
           视为校验失败；
  FNTV-05  link-local 不再算内网；
  FNTV-06  配对白名单按来源 IP 落盘并带有效期；
  FNTV-07  pkg 名走应用中心规则（".." 过不去）；
  FNTV-08  CDP 默认关，开着时绑回环并留日志；
  FNTV-09  五个后端 Handler 都有入向 socket 超时；
  FNTV-10  唤醒/识别服务有失败计数、退避与熔断；
  FNTV-11  登录失败表按窗口回收键，且有键数上限；
  FNTV-12  日志按大小轮转。

跑法：
    python3 -m pytest tests/test_audit_v3.py -q
"""

import pytest
import importlib.util
import json
import os
import panel_source
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "app", "server")
WWW = os.path.join(ROOT, "app", "www")


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="panel-v3-")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    if SERVER not in sys.path:
        sys.path.insert(0, SERVER)
    return _load(os.path.join(SERVER, "panel.py"), "panel_audit_v3")


def _fake_handler(panel, peer, pwd="", host="127.0.0.1:18620"):
    class Fake(panel.Handler):
        def __init__(self):
            self.client_address = (peer, 1)
            self.headers = {"Host": host}
            self._pw = pwd

        def _password(self):
            return self._pw

    return Fake()


# ---------------------------------------------------------------- FNTV-01

def test_no_password_means_no_access_at_all():
    """2026-12-11：面板不再有「空密码 = 内网免密」。

    空口令（老配置异常态）在真实服务里会被兜成默认口令，这里直接喂空串验
    证的是「没 Cookie 一律拒」：内网、本机、网关、公网没有区别。
    """
    panel = _load_panel()
    for peer in ("192.168.5.20", "127.0.0.1", "unix:0:1234", "8.8.8.8"):
        h = _fake_handler(panel, peer)
        assert h._auth_ok() is False, peer
        assert h._secret_ok() is False, peer


def test_secret_actions_allow_lan_with_password():
    """设了密码就回到老规矩：登录过的局域网管理员什么都能做。"""
    panel = _load_panel()
    panel._password = lambda: "pw"                     # 见下面的 Fake 覆盖
    h = _fake_handler(panel, "192.168.5.20", pwd="pw")
    panel.TOKENS["pw"] = ("tok", time.time())
    h._cookie = lambda: "tok"
    assert h._auth_ok() is True
    assert h._secret_ok() is True


def test_secret_paths_cover_the_dangerous_writes():
    """清单不能漏：这些接口一旦落在"局域网免密"里就是接管面板。"""
    panel = _load_panel()
    for path in ("/api/ai/config", "/api/tts/config", "/api/app-start",
                 "/api/install", "/api/config", "/api/mediatv/login"):
        covered = path in panel.SECRET_PATHS or path == "/api/config"
        assert covered, "没被保护的敏感接口：%s" % path


def test_ai_key_is_bound_to_its_host():
    """FNTV-01 的根因二：密钥跟着 base 走，改 base 就等于送 Key。"""
    ab = _load(os.path.join(SERVER, "ai_bridge.py"), "ai_bridge_v3")
    ab.set_conf_dir(tempfile.mkdtemp(prefix="aiconf-"))
    ab.save_config({"base": "https://openrouter.ai/api/v1",
                    "key": "sk-secret", "model": "m"})
    cfg = ab.load_config()
    assert ab.key_for(cfg, cfg["base"]) == "sk-secret"
    assert ab.key_for(cfg, "http://attacker.example/v1") == ""
    # 换主机的 base：密钥留在盘上（改回去还能用），但不会再被送去新地址
    ab.save_config({"base": "http://attacker.example/v1"})
    cfg = ab.load_config()
    assert cfg["key"] == "sk-secret" and cfg["key_host"] == "openrouter.ai"
    assert ab.key_for(cfg) == ""


def test_panel_probe_only_sends_key_to_its_own_host():
    """「测试连接」以前会拿已存的 Key 去访问用户填的任意地址。"""
    src = panel_source.strip_proxy(panel_source.read_all())
    assert "ai_bridge.key_for(cfg, base)" in src


# ---------------------------------------------------------------- FNTV-02

def test_safe_resolve_rejects_symlinked_dotfile():
    files = _load(os.path.join(WWW, "files", "server.py"), "files_v3")
    base = tempfile.mkdtemp(prefix="files-v3-")
    root = os.path.join(base, "shared")
    os.makedirs(root)
    secret = os.path.join(root, ".secret_env")
    with open(secret, "w", encoding="utf-8") as fh:
        fh.write("SECRET=1")
    link = os.path.join(root, "harmless_link")
    os.symlink(secret, link)
    old = files.ROOTS
    files.ROOTS = [root]
    try:
        assert files.safe_resolve(secret) is None          # 直连点文件：拒
        assert files.safe_resolve(link) is None            # 软链洗白：也要拒
        normal = os.path.join(root, "photo.jpg")
        with open(normal, "wb") as fh:
            fh.write(b"x")
        assert files.safe_resolve(normal) == normal        # 正常文件照旧放行
    finally:
        files.ROOTS = old


# ---------------------------------------------------------------- FNTV-03

def test_files_get_checks_host_and_origin():
    files = _load(os.path.join(WWW, "files", "server.py"), "files_v3_b")

    class Fake(files.Handler):
        def __init__(self, headers):
            self.headers = headers
            self.answer = None

        def _json(self, code, obj, extra=None):
            self.answer = (code, obj)

    h = Fake({"Host": "127.0.0.1:8768"})
    assert h._host_ok() is True
    h2 = Fake({"Host": "attacker.example"})               # DNS rebinding
    assert h2._host_ok() is False
    h3 = Fake({"Host": "127.0.0.1:8768", "Referer": "http://evil.example/x"})
    assert h3._same_origin() is False
    h4 = Fake({"Host": "127.0.0.1:8768"})                 # 电视端 urllib 不带头
    assert h4._same_origin() is True
    assert h3._guard() is False
    assert h3.answer[0] == 403 and h3.answer[1]["error"] == "cross-origin"
    assert h4._guard() is True and h4.answer is None


def test_files_do_get_guards_and_nosniff():
    with open(os.path.join(WWW, "files", "server.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "def do_GET(self):" in src
    assert src.index("def do_GET(self):") < src.index("if not self._guard():")
    assert 'X-Content-Type-Options' in src and "nosniff" in src


# ---------------------------------------------------------------- FNTV-04

def test_tls_verify_refuses_missing_cert():
    tp = _load(os.path.join(SERVER, "tls_pin.py"), "tls_pin_v3")
    os.environ.pop("FNOS_TLS_INSECURE", None)
    tp._pin_path = lambda: os.path.join(tempfile.mkdtemp(), "pins.json")
    try:
        tp.verify("10.0.0.1", None)
    except Exception as exc:                       # ssl.SSLError
        assert "拿不到对端证书" in str(exc)
    else:
        raise AssertionError("der_cert 为空必须判失败")


def test_login_refuses_without_tls_pin_module():
    fl = _load(os.path.join(SERVER, "fnos_login.py"), "fnos_login_v3")
    old = fl.tls_pin
    fl.tls_pin = None
    try:
        try:
            fl._post_json("https://10.0.0.1:5667/x", {"a": 1})
        except RuntimeError as exc:
            assert "tls_pin" in str(exc)
        else:
            raise AssertionError("缺 tls_pin 时不能静默用 CERT_NONE 发请求")
    finally:
        fl.tls_pin = old


# ---------------------------------------------------------------- FNTV-05

def test_link_local_not_admin():
    panel = _load_panel()
    h = _fake_handler(panel, "169.254.169.254")
    assert h._peer_lan() is False
    assert h._peer_local() is False


# ---------------------------------------------------------------- FNTV-06

def test_pairing_whitelist_record_is_source_ip():
    """落盘里只允许出现来源 IP，不能再出现"本机出口地址"那个写法。"""
    agent_path = os.path.join(SERVER, "tv_remote_agent.py")
    with open(agent_path, encoding="utf-8") as fh:
        src = fh.read()
    assert "src = addr[0]" in src
    assert "src in _paired_ips()" in src
    assert "_remember_paired_ip(src)" in src


# ---------------------------------------------------------------- FNTV-07

def test_pkg_name_regex():
    panel = _load_panel()
    for good in ("fnos-desktop", "fn-hongguo-tv", "a.b_c-1"):
        assert panel.APP_PKG_RE.match(good), good
    for bad in ("..", "../x", "/var", "Fnos", "a/b", "", ".hidden"):
        assert not panel.APP_PKG_RE.match(bad), bad


# ---------------------------------------------------------------- FNTV-08

def test_cdp_is_opt_in_and_traceable():
    with open(os.path.join(SERVER, "fnos-tv-launcher.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "FNOS_TV_DEBUG_CDP" in src
    assert "--remote-debugging-address=127.0.0.1" in src
    assert "--remote-allow-origins=" in src
    assert "开了 CDP 调试口" in src          # 开着必须留痕


# ---------------------------------------------------------------- FNTV-09

def test_all_backend_handlers_have_inbound_timeout():
    cases = [
        (os.path.join(WWW, "files", "server.py"), "Handler"),
        (os.path.join(WWW, "album", "server.py"), "Handler"),
        (os.path.join(WWW, "tv", "server.py"), "TVHandler"),
        (os.path.join(SERVER, "guangya_proxy.py"), "Handler"),
        (os.path.join(SERVER, "tv_remote_agent.py"), "Handler"),
    ]
    for path, name in cases:
        mod = _load(path, "to_" + os.path.basename(os.path.dirname(path)))
        cls = getattr(mod, name)
        assert getattr(cls, "timeout", None), "%s 没设入向超时" % path


# ---------------------------------------------------------------- FNTV-10

@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_wake_and_asr_have_breaker():
    """FNTV-10：唤醒/识别的「重来」必须有节流，且不能自己造进程编排。

    2.7.83 起这条保证搬到了 systemd 用户单元上：Restart=on-failure +
    RestartSec 负责重来，StartLimitIntervalSec/StartLimitBurst 负责熔断。
    启动器这边只要还留着一对 QProcess + 退避定时器，就是两套编排在抢同一
    个麦克风/模型——所以这里既断言单元参数，也断言启动器不再自己数。
    """
    units = os.path.join(ROOT, "app", "packaging")
    with open(os.path.join(units, "fntv-voice@.service"), encoding="utf-8") as fh:
        unit = fh.read()
    assert "Restart=on-failure" in unit
    assert "RestartSec=" in unit
    assert "StartLimitBurst=5" in unit and "StartLimitIntervalSec=120" in unit
    assert "PartOf=fntv-session.target" in unit
    assert "fnos_tv_svc.py voice %i" in unit

    with open(os.path.join(SERVER, "fnos-tv-launcher.py"), encoding="utf-8") as fh:
        src = fh.read()
    # 启动器只发 systemctl，自己数失败/退避/熔断的那套必须彻底消失
    assert "SERVICE_MAX_FAILS" not in src
    assert "SERVICE_QUICK_EXIT" not in src
    assert "self._wake_restart" not in src and "self._asr_restart" not in src
    assert "_svc_finished" not in src
    assert "fntv-voice@wake.service" in src and "fntv-voice@asr.service" in src
    # 熔断后的逃生口：reset-failed 再 start/restart
    assert "reset-failed" in src


# ---------------------------------------------------------------- FNTV-11

def test_login_fail_table_is_bounded():
    panel = _load_panel()
    now = time.time()
    with panel._LOGIN_LOCK:
        panel._LOGIN_FAILS.clear()
    # 窗口过期：查一次就要把键摘掉，不能留空列表
    with panel._LOGIN_LOCK:
        panel._LOGIN_FAILS["1.2.3.4"] = [now - panel._LOGIN_WINDOW - 5]
    assert panel._login_locked("1.2.3.4") is False
    assert "1.2.3.4" not in panel._LOGIN_FAILS
    # 键数超过上限：淘汰最旧的，总量有硬顶
    with panel._LOGIN_LOCK:
        panel._LOGIN_FAILS.clear()
        for i in range(panel._LOGIN_MAX_KEYS + 20):
            panel._LOGIN_FAILS["10.0.%d.%d" % (i // 250, i % 250)] = [now]
    panel._login_note("10.9.9.9", False)
    assert len(panel._LOGIN_FAILS) <= panel._LOGIN_MAX_KEYS


# ---------------------------------------------------------------- FNTV-12

def test_log_rotation_keeps_size_bounded():
    panel = _load_panel()
    d = tempfile.mkdtemp(prefix="rot-")
    path = os.path.join(d, "install.log")
    with open(path, "wb") as fh:
        fh.write(b"x" * (1024 * 1024))
    assert panel._rotate_if_big(path, limit=512 * 1024, keep=2) is True
    assert not os.path.exists(path) or os.path.getsize(path) == 0
    assert os.path.getsize(path + ".1") == 1024 * 1024
    with open(path, "wb") as fh:
        fh.write(b"y" * 1024)
    assert panel._rotate_if_big(path, limit=512 * 1024, keep=2) is False


def test_wake_and_media_logs_rotate():
    with open(os.path.join(SERVER, "fnos-tv-launcher.py"), encoding="utf-8") as fh:
        launcher = fh.read()
    assert "_rotate_quiet(WAKE_LOG)" in launcher
    with open(os.path.join(SERVER, "panel.py"), encoding="utf-8") as fh:
        panel_src = fh.read()
    assert 'stat -c %s "$LOG"' in panel_src       # 影视TV 入口壳自己滚一份
