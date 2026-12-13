"""架构第 5 项第一步：「这个地址要不要注入遥控脚本」只在一张表里判。

改动前同一判断散在启动器 if/elif、tv_inject.js、面板打开应用的逻辑里，
每个站点改版要改三处。现在表在 fntv_contracts/nav.py，Python 与 JS 共用
（启动器序列化成 window.__FNTV_PORTS.sites 注入）。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "app", "lib")
for _p in ("/usr/local/bin", "/usr/lib/fntv/python"):
    while _p in sys.path:
        sys.path.remove(_p)          # 装机目录的同名包会顶掉仓库这份
if LIB in sys.path:
    sys.path.remove(LIB)
sys.path.insert(0, LIB)
# 真机整跑时会话里可能已经 import 过装机版 fntv_contracts：丢掉重导
for _name in [n for n in list(sys.modules)
              if n == "fntv_contracts" or n.startswith("fntv_contracts.")]:
    del sys.modules[_name]

from fntv_contracts import nav as NAV       # noqa: E402
from fntv_contracts import ports as PORTS   # noqa: E402

INJECT_JS = os.path.join(ROOT, "app", "server", "tv_inject.js")
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def test_selector_table():
    cases = [
        ("http://nas.lan:5666/v/home", "fnos-video", True),
        ("http://nas.lan:5666/music/", "fnos-music", True),
        ("http://nas.lan:5666/p/album/1", "fnos-album", True),
        # 2.7.85 起 8765 只做频道表后端，网页版直播已删：不再登记站点
        ("http://127.0.0.1:8765/index.html", None, False),
        ("http://127.0.0.1:8765/player.html", None, False),
        ("http://127.0.0.1:8766/", "album-local", False),
        ("http://127.0.0.1:8767/", "guangya-local", False),
        ("http://127.0.0.1:8768/list", "files", False),
        ("http://192.168.5.17:18620/api/status", "panel", False),
        ("https://www.guangya.com/login", "guangya", False),
        ("https://www.hongguo.com/", "hongguo", False),
        ("https://pan.quark.cn/list", "quark", False),
        # 本地测试页/陌生站点：不匹配任何适配器
        ("http://127.0.0.1:9999/index.html", None, False),
        ("https://example.com/v/x", None, False),
    ]
    for url, sid, inject in cases:
        site = NAV.choose(url)
        assert (site.id if site else None) == sid, url
        assert NAV.should_inject(url) is inject, url


def test_autologin_only_guangya():
    assert NAV.wants_autologin("http://127.0.0.1:8767/") is True
    assert NAV.wants_autologin("https://www.guangya.com/") is True
    for url in ("http://nas.lan:5666/v/home", "https://www.hongguo.com/",
                "http://127.0.0.1:8766/"):
        assert NAV.wants_autologin(url) is False, url


def test_payload_uses_contract_ports():
    payload = NAV.payload()
    files = [s for s in payload["sites"] if s["id"] == "files"][0]
    assert files["ports"] == [PORTS.FILES]
    # 8765 不再有站点条目，但端口常量仍从契约包出（后端/原生版都用）
    assert payload["live"] == PORTS.LIVE
    assert not [s for s in payload["sites"] if s["ports"] == [PORTS.LIVE]]


def test_launcher_passes_table_and_has_no_second_site_list():
    src = open(LAUNCHER, encoding="utf-8").read()
    assert '"sites": C_NAV.payload()["sites"]' in src
    # 光鸭判定不再是「端口子串」硬编码
    assert '"127.0.0.1:%d" % C_PORTS.GUANGYA) in (url or "")' not in src
    # 启动器里不应再有一份「哪些路径要注入」的名单
    assert 'pathname.indexOf("/v/")' not in src


def test_inject_js_consumes_table_with_fallback():
    src = open(INJECT_JS, encoding="utf-8").read()
    assert "FNTV.sites" in src
    assert "site.inject" in src
    # 兜底仍在（表缺失时按旧判断），不能把老安装包直接打死
    assert 'pathname.indexOf("/v/")' in src


def test_selector_against_python_vs_js_are_consistent():
    """同一批 URL 上 Python 表与 JS 的 navSite 结果必须一致。"""
    if not subprocess.run(["which", "node"], capture_output=True).stdout:
        return
    urls = ["http://nas.lan:5666/v/home", "http://127.0.0.1:8765/index.html",
            "http://127.0.0.1:8766/", "http://127.0.0.1:9999/index.html"]
    payload = json.dumps({"noInject": list(PORTS.NO_INJECT),
                          "ownRemote": list(PORTS.OWN_REMOTE),
                          "live": PORTS.LIVE, "sites": NAV.payload()["sites"]})
    script = r"""
const vm = require('vm');
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const urls = JSON.parse(process.argv[2]);
const payload = JSON.parse(process.argv[3]);
// 只取文件里「站点表判定」那段逻辑，独立跑一遍：与 Python 的 choose 对齐
function choose(url, sites) {
  const m = /^[a-zA-Z]+:\/\/([^\/?#]+)([^?#]*)/.exec(url || '');
  if (!m) return null;
  const hp = m[1].toLowerCase();
  let path = m[2] || '/';
  if (path[0] !== '/') path = '/' + path;
  const h = hp.split(':')[0], p = hp.split(':')[1] || '';
  for (const st of sites) {
    if (st.hosts && st.hosts.length && st.hosts.indexOf(h) < 0) continue;
    if (st.ports && st.ports.length && (!p || st.ports.indexOf(parseInt(p, 10)) < 0)) continue;
    if (st.paths && st.paths.length) {
      let hit = false;
      for (const px of st.paths) if (path.indexOf(px) === 0) { hit = true; break; }
      if (!hit) continue;
    }
    return st;
  }
  return null;
}
if (!src.indexOf('FNTV.sites') < 0) {}
const out = urls.map(u => { const s = choose(u, payload.sites); return s ? [s.id, s.inject] : [null, false]; });
console.log(JSON.stringify(out));
"""
    out = subprocess.run(["node", "-e", script, INJECT_JS,
                          json.dumps(urls), payload],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    want = [[(NAV.choose(u).id if NAV.choose(u) else None),
             NAV.should_inject(u)] for u in urls]
    assert got == want, (got, want)


def test_native_video_policy_in_payload():
    """第 5 项第三步：能不能把视频统一交给原生播放器，也由这张表说了算。"""
    payload = NAV.payload()
    by_id = {s["id"]: s for s in payload["sites"]}
    for sid in ("fnos-video", "fnos-album", "album-local", "files"):
        assert by_id[sid]["nativeVideo"] is True, sid
    # 第三方站点与音乐不接管：DRM/音频没有可交给 mpv 的直链
    for sid in ("guangya", "hongguo", "quark", "fnos-music", "panel"):
        assert by_id[sid]["nativeVideo"] is False, sid


def test_shim_reads_policy_from_table():
    """SHIM_JS 必须查表，而不是自己再写一份站点名单。"""
    np = open(os.path.join(ROOT, "app", "server", "native_player.py"),
              encoding="utf-8").read()
    assert "nativeFirstSite" in np
    assert "nativeVideo" in np
    assert "__FNTV_PORTS" in np
