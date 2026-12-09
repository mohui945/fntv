# -*- coding: utf-8 -*-
"""影视TV 自建账号/服务器：地址规范化 + 页面入口接线。

真机默认只配了 ``http://127.0.0.1:8005``，用户要求电视上能自己加账号、
填局域网服务器；这里钉住地址输入和两个入口不再只是「开发中」。
"""
import inspect
import sys
from pathlib import Path

import pytest

MEDIA = Path(__file__).resolve().parents[3] / "app" / "native" / "media-tv"
sys.path.insert(0, str(MEDIA))

from core.config import normalize_server, validate_server


@pytest.mark.parametrize("raw,expected", [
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
