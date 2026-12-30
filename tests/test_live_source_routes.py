import io
import pathlib
import sys
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "lib"))
sys.path.insert(0, str(ROOT / "app" / "www" / "tv"))
import server as live_server


def _query_url(proxy_url):
    parsed = urllib.parse.urlsplit(proxy_url)
    assert parsed.path == "/api/hls"
    return urllib.parse.parse_qs(parsed.query)["url"][0]


def _segment_query(proxy_url):
    parsed = urllib.parse.urlsplit(proxy_url)
    assert parsed.path == "/api/hls-segment.ts"
    return urllib.parse.parse_qs(parsed.query)["url"][0]


def test_configured_m3u_reuses_panel_result_within_ttl(monkeypatch):
    """HLS 清单与每个分片都会查源地址；TTL 内复用面板结果，不重复打面板。"""
    calls = []

    def fake_open(req, timeout=5):
        calls.append(req.full_url)
        body = b'{"m3u": "http://192.168.5.17:1905/"}'
        return io.BytesIO(body)

    monkeypatch.setattr(live_server, "_CONFIG_CACHE", {"at": 0.0, "url": ""})
    monkeypatch.setattr(live_server.urllib.request, "urlopen", fake_open)
    assert live_server.configured_m3u() == "http://192.168.5.17:1905/"
    assert live_server.configured_m3u() == "http://192.168.5.17:1905/"
    assert len(calls) == 1


def test_channels_keep_relay_and_proxy_urls_from_source(monkeypatch):
    """直播源下发的 /relay/ 与 /proxy/ 线路原样保留，只包一层本机清单规范化入口。"""
    m3u = "\n".join([
        '#EXTINF:-1 tvg-id="cctv5p" group-title="央视频",CCTV5+体育赛事',
        "http://nas:1905/relay/ysp-cctv5p.m3u8",
        '#EXTINF:-1 tvg-id="local" group-title="地方",本地台',
        "http://nas:1905/proxy/local.m3u8",
    ])
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://nas:1905/")
    monkeypatch.setattr(live_server, "fetch_text", lambda url, timeout=15: m3u)
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/channels"
    handler.headers = {}
    got = {}
    handler.send_json = lambda status, payload: got.update(status=status, payload=payload)
    handler.handle_channels()
    assert got["status"] == 200
    urls = [c["url"] for c in got["payload"]]
    assert [_query_url(u) for u in urls] == [
        "http://nas:1905/relay/ysp-cctv5p.m3u8",
        "http://nas:1905/proxy/local.m3u8",
    ]


def test_hls_root_relative_master_and_media_are_absolute(monkeypatch):
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    master = "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-STREAM-INF:BANDWIDTH=15000000\n/ysp-cast/cast/ysp-cctv1.m3u8\n"
    out = live_server.rewrite_hls_playlist(
        master, "http://192.168.5.17:1905/relay/ysp-cctv1.m3u8")
    lines = out.splitlines()
    assert _query_url(lines[3]) == "http://192.168.5.17:1905/ysp-cast/cast/ysp-cctv1.m3u8"

    media = (
        "#EXTM3U\n#EXT-X-TARGETDURATION:5\n"
        '#EXT-X-KEY:METHOD=AES-128,URI="/key.bin"\n'
        "#EXTINF:4.0,\n/ysp-cast/media/abc123\n"
    )
    out = live_server.rewrite_hls_playlist(
        media, "http://192.168.5.17:1905/ysp-cast/cast/ysp-cctv1.m3u8")
    assert 'URI="http://192.168.5.17:1905/key.bin"' in out
    seg_lines = [ln for ln in out.splitlines() if ln and not ln.startswith("#")]
    assert _segment_query(seg_lines[-1]) == "http://192.168.5.17:1905/ysp-cast/media/abc123"


def test_hls_endpoint_rejects_foreign_origin(monkeypatch):
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/hls?url=" + urllib.parse.quote("http://evil.example/x.m3u8", safe="")
    handler.headers = {}
    got = {}
    handler.send_json = lambda status, payload: got.update(status=status, payload=payload)
    handler.handle_hls()
    assert got["status"] == 403


def test_hls_endpoint_returns_rewritten_playlist(monkeypatch):
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    target = "http://192.168.5.17:1905/ysp-cast/cast/ysp-cctv1.m3u8"
    monkeypatch.setattr(
        live_server, "fetch_text_and_url",
        lambda url, timeout=15: (
            "#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:4.0,\n/ysp-cast/media/abc123\n",
            url,
        ),
    )
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/hls?url=" + urllib.parse.quote(target, safe="")
    handler.headers = {}
    handler.wfile = io.BytesIO()
    sent = {}
    handler.send_response = lambda code: sent.update(status=code)
    handler.send_header = lambda k, v: None
    handler.end_headers = lambda: None
    handler.send_json = lambda status, payload: sent.update(status=status, payload=payload)
    handler.handle_hls()
    assert sent["status"] == 200
    body = handler.wfile.getvalue().decode()
    seg_lines = [ln for ln in body.splitlines() if ln and not ln.startswith("#")]
    assert _segment_query(seg_lines[-1]) == "http://192.168.5.17:1905/ysp-cast/media/abc123"


