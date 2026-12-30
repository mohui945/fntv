"""插件 suspend/resume：首页切走超过 60 秒后，定时器必须能恢复。

回归背景：宿主隐藏首页 60 秒后发 suspend，旧 SDK 直接 set(_stop) 把
every() 线程永久停掉；宿主回来时只清了自己的 suspended 标志、不发 resume，
于是仪表盘/天气的定时采样直到进程被回收前都不再更新。
"""
import importlib.util
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fntv_plugin_resume", os.path.join(SRC, "fntv_plugin.py"))
SDK = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SDK)

_spec2 = importlib.util.spec_from_file_location(
    "fnos_tv_plugin_host_resume", os.path.join(SRC, "fnos_tv_plugin_host.py"))
H = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(H)


def _wait(pred, timeout=1.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_sdk_suspend_pauses_and_resume_restarts_timers():
    p = SDK.Plugin("demo")
    count = {"n": 0}

    def tick(_ctx):
        count["n"] += 1

    p._timers.append((0.03, tick))
    p._start_timers()
    try:
        assert _wait(lambda: count["n"] >= 2), "定时器没有启动"
        p.suspend()
        assert not p._stop.is_set(), "suspend 不应终止插件进程"
        time.sleep(0.12)
        frozen = count["n"]
        time.sleep(0.25)
        assert count["n"] == frozen, "suspend 期间定时器仍在跑"
        p.resume()
        assert _wait(lambda: count["n"] > frozen), "resume 后定时器没有恢复"
    finally:
        p._stop.set()
        for th in p._threads:
            th.join(timeout=0.5)


def test_host_sends_suspend_then_resume(monkeypatch):
    monkeypatch.setattr(H, "SUSPEND_AFTER", 0.05)
    monkeypatch.setattr(H, "KILL_AFTER", 5.0)

    class _Proc(object):
        def poll(self):
            return None

    class _Worker(H.PluginWorker):
        def __init__(self):
            super().__init__({"id": "demo", "version": "1", "manifest": {}})
            self.calls = []

        def _spawn(self):
            self._proc = _Proc()
            return True

        def _hello(self):
            return True

        def _render(self, reason="timer"):
            return None

        def _call(self, method, params=None, timeout=H.RENDER_TIMEOUT):
            self.calls.append(method)
            return {"id": "x", "result": {"ok": True}}

        def _shutdown(self):
            return None

        def _kill(self):
            self._proc = None

    w = _Worker()
    w.set_visible(False)
    w.start()
    try:
        assert _wait(lambda: "suspend" in w.calls), "隐藏后没有发 suspend"
        w.set_visible(True)
        assert _wait(lambda: "resume" in w.calls), "回到首页后没有发 resume"
        assert w.calls.count("suspend") == 1
        assert w.calls.count("resume") == 1
    finally:
        w._cmd.put(("stop", {}))
        w._thread.join(timeout=1.0)
