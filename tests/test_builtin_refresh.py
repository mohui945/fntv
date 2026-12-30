#!/usr/bin/env python3
# coding: utf-8
"""内置入口定义对齐回归：形态升级后老清单的旧 URL 必须刷新。

背景（1.11.0）：文件管理从网页站 {nas}/ 切到本地后端 127.0.0.1:8768，
老版本清单里留存的还是旧 URL；同步如果只增不刷，桌面点文件管理仍打开
旧网页站。内置/自建条目是本应用自己发的固定形态，定义要跟代码对齐；
用户手动添加的第三方条目不在内置表内，原样保留；home 成员这里不动。
"""

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="builtin-refresh-panel-")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel


def test_refresh_updates_builtin_url():
    panel = _load_panel()
    apps = [
        {"name": "影视TV", "url": "http://127.0.0.1:8765/", "icon": "media.png"},
        {"name": "WorkBuddy", "url": "http://{nashost}:28471/${wizard_path}",
         "icon": "app_5db07861cb.png"},
    ]
    changed = panel.refresh_builtin_entries(apps)
    assert changed == 1
    tv = next(a for a in apps if a["name"] == "影视TV")
    assert tv["type"] == "native" and tv.get("cmd") and "url" not in tv
    # 第三方条目原样保留
    buddy = next(a for a in apps if a["name"] == "WorkBuddy")
    assert buddy["url"] == "http://{nashost}:28471/${wizard_path}"


def test_refresh_aligns_native_type_and_cmd():
    panel = _load_panel()
    apps = [{"name": "影视TV", "url": "http://127.0.0.1:8765/", "icon": "media.png"}]
    panel.refresh_builtin_entries(apps)
    tv = apps[0]
    assert tv.get("type") == "native"
    assert tv.get("cmd")
    assert "url" not in tv


def test_refresh_no_op_when_aligned():
    panel = _load_panel()
    builtin = next(b for b in panel.BUILTIN_TV_APPS if b["name"] == "影视TV")
    apps = [dict(builtin)]
    assert panel.refresh_builtin_entries(apps) == 0
