"""相册设置独立于影视 / 音乐TV，且只允许连接本机 NAS（2.7.269/2.7.270）。

用户规格：
- 面板顶部标签改为「影视 / 相册 / 音乐TV」，页内新增独立「相册」卡片，
  只保留账号 / 密码，不和影视TV / 音乐TV 共用账号；
  影视TV、音乐TV 各自登录，相册账号只写相册自己的凭据；
- 相册没有服务器地址输入，固定只连本机 NAS：相册后端解析 base 时只接受
  回环或本机网卡地址，远程内网主机 / 公网域名一律忽略并回落到本机探测。
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import album_client as ac  # noqa: E402


HTML_PATH = os.path.join(ROOT, "app", "server", "panel_static.py")


def _html():
    with open(HTML_PATH, encoding="utf-8") as fh:
        return fh.read()


def _card(html, heading):
    start = html.index("<h2>%s</h2>" % heading)
    start = html.rfind("<div class=\"card\"", 0, start)
    end = html.index("<div class=\"card\"", start + 10)
    return html[start:end]


def test_album_card_is_in_media_tab_and_only_has_credentials():
    html = _html()
    album = _card(html, "相册")
    assert 'data-tab="media"' in album.split(">", 1)[0]
    assert 'id="nasUser"' in album and 'id="nasPass"' in album
    assert 'id="btnNasSave"' in album
    assert "仅本地" in album
    assert "服务器地址" not in album and "Server" not in album
    # 相册卡片只有账号、密码两种输入，不再额外要求地址
    inputs = re.findall(r"<input[^>]*>", album)
    assert len(inputs) == 2
    assert 'type="text"' in inputs[0] and 'type="password"' in inputs[1]


def test_nas_credentials_removed_from_basic_install_card():
    html = _html()
    install = html[html.index("<h2>安装配置</h2>"):html.index("<h2>修改面板密码</h2>")]
    assert 'id="nasUser"' not in install
    assert 'id="nasPass"' not in install
    assert "NAS 账号" not in install
    # 基础「保存配置」不再顺带提交 NAS 凭据，避免误覆盖相册设置
    collect = re.search(r"function collect\(\)\{return \{.*?\};", html, re.S).group(0)
    assert "nas_user" not in collect and "nas_pass" not in collect


def test_album_save_posts_credentials_and_warning_is_album_only():
    html = _html()
    assert '<button class="tab" data-tab="media">影视 / 相册 / 音乐TV</button>' in html
    assert "影视 / 音乐TV" not in html
    assert "post('/api/config',{\n    nas_user:" in html
    assert "nas_pass:" in html
    assert "尚未保存相册账号密码：相册无法自动登录。" in html
    assert "仅相册使用" in html
    assert "所有应用共用" not in html
    assert "相册 / 影视 / 音乐 / 第三方应用" not in html
    assert "影视 / 音乐TV → 相册" not in html
    assert "安装配置 → NAS 账号" not in html


def test_valid_nas_url_accepts_only_local(monkeypatch):
    monkeypatch.setattr(ac, "_local_ipv4", lambda: ["192.168.5.25"])
    assert ac._valid_nas_url("https://192.168.5.25:5667")
    assert ac._valid_nas_url("http://127.0.0.1:5667")
    assert ac._valid_nas_url("http://[::1]:5667")
    assert not ac._valid_nas_url("https://192.168.5.99:5667")
    assert not ac._valid_nas_url("https://nas.example.com:5667")
    assert not ac._valid_nas_url("https://10.0.0.9:5667")
    assert not ac._valid_nas_url("ftp://127.0.0.1:5667")


class _Closable:
    def close(self):
        pass


def test_resolve_base_ignores_remote_env_and_file(monkeypatch, tmp_path):
    monkeypatch.setattr(ac, "_local_ipv4", lambda: ["192.168.5.25"])
    monkeypatch.setattr(ac.socket, "create_connection", lambda *a, **k: _Closable())
    url_file = tmp_path / "nas-url"
    url_file.write_text("https://192.168.5.99:5667", encoding="utf-8")
    monkeypatch.setattr(ac, "NAS_URL_FILE", str(url_file))
    monkeypatch.setenv("FNOS_NAS_URL", "https://10.0.0.9:5667")
    assert ac.resolve_base() == "https://192.168.5.25:5667"

    # 本机回环地址仍可采用
    url_file.write_text("http://127.0.0.1:5667", encoding="utf-8")
    assert ac.resolve_base() == "http://127.0.0.1:5667"


def test_album_client_rejects_remote_explicit_base(monkeypatch):
    monkeypatch.setattr(ac, "_local_ipv4", lambda: ["192.168.5.25"])
    monkeypatch.setattr(ac.socket, "create_connection", lambda *a, **k: _Closable())
    c = ac.AlbumClient(base="https://10.0.0.9:5667")
    assert c.base == "https://192.168.5.25:5667"
