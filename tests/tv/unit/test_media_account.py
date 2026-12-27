# -*- coding: utf-8 -*-
"""影视TV 自建账号/服务器：地址规范化 + 页面入口接线。

真机默认只配了 ``http://127.0.0.1:8005``，用户要求电视上能自己加账号、
填局域网服务器；这里钉住地址输入和两个入口不再只是「开发中」。
"""
import importlib.util
import inspect
import sys
from pathlib import Path

import pytest

MEDIA = Path(__file__).resolve().parents[3] / "app" / "native" / "media-tv"

# 只按文件加载纯配置模块；不把 media-tv 的顶层 core 包写进 sys.modules。
_cfg_spec = importlib.util.spec_from_file_location(
    "media_tv_config_under_test", MEDIA / "core" / "config.py")
_cfg_mod = importlib.util.module_from_spec(_cfg_spec)
_cfg_spec.loader.exec_module(_cfg_mod)
normalize_server = _cfg_mod.normalize_server
validate_server = _cfg_mod.validate_server


@pytest.fixture(scope="module", autouse=True)
def _media_tv_path():
    """页面测试需要 media-tv 的顶层 core/ui 包；限定在本模块执行期，用完清理。"""
    before_modules = set(sys.modules)
    before_path = list(sys.path)
    sys.path.insert(0, str(MEDIA))
    try:
        yield
    finally:
        sys.path[:] = before_path
        for name in list(sys.modules):
            if name in before_modules:
                continue
            if name in ("core", "ui", "player") or name.startswith(
                    ("core.", "ui.", "player.")):
                del sys.modules[name]


@pytest.mark.parametrize("raw,expected", [
    ("192.168.1.20", "http://192.168.1.20:5666"),
    ("192.168.1.20/", "http://192.168.1.20:5666"),
    ("http://192.168.1.20", "http://192.168.1.20:5666"),
    ("192.168.1.20:8005", "http://192.168.1.20:8005"),
    ("http://192.168.1.20:8005/", "http://192.168.1.20:8005"),
    (" http://192.168.1.20:8005/v ", "http://192.168.1.20:8005"),
    ("https://media.example.com", "https://media.example.com"),
])
def test_normalize_server(raw, expected):
    assert normalize_server(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "http://", "ftp://host"])
def test_validate_server_rejects_bad(raw):
    with pytest.raises(ValueError):
        validate_server(raw)


def test_account_page_has_real_add_flows():
    import ui.pages.account as A

    assert "def _start_add_user" in inspect.getsource(A.AccountPage)
    assert "def _start_add_server" in inspect.getsource(A.AccountPage)
    # 「添加服务器」不再停在提示文案
    src = inspect.getsource(A.ServerSwitch.handle_key)
    assert "开发中" not in src
    assert "_start_add_server" in src


def test_text_entry_has_symbol_page_for_hosts():
    import ui.pages.account as A

    assert ":" in A.TextEntry.PAGE_SYMBOL[1]
    assert "." in A.TextEntry.PAGE_SYMBOL[1]
    assert "/" in A.TextEntry.PAGE_SYMBOL[2]
