"""已配对手机按 IP 记住：下次扫描照旧给 token，不必再去电视上开窗口。

真机反馈（2026-12-09）：「局域网连过一次，下次还得扫描点一下」。
"""
import importlib.util
import json
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "app", "server", "tv_remote_agent.py")


def _agent():
    spec = importlib.util.spec_from_file_location("tv_remote_agent_t", AGENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_remember_and_load(monkeypatch):
    a = _agent()
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ips.json")
    monkeypatch.setattr(a, "PAIRED_IPS_FILE", path)
    assert a._paired_ips() == set()
    a._remember_paired_ip("192.168.5.7")
    assert a._paired_ips() == {"192.168.5.7"}
    a._remember_paired_ip("192.168.5.7")          # 重复不报错，只更新时间戳
    a._remember_paired_ip("192.168.5.9")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    # FNTV-06：格式带时间戳（原来只有 IP，永远不过期）
    assert [e["ip"] for e in data] == ["192.168.5.7", "192.168.5.9"]
    assert all(isinstance(e["at"], float) for e in data)
    assert (os.stat(path).st_mode & 0o777) == 0o600


def test_legacy_string_list_still_reads(monkeypatch):
    """老版本落盘的是纯字符串数组，升级后不能读不出来。"""
    a = _agent()
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ips.json")
    monkeypatch.setattr(a, "PAIRED_IPS_FILE", path)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(["127.0.0.1", "192.168.5.7"], fh)
    assert a._paired_ips() == {"127.0.0.1", "192.168.5.7"}


def test_expired_pairing_drops(monkeypatch):
    """超过 PAIRED_TTL 的记忆失效：长期不用的手机要重新在电视上点一下。"""
    a = _agent()
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ips.json")
    monkeypatch.setattr(a, "PAIRED_IPS_FILE", path)
    import time as _t
    old = _t.time() - a.PAIRED_TTL - 10
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([{"ip": "192.168.5.7", "at": old},
                   {"ip": "192.168.5.9", "at": _t.time()}], fh)
    assert a._paired_ips() == {"192.168.5.9"}


def test_discovery_whitelists_source_not_local_iface():
    """FNTV-06 的核心回归：白名单比对的必须是来源 IP。

    以前的写法把 probe.getsockname()（本机出口地址）拿去比对和落盘，
    等于一台手机配对后同网段谁来问都能拿 token。这里直接在源码里钉住
    这个不变量：discovery 里落盘的、比对的都是 addr[0]。
    """
    with open(AGENT, encoding="utf-8") as fh:
        src = fh.read()
    assert "paired = src in _paired_ips()" in src
    assert "_remember_paired_ip(src)" in src
    assert '"pair": pair_open or paired' in src
    assert "open_ = _pair_window_left() > 0 or src in _paired_ips()" not in src
