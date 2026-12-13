# coding: utf-8
"""让各入口脚本都能找到契约包（仓库布局与装机布局都认）。

装机后入口脚本平铺在 /usr/local/bin，契约包作为子目录放在同一处；
仓库里跑测试时包在 app/lib 下。两种情况都不需要设 PYTHONPATH。
"""

import os
import sys


def ensure():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in ("/usr/local/bin", "/usr/lib/fntv/python", here):
        if os.path.isdir(os.path.join(cand, "fntv_contracts")):
            if cand not in sys.path:
                sys.path.insert(0, cand)
            return cand
    return ""