def test_hls_endpoint_maps_upstream_cdn_error_to_503(monkeypatch):
    """上游 CDN/频道源失败以 200+文本返回时，代理应映射为 503 供播放器提示。"""
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    target = "http://192.168.5.17:1905/relay/ysp-cctv1.m3u8"
    monkeypatch.setattr(
        live_server, "fetch_text_and_url",
        lambda url, timeout=15: ("CCTV1链接请求失败：主、备用 CDN 均不可用", url),
    )
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/hls?url=" + urllib.parse.quote(target, safe="")
    handler.headers = {}
    got = {}
    handler.send_json = lambda status, payload: got.update(status=status, payload=payload)
    handler.handle_hls()
    assert got["status"] == 503
    assert "CDN" in got["payload"]["error"]


def test_hls_endpoint_maps_anti_probe_429(monkeypatch):
    """央视频短时间内请求 6 个不同频道后暂停解析，应透传 429 而不是笼统 502。"""
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    target = "http://192.168.5.17:1905/relay/ysp-cctv7.m3u8"
    text = ("央视频：短时间内连续请求了 6 个不同频道，疑似播放器批量探测，"
            "已暂停解析；停止探测约 5 秒后自动恢复")
    monkeypatch.setattr(
        live_server, "fetch_text_and_url",
        lambda url, timeout=15: (text, url),
    )
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/hls?url=" + urllib.parse.quote(target, safe="")
    handler.headers = {}
    got = {}
    handler.send_json = lambda status, payload: got.update(status=status, payload=payload)
    handler.handle_hls()
    assert got["status"] == 429
    assert "连续请求" in got["payload"]["error"]


def test_hls_endpoint_maps_unknown_non_playlist_to_502(monkeypatch):
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    target = "http://192.168.5.17:1905/relay/ysp-cctv1.m3u8"
    monkeypatch.setattr(
        live_server, "fetch_text_and_url",
        lambda url, timeout=15: ("<html>oops</html>", url),
    )
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/hls?url=" + urllib.parse.quote(target, safe="")
    handler.headers = {}
    got = {}
    handler.send_json = lambda status, payload: got.update(status=status, payload=payload)
    handler.handle_hls()
    assert got["status"] == 502


def test_hls_segment_proxy_streams_same_origin(monkeypatch):
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    target = "http://192.168.5.17:1905/ysp-cast/media/abc123"

    class Resp:
        status = 200
        headers = {"Content-Type": "video/mp2t", "Content-Length": "6"}
        def __init__(self):
            self.chunks = [b"abc", b"def"]
        def read(self, n):
            return self.chunks.pop(0) if self.chunks else b""
        def close(self):
            pass

    class Opener:
        def open(self, req, timeout=15):
            assert req.full_url == target
            return Resp()

    monkeypatch.setattr(live_server.urllib.request, "build_opener",
                        lambda *a, **k: Opener())
    handler = object.__new__(live_server.TVHandler)
    handler.path = "/api/hls-segment.ts?url=" + urllib.parse.quote(target, safe="")
    handler.headers = {}
    handler.wfile = io.BytesIO()
    sent = {}
    handler.send_response = lambda code: sent.update(status=code)
    handler.send_header = lambda k, v: sent.setdefault("headers", {}).update({k: v})
    handler.end_headers = lambda: None
    handler.send_json = lambda status, payload: sent.update(status=status, payload=payload)
    handler.handle_hls_segment()
    assert sent["status"] == 200
    assert sent["headers"]["Content-Type"] == "video/mp2t"
    assert sent["headers"]["Content-Length"] == "6"
    assert handler.wfile.getvalue() == b"abcdef"


def test_hls_segment_proxy_rejects_foreign_and_playlist(monkeypatch):
    monkeypatch.setattr(live_server, "configured_m3u", lambda: "http://192.168.5.17:1905")
    for target, expected in [
        ("http://evil.example/seg", 403),
        ("http://192.168.5.17:1905/ysp-cast/cast/x.m3u8", 403),
    ]:
        handler = object.__new__(live_server.TVHandler)
        handler.path = "/api/hls-segment.ts?url=" + urllib.parse.quote(target, safe="")
        handler.headers = {}
        got = {}
        handler.send_json = lambda status, payload, got=got: got.update(status=status, payload=payload)
        handler.handle_hls_segment()
        assert got["status"] == expected
