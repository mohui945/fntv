"""应用清单去重契约：多个原生应用必须能共存。"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app" / "server"))


def tvmod():
    import panel
    return panel


def _dedupe(apps, mod):
    seen, out = set(), []
    for a in apps:
        if not isinstance(a, dict) or not mod.tv_entry_available(a):
            continue
        key = mod.tv_app_key(a)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out


def test_two_native_apps_both_survive():
    mod = tvmod()
    apps = [
        {"name": "红果TV", "type": "native", "cmd": "/usr/local/bin/a"},
        {"name": "音乐原生", "type": "native", "cmd": "/usr/local/bin/b"},
    ]
    out = _dedupe(apps, mod)
    assert [a["name"] for a in out] == ["红果TV", "音乐原生"]


def test_duplicate_url_still_deduped():
    mod = tvmod()
    apps = [
        {"name": "影视", "url": "{nas}/v/"},
        {"name": "影视2", "url": "{nas}/v"},
    ]
    out = _dedupe(apps, mod)
    assert len(out) == 1 and out[0]["name"] == "影视"


def test_same_native_name_deduped():
    mod = tvmod()
    apps = [
        {"name": "红果TV", "type": "native", "cmd": "/usr/local/bin/a"},
        {"name": "红果TV", "type": "native", "cmd": "/usr/local/bin/b"},
    ]
    assert len(_dedupe(apps, mod)) == 1
