# coding: utf-8
"""2.7.94 静态复核（v4）里确认项的对应用例。

覆盖 2026-12-14 的四处改动：
  * V4-P1  local_auth 写本机口令：临时名随机 + O_EXCL|O_NOFOLLOW + 全程 fd
  * V4-A1  面板口令策略统一（通用 /api/config 与专用改密接口同一套）
  * V4-2  safe_paths 不再 fchown 已存在的祖先目录
  * V4-3  atomic_write 在临时文件 fd 上改属主，不再按最终路径 chown
"""
import importlib.util
import os
import sys

import pytest

# 复用回归测试里的面板夹具（起真 Handler + 临时配置目录）
from test_bugfix_regression import panel_env  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def local_auth():
    return _load("fn_local_auth_sec", os.path.join(ROOT, "app", "server", "local_auth.py"))


@pytest.fixture(scope="module")
def safe_paths():
    return _load("fn_safe_paths_sec", os.path.join(ROOT, "app", "server", "safe_paths.py"))


# ---------------------------------------------------------------- V4-P1

def test_local_token_write_ignores_planted_tmp_link(local_auth, tmp_path, monkeypatch):
    """shared 目录里预置 local.token.tmp 链接，不能把 root 的写入带去目标文件。"""
    shared = tmp_path / "shared"
    shared.mkdir()
    target = tmp_path / "victim"
    target.write_text("keep-me", encoding="utf-8")
    # 老实现用的固定名；新实现根本不会再碰它
    (shared / "local.token.tmp").symlink_to(target)
    # 连最终文件本身被换成链接也不行：replace 换掉的是链接这一项目录项
    (shared / "local.token").symlink_to(target)
    monkeypatch.setattr(local_auth, "SHARED_DIR", str(shared))
    monkeypatch.setattr(local_auth, "AUTH_PATH", str(shared / "local.token"))
    assert local_auth._write("a" * 48) is True
    assert target.read_text(encoding="utf-8") == "keep-me"
    st = os.lstat(shared / "local.token")
    assert not os.path.islink(shared / "local.token")
    assert st.st_size == 49


def test_local_token_write_refuses_symlinked_dir(local_auth, tmp_path, monkeypatch):
    """shared 目录本身是链接时失败关闭（不跟随、不在别处写文件）。"""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "shared"
    link.symlink_to(real)
    monkeypatch.setattr(local_auth, "SHARED_DIR", str(link))
    monkeypatch.setattr(local_auth, "AUTH_PATH", str(link / "local.token"))
    assert local_auth._write("b" * 48) is False
    assert list(real.iterdir()) == []


# ---------------------------------------------------------------- V4-2

def test_safe_paths_does_not_chown_existing_ancestors(safe_paths, tmp_path, monkeypatch):
    """fix_existing 只修最后一级：/home 这类祖先不许被改成别人所有。"""
    root = tmp_path / "home" / "tvuser" / ".cache"
    root.mkdir(parents=True)
    fixed = []

    def fake_fix(fd, path, uid, gid, mode, log):
        fixed.append(path)

    monkeypatch.setattr(safe_paths, "_fix_fd", fake_fix)
    fd = safe_paths.open_dir(str(root), create=True, uid=1000, gid=1000,
                             fix_existing=True)
    os.close(fd)
    assert fixed == [str(root)]


def test_safe_paths_created_dirs_are_still_fixed(safe_paths, tmp_path, monkeypatch):
    """新建的层级照旧要修属主（否则用户写不进去）。"""
    root = tmp_path / "a" / "b"
    fixed = []
    monkeypatch.setattr(safe_paths, "_fix_fd",
                        lambda fd, p, uid, gid, mode, log: fixed.append(p))
    fd = safe_paths.open_dir(str(root), create=True, uid=1000, gid=1000,
                             fix_existing=True)
    os.close(fd)
    assert fixed == [str(tmp_path / "a"), str(root)]


# ---------------------------------------------------------------- V4-3

