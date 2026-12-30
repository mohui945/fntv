# -*- coding: utf-8 -*-
"""启动器单文件内 Mixin 拆分的结构约束。"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "app" / "server" / "fnos-tv-launcher.py"
MIXINS = [
    "HomeMixin", "InputMixin", "NativeAppMixin", "ScreenVolumeMixin",
    "WebRuntimeMixin", "VoiceControlMixin", "SessionLoginMixin",
    "RepaintConfMixin",
]


def _parse():
    src = LAUNCHER.read_text(encoding="utf-8")
    tree = ast.parse(src)
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    return src, tree, classes


def test_mainwindow_keeps_single_file_mixin_bases():
    _src, _tree, classes = _parse()
    mw = classes["MainWindow"]
    bases = [ast.unparse(b) for b in mw.bases]
    assert bases == MIXINS + ["QMainWindow"]
    # 信号必须留在 QObject/QMainWindow 子类上，不能被挪进普通 mixin
    attrs = [n.targets[0].id for n in mw.body
             if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)]
    assert "_plugin_evt" in attrs
    assert "_plugin_evt" in attrs
    # 同一文件内拆分：所有 mixin 都在 launcher 文件里，部署仍是单文件
    for name in MIXINS:
        body = classes[name].body
        assert not any(isinstance(n, ast.FunctionDef) and n.name == "__init__"
                       for n in body)
        assert not any("QObject" in ast.unparse(b) or "QMainWindow" in ast.unparse(b)
                       for b in classes[name].bases)


def test_giant_methods_are_split():
    _src, _tree, classes = _parse()
    methods = {}
    for cname in MIXINS + ["MainWindow"]:
        cls = classes[cname]
        for n in cls.body:
            if isinstance(n, ast.FunctionDef):
                start = min([n.lineno] + [d.lineno for d in n.decorator_list])
                methods[n.name] = (cls.name, n.end_lineno - start + 1)
    assert methods["__init__"][0] == "MainWindow"
    assert methods["__init__"][1] <= 60
    assert methods["_handle_key"][0] == "InputMixin"
    assert methods["_handle_key"][1] <= 220
    assert methods["_ctl_apply"][0] == "VoiceControlMixin"
    assert methods["_ctl_apply"][1] <= 20
    # 关键入口都还在，且归到了对应业务域
    expect_owner = {
        "_build_home": "HomeMixin",
        "_handle_key": "InputMixin",
        "_launch_native": "NativeAppMixin",
        "_screen_wake": "ScreenVolumeMixin",
        "_show_native_hint": "WebRuntimeMixin",
        "_voice_command": "VoiceControlMixin",
        "_boot_login": "SessionLoginMixin",
        "_force_full_repaint": "RepaintConfMixin",
    }
    for name, owner in expect_owner.items():
        assert name in methods, name
        assert methods[name][0] == owner, (name, methods[name])


def test_ctl_groups_match_action_branches():
    _src, _tree, classes = _parse()
    voice = classes["VoiceControlMixin"]
    table = next(
        n for n in voice.body
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
        and n.targets[0].id == "_CTL_ACTION_GROUPS")
    groups = ast.literal_eval(table.value)
    assert len(groups) == len(set(groups))
    methods = {n.name: n for n in voice.body if isinstance(n, ast.FunctionDef)}
    seen = {}
    for g in sorted(set(groups.values())):
        fn = methods.get("_ctl_actions_" + g)
        assert fn is not None, g
        for node in ast.walk(fn):
            if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                    and isinstance(node.test.left, ast.Name)
                    and node.test.left.id == "t"
                    and isinstance(node.test.comparators[0], ast.Constant)
                    and isinstance(node.test.comparators[0].value, str)
                    and isinstance(node.test.ops[0], ast.Eq)):
                action = node.test.comparators[0].value
                assert action not in seen, ("duplicate action", action)
                seen[action] = g
    assert set(seen) == set(groups), (set(seen) ^ set(groups))
    for action, g in groups.items():
        assert seen[action] == g, (action, g, seen[action])
