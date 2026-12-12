"""本机回环口令（审计 FNTV-17，2026-12-11）。

面板的 /api/ai/*、/api/app-start、/api/tv-voice 原来「来自 127.0.0.1 就免认证」，
而插件也是本机进程、同一个用户。口令落两处：/var 下的权威副本（root 0600）和
桌面用户家目录里的镜像（插件被 bwrap 关起来后两处都看不见）。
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


def _setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(LA, "AUTH_PATH", str(tmp_path / "var" / "local.token"))
    monkeypatch.setattr(LA, "_TOK", "")
    monkeypatch.setattr(LA, "_HOME", None)
    monkeypatch.setattr(LA, "desktop_home", lambda: str(home))
    return home


def _user_token(home):
    return home / ".config" / "fnos-tv" / "local.token"


def test_ensure_creates_and_mirrors(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch)
    tok, created = LA.ensure()
    assert created is True
    assert len(tok) == 48
    with open(LA.AUTH_PATH, encoding="utf-8") as fh:
        assert fh.read().strip() == tok
    assert _user_token(home).read_text(encoding="utf-8").strip() == tok
    # 第二次不该再生成，也不该改内容
    tok2, created2 = LA.ensure()
    assert (tok2, created2) == (tok, False)


def test_token_files_are_private(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch)
    LA.ensure()
    assert stat.S_IMODE(os.stat(LA.AUTH_PATH).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(_user_token(home)).st_mode) == 0o600


def test_current_falls_back_to_user_copy(tmp_path, monkeypatch):
    """桌面用户读不到 /var 里那份（root 0600），得能退回自家镜像。"""
    home = _setup(tmp_path, monkeypatch)
    tok, _ = LA.ensure()
    os.unlink(LA.AUTH_PATH)
    assert LA.current() == tok
    assert LA.headers() == {LA.HEADER: tok}


def test_check_only_accepts_exact_token(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    tok, _ = LA.ensure()
    assert LA.check(tok) is True
    assert LA.check("") is False
    assert LA.check("0" * 48) is False
    assert LA.check(tok[:-1]) is False


def test_mirror_is_repaired_if_stale(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch)
    tok, _ = LA.ensure()
    _user_token(home).write_text("stale-stale-stale-stale\n", encoding="utf-8")
    LA.ensure()
    assert _user_token(home).read_text(encoding="utf-8").strip() == tok
