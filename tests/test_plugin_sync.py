"""插件宿主对齐（sync）的三条规矩。

面板升级插件只改 plugins.json 里的 dir+version，id 不变。宿主如果只按 id
判断「已在跑」，桌面就会一直跑旧进程——磁贴停在旧数据上，用户以为插件坏了。
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_plugin_host", os.path.join(SRC, "fnos_tv_plugin_host.py"))
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)


class _FakeWorker(object):
    def __init__(self, entry):
        self.entry = entry
        self.pid = entry["id"]
        self.plugin_version = entry["version"]
        self.stopped = 0
        self.started = 0

    def stop(self):
        self.stopped += 1

    def start(self):
        self.started += 1

    def set_visible(self, _visible):
        pass


def _host(monkeypatch):
    h = H.PluginHost()
    h._visible = True
    made = []

    def _add(entry):
        w = _FakeWorker(entry)
        h.workers[entry["id"]] = w
        made.append(w)
        return w

    monkeypatch.setattr(h, "add", _add)
    return h, made


def test_sync_same_version_keeps_process(monkeypatch):
    h, made = _host(monkeypatch)
    h.sync([{"id": "weather", "version": "1.1.2"}])
    assert len(made) == 1
    h.sync([{"id": "weather", "version": "1.1.2"}])
    assert len(made) == 1                      # 没换版本就别动它
    assert made[0].stopped == 0


def test_sync_new_version_restarts_worker(monkeypatch):
    h, made = _host(monkeypatch)
    h.sync([{"id": "weather", "version": "1.1.2"}])
    old = made[0]
    h.sync([{"id": "weather", "version": "1.2.0"}])
    assert old.stopped == 1                    # 旧进程必须停
    assert len(made) == 2
    assert h.workers["weather"].plugin_version == "1.2.0"


def test_sync_removed_plugin_is_stopped(monkeypatch):
    h, made = _host(monkeypatch)
    h.sync([{"id": "weather", "version": "1.1.2"}])
    h.sync([])
    assert made[0].stopped == 1
    assert "weather" not in h.workers
