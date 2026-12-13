"""插件宿主的三个资源缺口（审计 FNTV-13 / 14 / 15，2026-12-11）。

插件是第三方 Python 代码，文档里明写"不沙箱"。所以宿主的每条入向消息、每份
磁贴数据都要当成不可信输入：

1. FNTV-13：_inbox 只收"宿主发出去、正在等回复"的 id，别的 id 和超长行都丢掉，
   否则插件自增 id 刷 stdout 就能把宿主内存顶到 OOM；
2. FNTV-14：payload 先量体积（256KB），高频 push 按 1 秒合并，落盘也合并——
   否则 every(1) 里 push 一个大对象就是每秒几十 MB 的写盘 + UI 重绘；
3. FNTV-15：插件上传/装卸是"让桌面执行任意代码"，必须和装 fpk 同级受保护。
"""
import importlib.util
import io
import json
import os
import panel_source
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(SRC, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


H = _load("fnos_tv_plugin_host", "fnos_tv_plugin_host.py")
SDK = _load("fntv_plugin", "fntv_plugin.py")


def _worker(cache_dir=""):
    w = H.PluginWorker({"id": "probe", "version": "1.0.0",
                        "manifest": {"name": "probe", "tile": {}}},
                       cache_dir=cache_dir)
    return w


def _feed(w, *lines):
    """把若干行喂给 reader，模拟插件往 stdout 写。"""
    blob = b"".join(
        (ln if isinstance(ln, bytes) else json.dumps(ln).encode()) + b"\n"
        for ln in lines)
    w._read_loop(types.SimpleNamespace(stdout=io.BytesIO(blob)))


# ---------------------------------------------------------------- FNTV-13

def test_unsolicited_ids_are_dropped():
    """插件自己发 {"id":1..N} 不能堆进 _inbox（真机复现过 20 万条）。"""
    w = _worker()
    _feed(w, *[{"id": i, "result": {"ok": True}} for i in range(1, 501)])
    assert "__eof__" in w._inbox               # reader 走完确实到了 EOF
    assert len([k for k in w._inbox if k != "__eof__"]) == 0
    assert w._dropped == 500


def test_real_response_is_accepted():
    """宿主真正在等的那条必须收下，否则所有调用都会超时。"""
    w = _worker()
    w._pending.add("7")
    _feed(w, {"id": 7, "result": {"ok": True}})
    assert w._inbox.get("7") == {"id": 7, "result": {"ok": True}}
    assert w._dropped == 0


def test_notification_with_stray_id_is_still_a_notification():
    """有的插件把通知也顺手带上 id——那还是通知，不能被当成响应占位。"""
    w = _worker()
    _feed(w, {"id": 99, "method": "tile.update",
              "params": {"payload": {"blocks": []}}})
    assert "99" not in w._inbox
    assert isinstance(w.payload, dict) and "blocks" in w.payload


def test_inbox_is_capped():
    """就算真有一堆在途 id（理论上不会），_inbox 也有硬顶。"""
    w = _worker()
    w._pending.update(str(i) for i in range(1, H.MAX_INBOX + 60))
    _feed(w, *[{"id": i, "result": {}} for i in
               range(1, H.MAX_INBOX + 60)])
    assert len([k for k in w._inbox if k != "__eof__"]) <= H.MAX_INBOX


def test_wait_timeout_cleans_inbox_and_pending():
    """超时放弃的 id 不能留在字典里（迟到件同样清掉）。"""
    w = _worker()
    w._inbox["3"] = {"id": 3, "result": {}}
    w._pending.add("3")
    assert w._wait("3", 0.05) == {"id": 3, "result": {}}
    assert "3" not in w._inbox and "3" not in w._pending

    w._pending.add("4")
    assert w._wait("4", 0.05) is None          # 超时
    assert "4" not in w._inbox and "4" not in w._pending


def test_overlong_line_is_dropped_but_next_line_survives():
    """超长行整条丢，且要把它抽干——半截 JSON 不能污染下一条。"""
    w = _worker()
    w._pending.add("1")
    huge = b"{" + b"x" * (H.MAX_LINE_BYTES + 1024)
    _feed(w, huge, {"id": 1, "result": {"ok": True}})
    assert w._dropped >= 1
    assert w._inbox.get("1") == {"id": 1, "result": {"ok": True}}


# ---------------------------------------------------------------- FNTV-14

def test_oversized_payload_is_rejected():
    w = _worker()
    big = {"blocks": [{"type": "text", "text": "x" * (H.MAX_PAYLOAD_BYTES + 512)}]}
    w._set_payload(big)
    assert w.version == 0 and w.payload == {}
    assert w._dropped == 1


def test_payload_is_size_checked_not_just_type():
    """空 dict 照旧能过，说明拦的确实是体积而不是"有 payload 就拒"。"""
    w = _worker()
    w._set_payload({"blocks": []})
    assert w.version == 1


def test_push_burst_is_coalesced_to_latest():
    """1 秒内的多次 push 只留最后一份（否则 UI 重绘与写盘都是 1:1）。"""
    w = _worker()
    seen = []
    w.on_update = lambda pid, kind, payload: seen.append(payload.get("n"))
    w._set_payload({"n": 1})
    w._set_payload({"n": 2})
    w._set_payload({"n": 3})
    assert w.version == 1 and seen == [1]
    assert w.payload["n"] == 1
    # 窗口过去后由 worker 循环补推，且是最新那份
    w._last_payload_at -= H.PAYLOAD_MIN_INTERVAL + 0.1
    w._flush_payload()
    assert seen == [1, 3] and w.payload["n"] == 3


def test_cache_write_is_coalesced(tmp_path):
    """落盘合并：两次 push 只写一次盘，收尾时把最后状态补上。"""
    w = _worker(str(tmp_path))
    w._set_payload({"n": 1})
    path = w._cache_path()
    assert json.load(open(path))["n"] == 1
    w._set_payload({"n": 2}, force=True)     # 绕过 payload 合并，专测落盘
    assert json.load(open(path))["n"] == 1   # 窗口内不写第二遍
    w._last_cache_at -= H.CACHE_MIN_INTERVAL + 0.1
    w._flush_cache()
    assert json.load(open(path))["n"] == 2


# ---------------------------------------------------------------- FNTV-15

def test_plugin_install_needs_local_when_no_password():
    panel = _load("panel", "panel.py")
    assert "/api/tv-plugins/upload" in panel.SECRET_PATHS
    # GET 列表是面板页面要用的，不能一起关掉；只有写入（POST）才收紧
    assert "/api/tv-plugins" in panel.SECRET_POST_PATHS
    assert "/api/tv-plugins" not in panel.SECRET_PATHS


# ---------------------------------------------------------------- SDK 侧

def test_sdk_push_over_limit_does_not_emit_huge_line(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    p = SDK.Plugin()
    p.push({"blocks": [{"type": "text", "text": "x" * (SDK.MAX_MESSAGE_BYTES + 64)}]})
    assert buf.getvalue() == ""               # 通知超限：一条都不发


def test_sdk_response_over_limit_reports_error(monkeypatch):
    """响应超限必须回一条 error，否则宿主只能等超时。"""
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    SDK._write({"id": 5, "result": {"x": "y" * (SDK.MAX_MESSAGE_BYTES + 64)}})
    out = json.loads(buf.getvalue().strip())
    assert out["id"] == 5 and out["error"]["code"] == "payload_too_large"
