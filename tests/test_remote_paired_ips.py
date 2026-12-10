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
    a._remember_paired_ip("192.168.5.7")          # 重复不报错
    a._remember_paired_ip("192.168.5.9")
    with open(path, encoding="utf-8") as fh:
        assert json.load(fh) == ["192.168.5.7", "192.168.5.9"]
    assert (os.stat(path).st_mode & 0o777) == 0o600
