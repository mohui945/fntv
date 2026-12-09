"""影视TV 登录请求必须符合 trim.media v2 的真实形状。

真机 2026-11-24 1.9.69 首次升级暴露：只发 {username,password} 会返回
Invalid Params；前端发的是 {username, password: sha256(password), app_name}。
"""
import hashlib
import importlib.util
from pathlib import Path

API = Path(__file__).resolve().parents[3] / "app" / "native" / "media-tv" / "core" / "api.py"


def _api():
    spec = importlib.util.spec_from_file_location("media_api_test", API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_login_first_attempt_is_v2_sha256_with_app_name(monkeypatch):
    api = _api()
    seen = []

    def fake_post(path, body, **kw):
        seen.append((path, dict(body)))
        if len(seen) == 1:
            return {"token": "tok"}
        raise api.FsApiError(-15, "Password Incorrect", path)

    monkeypatch.setattr(api.FsApi, "post", lambda self, path, body, **kw: fake_post(path, body, **kw))
    client = api.FsApi("http://127.0.0.1:8005")
    assert client.login("u", "p") == "tok"
    path, body = seen[0]
    assert path == "/v/api/v2/user/loginByPassword"
    assert body["username"] == "u"
    assert body["password"] == hashlib.sha256(b"p").hexdigest()
    assert body["app_name"] == "trimemedia-web"
    assert client.token == "tok"


def test_config_save_is_0600(tmp_path):
    cfg = _api()
    # 这个测试只关心持久化权限；直接构造 Config 需要 config_mod。
    import importlib.util as iu
    cfg_path = API.parent / "config.py"
    spec = iu.spec_from_file_location("media_cfg_test", cfg_path)
    mod = iu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c = mod.Config(str(tmp_path / "config.json"))
    c.set("token", "secret-token")
    assert (tmp_path / "config.json").stat().st_mode & 0o077 == 0
