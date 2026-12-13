"""测试夹具：保证 `fntv_contracts` 来自仓库 `app/lib`，而不是装机目录。

真机（laomi）上 `/usr/local/bin/fntv_contracts` 存在，某些测试会先把那里
放进 sys.path；`fntv_contracts` 一旦被 import 就进 sys.modules，后面
`test_nav_adapters` 再 insert 仓库路径也拿不到新代码，于是「同一批用例
单独跑通过、整跑失败」。这里在收集阶段就把仓库路径放到最前面。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "app", "lib")
if LIB in sys.path:
    sys.path.remove(LIB)
sys.path.insert(0, LIB)

# 已经从别处加载进来的，按仓库这份重新导（否则表是旧的）
_mod = sys.modules.get("fntv_contracts")
if _mod is not None and not os.path.abspath(getattr(_mod, "__file__", "") or "").startswith(LIB):
    for _name in [n for n in sys.modules if n == "fntv_contracts" or n.startswith("fntv_contracts.")]:
        del sys.modules[_name]
