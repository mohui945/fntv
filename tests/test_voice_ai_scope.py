"""回归：语音问答收尾的 proc 必须先赋值再使用。

2.7.96 及之前，_voice_ai_finished 只在收尾那行写
``proc, self._voice_ai_proc = self._voice_ai_proc, None``，Python 因此把 proc
判定成整个函数的局部变量；而上面「AI 子进程没交出结果」的 print 先引用了它，
于是抛 UnboundLocalError。这跑在 Qt 槽里，异常直接把整个桌面 abort 掉
（2.7.96 真机：识别出「.」→ 解析不出动作 → 交 AI → 子进程空输出 → 桌面重启，
用户看到的就是「唤醒完说什么都没反应」）。
"""
from __future__ import annotations

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "app" / "server"
LAUNCHER = SERVER / "fnos-tv-launcher.py"


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError("找不到函数 %s" % name)


def test_voice_ai_finished_assigns_proc_before_use():
    tree = ast.parse(LAUNCHER.read_text(encoding="utf-8"))
    fn = _func(tree, "_voice_ai_finished")
    stores = []
    loads = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and node.id == "proc":
            if isinstance(node.ctx, ast.Store):
                stores.append(node.lineno)
            else:
                loads.append(node.lineno)
    assert stores, "proc 在整个函数里没有赋值"
    assert loads, "proc 在整个函数里没有使用"
    assert min(stores) <= min(loads), (
        "proc 第 %d 行才赋值、第 %d 行就使用：会抛 UnboundLocalError 把桌面带走"
        % (min(stores), min(loads)))


def test_has_meaning_rejects_punctuation_only():
    """纯标点的识别结果不能当成一句话去解析指令/叫 AI。"""
    src = (SERVER / "voice_input.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    _func(tree, "has_meaning")          # 函数必须还在

    import sys
    sys.path.insert(0, str(SERVER))
    try:
        import voice_input
    finally:
        sys.path.pop(0)

    for text in (".", "。", "？！", "....,,!", "", "   ", None):
        assert not voice_input.has_meaning(text), text
    for text in ("打开音乐", "放一首歌。", "3", "红果TV"):
        assert voice_input.has_meaning(text), text