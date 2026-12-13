"""本机回环口令 + 「可信本机调用」判定（审计 FNTV-17 / 架构第 6 项）。

2.7.83 起与以前有三处不同，这个文件就守这三处：
  1. 口令只留一份（/var/lib/fnos-tv/shared/local.token，0640，属组 AppUsers），
     不再往桌面用户家目录抄镜像；
  2. 「刚生成的那一次放行」没有了；写不进去就是没有口令，一律拒绝；
  3. 「是不是可信本机调用」只由 trusted_local() 判定，面板与其它服务都调它。
"""
import importlib.util
import os
import stat
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(SRC, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LA = _load("local_auth", "local_auth.py")


class _FakeHandler(object):
    def __init__(self, peer="127.0.0.1", host="127.0.0.1:18620", headers=None):
        self.client_address = (peer, 1234)
        self.headers = dict(headers or {})
        if host is not None:
            self.headers.setdefault("Host", host)


def _setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(LA, "SHARED_DIR", str(tmp_path / "shared"))
    monkeypatch.setattr(LA, "AUTH_PATH", str(tmp_path / "shared" / "local.token"))
    monkeypatch.setattr(LA, "_TOK", "")
    monkeypatch.setattr(LA, "_HOME", None)
    monkeypatch.setattr(LA, "desktop_home", lambda: str(home))
    monkeypatch.setattr(LA, "_shared_gid", lambda: os.getgid())
    # 真机 /var 下可能还留着旧副本，测试必须把它挡住，否则会读到真文件
    monkeypatch.setattr(LA, "LEGACY_PATHS",
                        (str(tmp_path / "legacy" / "local.token"),
                         os.path.join(".config", "fnos-tv", "local.token")))
    return home


def test_ensure_creates_single_copy(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch)
    tok, created = LA.ensure()
    assert created is True
    assert len(tok) == 48
    with open(LA.AUTH_PATH, encoding="utf-8") as fh:
        assert fh.read().strip() == tok
    # 不再有家目录镜像：那份文件必须不存在
    assert not (home / ".config" / "fnos-tv" / "local.token").exists()
    tok2, created2 = LA.ensure()
    assert (tok2, created2) == (tok, False)


def test_token_file_is_group_readable_only(tmp_path, monkeypatch):
    """面板用户和桌面用户都不是 root，靠属组读；别人读不到。"""
    _setup(tmp_path, monkeypatch)
    LA.ensure()
    mode = stat.S_IMODE(os.stat(LA.AUTH_PATH).st_mode)
    assert mode == 0o640, "口令应是 0640（owner rw、组 r），实际 %o" % mode
    assert os.path.dirname(LA.AUTH_PATH) == str(tmp_path / "shared")


def test_shared_gid_prefers_appusers_only_when_desktop_user_is_member(tmp_path, monkeypatch):
    """真机 AppUsers 是空组：这时必须退回桌面用户主组，否则桌面读不到口令。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(LA, "desktop_home", lambda: str(home))

    class _G(object):
        gr_gid = 901
        gr_mem = ["someone-else"]

    monkeypatch.setattr(LA.grp, "getgrnam", lambda _n: _G())
    assert LA._shared_gid() == home.stat().st_gid

    _G.gr_mem = [home.name]
    assert LA._shared_gid() == 901


def test_ensure_fails_closed_when_write_impossible(tmp_path, monkeypatch):
    """写不进去就不给口令——不许退化成「没有口令也能用」。"""
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(LA, "_write", lambda tok: False)
    tok, created = LA.ensure()
    assert tok == "" and created is True
    assert LA.check("x" * 48) is False


def test_current_reads_legacy_only_for_transition(tmp_path, monkeypatch):
    """老机器上唯一那份还没生成时，只读旧副本过渡（且不会再写镜像）。"""
    home = _setup(tmp_path, monkeypatch)
    legacy = home / ".config" / "fnos-tv" / "local.token"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy-legacy-legacy-legacy\n", encoding="utf-8")
    assert LA.current() == "legacy-legacy-legacy-legacy"
    removed = LA.cleanup_legacy()
    assert str(legacy) in removed and not legacy.exists()


def test_check_only_accepts_exact_token(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    tok, _ = LA.ensure()
    assert LA.check(tok) is True
    assert LA.check("") is False
    assert LA.check("0" * 48) is False
    assert LA.check(tok[:-1]) is False


def test_trusted_local_requires_all_four_conditions(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    tok, _ = LA.ensure()
    good = _FakeHandler(headers={LA.HEADER: tok})
    assert LA.trusted_local(good) is True

    # 1) 非回环来源
    assert LA.trusted_local(_FakeHandler(peer="192.168.1.9",
                                         headers={LA.HEADER: tok})) is False
    # 2) Host 不是回环（DNS rebinding 的常见手法）
    assert LA.trusted_local(_FakeHandler(host="evil.example.com",
                                         headers={LA.HEADER: tok})) is False
    # 3) 带转发头（从网关/反代进来）
    h = _FakeHandler(headers={LA.HEADER: tok, "X-Forwarded-For": "1.2.3.4"})
    assert LA.trusted_local(h) is False
    # 4) 口令不对 / 没带
    assert LA.trusted_local(_FakeHandler(headers={LA.HEADER: "x" * 48})) is False
    assert LA.trusted_local(_FakeHandler()) is False


def test_trusted_local_refuses_without_token_file(tmp_path, monkeypatch):
    """口令文件缺失时不是放行，而是拒绝。"""
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(LA, "_write", lambda tok: False)
    monkeypatch.setattr(LA, "_read", lambda path: "")
    assert LA.trusted_local(_FakeHandler(headers={LA.HEADER: "x" * 48})) is False