def test_atomic_write_chowns_the_temp_fd(panel_env):
    """属主在临时文件 fd 上改好再 replace，不给「换掉最终路径」留窗口。"""
    import panel

    target = os.path.join(os.environ["TRIM_PKGVAR"], "fdowner.txt")
    calls = []
    real_fchown = os.fchown
    real_replace = os.replace

    def spy_fchown(fd, uid, gid):
        calls.append(("fchown", isinstance(fd, int), uid))
        return None                       # 不真改，交给真实流程继续

    def spy_replace(src, dst, **kw):
        calls.append(("replace", dst))
        return real_replace(src, dst, **kw)

    os.fchown, os.replace = spy_fchown, spy_replace
    try:
        panel.atomic_write(target, "x", mode=0o600, uid=1000)
    finally:
        os.fchown, os.replace = real_fchown, real_replace
    kinds = [c[0] for c in calls]
    assert kinds.index("fchown") < kinds.index("replace")
    assert calls[0][1] is True            # fd 是整数（作用在 fd 上）
    assert open(target, encoding="utf-8").read() == "x"


# ---------------------------------------------------------------- V4-A1

def test_pwd_policy_error_unified(panel_env):
    import panel

    assert panel.pwd_policy_error("123456789")   # 还是默认口令
    assert panel.pwd_policy_error("short")       # 少于 8 位
    assert panel.pwd_policy_error("a" * 65)      # 超过 64 位
    assert panel.pwd_policy_error("ok\nbad")     # 含换行
    assert panel.pwd_policy_error("Passw0rd!") == ""


def test_config_api_rejects_short_password(panel_env):
    """通用 /api/config 不能把口令改成 1 位（审计 V4-A1）。"""
    import json

    import panel
    from test_bugfix_regression import _http, _login, _serve, _set_pwd

    _set_pwd("Passw0rdA")
    srv, base = _serve(panel.Handler)
    try:
        cookie = _login(base, "Passw0rdA")
        code, body, _h = _http("POST", base + "/api/config", {"panel_pwd": "B"},
                               cookie=cookie)
        assert code == 400, body
        assert "修改面板密码" in json.loads(body)["error"]
        # 专用改密接口同样不能把口令改成 1 位
        code, body, _h = _http("POST", base + "/api/panel/change-password",
                               {"old": "Passw0rdA", "new": "B"}, cookie=cookie)
        assert code == 400, body
        assert "至少" in json.loads(body)["error"]
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- files TLS

def test_files_backend_never_falls_back_to_unverified_tls():
    """应用中心会话不允许退回「不验证书」（TLS 固定失败即关闭）。"""
    src = open(os.path.join(ROOT, "app", "www", "files", "server.py"),
               encoding="utf-8").read()
    assert "ssl._create_unverified_context" not in src
    assert "kind=\"tls\"" in src

# ---------------------------------------------------------------- helper 日志

@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_helper_log_does_not_follow_symlink(tmp_path, monkeypatch):
    """root 写日志不跟随链接：日志被换成链接时宁可丢这条日志。"""
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("fn_privd_sec",
                              os.path.join(ROOT, "app", "privileged", "fntv"))
    mod = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("fn_privd_sec", loader))
    loader.exec_module(mod)
    log_path = tmp_path / "logs" / "privileged.log"
    monkeypatch.setattr(mod, "LOG_PATH", str(log_path))
    mod.log("hello")
    assert "hello" in log_path.read_text(encoding="utf-8")
    target = tmp_path / "victim"
    target.write_text("keep", encoding="utf-8")
    log_path.unlink()
    log_path.symlink_to(target)
    mod.log("evil")
    assert target.read_text(encoding="utf-8") == "keep"


def test_runtime_ownership_walk_keeps_helper_log_dir_root():
    """收尾的属主修复不能把 helper 日志目录交给包用户（真机 2.7.95 首装复现）。

    这一轮 walk 覆盖整个 /var/lib/fnos-tv，只跳过 shared；logs/ 必须一起跳过，
    并在函数末尾再钉一次 root:root，否则面板能换链把 root 日志写到任意文件。
    """
    src = open(os.path.join(ROOT, "app", "server", "panel_install.py"),
               encoding="utf-8").read()
    start = src.index("def fix_runtime_ownership(")
    end = src.index("\ndef ", start + 10)
    body = src[start:end]
    assert 'priv_log_dir = "/var/lib/fnos-tv/logs"' in body
    assert "keep_root = (shared_dir, priv_log_dir)" in body
    assert "_P.os.chown(priv_log_dir, 0, 0)" in body
