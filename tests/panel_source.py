"""按职责拆分后，源码扫描类测试要跨 panel.py + panel_*.py 看。

行为测试仍然导入 panel.py；这个辅助模块只负责给「检查源码里有没有某段
实现/常量/页面片段」的测试提供合并后的文本，避免它们只盯着粘合层。
"""
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_all():
    paths = [os.path.join(ROOT, "app", "server", "panel.py")]
    paths += sorted(glob.glob(os.path.join(ROOT, "app", "server", "panel_*.py")))
    chunks = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            chunks.append("# ---- %s\n%s" % (os.path.basename(path), fh.read()))
    return "\n\n".join(chunks)


def strip_proxy(text):
    """源码里 _P.x 是拆分后的跨模块引用；做字符串断言时还原成 x。"""
    return text.replace("_P.", "")
