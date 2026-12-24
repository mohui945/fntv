"""仪表盘插件（examples/sysmon.py）的三件不能破的事：

1. 清单能过：单文件、1×2、画布长宽比要和 1×2 的卡片形状对得上（画布是 5:12，
   卡片约 720×1020，差得太多块就会被拉扁）；
2. 三行指标都在：CPU / GPU / 内存 各有 label + value + bar，缺一行就不算仪表盘；
3. 取不到的数必须显示「—」而不是 0——把「读不到」画成「占用 0%」是在骗人。
"""
import importlib.util
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
PLUGIN = os.path.join(ROOT, "plugins", "examples", "sysmon.py")

sys.path.insert(0, SRC)

_spec = importlib.util.spec_from_file_location(
    "fnos_tv_plugin", os.path.join(SRC, "fnos_tv_plugin.py"))
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)


def _load():
    """执行插件模块，把 fntv_plugin 换成空壳——避免 import 期就 p.run() 卡住。"""
    import types

    stub = types.ModuleType("fntv_plugin")

    class _Plugin:
        def __init__(self, *a, **k):
            pass

        def tile(self, fn):
            return fn

        def on(self, action):
            def deco(fn):
                return fn
            return deco

        def every(self, seconds, fn):
            return fn

        def push(self, payload):
            return None

        def run(self):
            return None

    stub.Plugin = _Plugin
    saved = sys.modules.get("fntv_plugin")
    sys.modules["fntv_plugin"] = stub
    try:
        spec = importlib.util.spec_from_file_location("sysmon_plugin_mod", PLUGIN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if saved is None:
            sys.modules.pop("fntv_plugin", None)
        else:
            sys.modules["fntv_plugin"] = saved
    return mod


def test_manifest_is_single_file_and_one_by_two():
    with open(PLUGIN, encoding="utf-8") as fh:
        man, errs = P.manifest_from_source(fh.read())
    assert errs == []
    assert man["id"] == "sysmon"
    tile = man["tile"]
    assert tile["size"] == [1, 2]
    # 画布 5×15：横向 5 格正好一行，纵向切得更细才能把三行指标摆匀
    cw, ch = tile["canvas"]
    assert (cw, ch) == (5, 15)
    assert ch % 5 == 0, "15 行按 5 行一组，三组指标正好均分"


def test_payload_has_three_metrics():
    mod = _load()
    mod._state["data"] = {"cpu": 12.4, "gpu": 3.0, "mem": 50.2,
                          "used_gb": 10.7, "total_gb": 21.4}
    blocks = mod._payload()["blocks"]
    _cw, _ch, blocks = P.payload_blocks({"canvas": mod._payload()["canvas"],
                                         "blocks": blocks})
    texts = " ".join(str(b.get("text") or "") + str(b.get("value") or "")
                     for b in blocks)
    for word in ("CPU", "GPU", "内存"):
        assert word in texts, word
    assert sum(1 for b in blocks if b["type"] == "bar") == 3
    assert sum(1 for b in blocks if b["type"] == "value") == 3
    # 三根条的值都得落在 0~1，否则画出来会冲出卡片
    for b in blocks:
        if b["type"] == "bar":
            assert 0.0 <= float(b["value"]) <= 1.0


def test_unknown_values_show_dash_not_zero():
    """GPU 读不到（没有这块卡）时显示 —，条为 0；绝不写 0%。"""
    mod = _load()
    mod._state["data"] = {"cpu": None, "gpu": None, "mem": None}
    blocks = mod._payload()["blocks"]
    values = [b for b in blocks if b["type"] == "value"]
    assert [v["value"] for v in values] == ["—", "—", "—"]
    assert values[1]["unit"] == ""
    for b in blocks:
        if b["type"] == "bar":
            assert float(b["value"]) == 0.0


def test_cpu_percent_needs_two_samples():
    """第一拍没有基准，必须是 None——直接给个 0 会在屏幕上骗一秒。"""
    mod = _load()
    mod._state["prev"] = None
    if not os.path.exists("/proc/stat"):
        return
    assert mod._cpu_percent() is None
    time.sleep(0.3)          # jiffies 走了一小段才有区间可算
    assert mod._cpu_percent() is not None


def test_intel_gpu_uses_rc6_delta():
    """Intel i915 没有 gpu_busy_percent：用 RC6 驻留差值算忙时占比。"""
    import tempfile
    mod = _load()
    mod._state["intel_prev"] = {}
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "rc6_residency_ms")
        with open(p, "w") as fh:
            fh.write("1000\n")
        # 首拍无基准：必须 None，不能直接写 0
        assert mod._intel_gpu_percent([p], now=10.0) is None
        with open(p, "w") as fh:
            fh.write("2500\n")        # 2 秒里 RC6 只涨 1500ms -> 忙 25%
        v = mod._intel_gpu_percent([p], now=12.0)
        assert v is not None and abs(v - 25.0) < 0.01
        # 计数器重置（变小）不能算出负数或离谱值
        with open(p, "w") as fh:
            fh.write("100\n")
        assert mod._intel_gpu_percent([p], now=14.0) is None


def test_gpu_falls_back_to_intel_when_no_amd(monkeypatch):
    """AMD 接口不存在时要走 Intel，而不是直接返回 —。"""
    mod = _load()
    real_glob = mod.glob.glob
    monkeypatch.setattr(mod.glob, "glob", lambda pat: []
                        if "gpu_busy_percent" in pat else real_glob(pat))
    mod._intel_gpu_percent = lambda: 42.0
    assert mod._gpu_percent() == 42.0
