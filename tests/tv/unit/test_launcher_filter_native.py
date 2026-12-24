"""启动器 filter_available：多个原生入口必须都能过（都按名字去重）。"""


def test_multiple_native_entries_survive_filter(tvmod):
    apps = [
        {"name": "红果TV", "type": "native", "cmd": "/usr/local/bin/a"},
        {"name": "音乐原生", "type": "native", "cmd": "/usr/local/bin/b"},
        {"name": "影视", "url": "{nas}/v/"},
    ]
    out = tvmod.filter_available(apps)
    assert [a["name"] for a in out] == ["红果TV", "音乐原生", "影视"]


def test_duplicate_web_url_deduped(tvmod):
    apps = [
        {"name": "面板", "url": "http://127.0.0.1:18620/"},
        {"name": "面板2", "url": "http://127.0.0.1:18620"},
    ]
    out = tvmod.filter_available(apps)
    assert len(out) == 1


def test_same_native_name_deduped(tvmod):
    apps = [
        {"name": "红果TV", "type": "native", "cmd": "/usr/local/bin/a"},
        {"name": "红果TV", "type": "native", "cmd": "/usr/local/bin/b"},
    ]
    assert len(tvmod.filter_available(apps)) == 1


def test_duplicate_url_keeps_icon_from_later_entry(tvmod):
    """同一 URL 被扫成两条时，后一条的图标不能丢。

    面板自动扫描会把同一个地址写成两条：先一条无图标，后一条带图标；
    旧实现只留第一条，桌面上就变成红底首字占位符。
    """
    apps = [
        {"name": "示例 CLI", "url": "{nas}/app/demo/"},
        {"name": "示例 CLI 正式版", "url": "{nas}/app/demo/",
         "icon": "app_3db2641bb9.png"},
    ]
    out = tvmod.filter_available(apps)
    assert len(out) == 1
    assert out[0]["name"] == "示例 CLI"      # 先出现的名字保留
    assert out[0]["icon"] == "app_3db2641bb9.png"


def test_existing_icon_wins_over_later_icon(tvmod):
    apps = [
        {"name": "A", "url": "http://x/a", "icon": "a.png"},
        {"name": "B", "url": "http://x/a", "icon": "b.png"},
    ]
    out = tvmod.filter_available(apps)
    assert len(out) == 1 and out[0]["icon"] == "a.png"
