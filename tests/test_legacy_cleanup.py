"""升级安装要把旧版留下的可选组件清掉。

1.11 及更早版本会为输入法 / Firefox / x11vnc / noVNC 装一堆包。精简版不再引用
它们，可 apt 不会因为「没人用了」就自动卸载——实测从 1.11.148 升到 2.0.0 后，
fcitx5-frontend-gtk2、libfcitx5gclient2、x11vnc、novnc、websockify 全都还在。
这里锁住三条：清理步骤接进安装流程、名单覆盖这些包、不误删别人的依赖。
"""
import ast
import os
import types
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    if rel.endswith("panel.py"):
        return panel_source.read_all()
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _legacy_pkgs():
    """旧 root/apt 包名单已迁到 fntv_contracts/legacy_apt.py，panel.py 只做别名。"""
    tree = ast.parse(_read("app/lib/fntv_contracts/legacy_apt.py"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if getattr(tgt, "id", "") == "LEGACY_OPTIONAL_PKGS":
                    return tuple(ast.literal_eval(node.value))
    raise AssertionError("legacy_apt.py 里找不到 LEGACY_OPTIONAL_PKGS")


def test_cleanup_step_is_in_install_flow():
    src = _read("app/server/panel.py")
    assert "清理旧版本遗留的可选组件" in src, "安装流程必须包含清理步骤"
    # 必须在桌面装好之后：apt 还在装桌面时删包没有意义，也容易被装回来
    assert src.index('DE_MAP["tv"][1]') < src.index("清理旧版本遗留的可选组件")


def test_legacy_list_covers_old_optional_components():
    pkgs = _legacy_pkgs()
    for want in ("firefox-esr", "x11vnc", "novnc", "websockify",
                 "fcitx5-frontend-gtk2", "libfcitx5gclient2"):
        assert want in pkgs, want


def test_cleanup_skips_packages_others_depend_on():
    src = _read("app/server/panel.py")
    body = src.split("def purge_legacy_optional():", 1)[1].split("\ndef ", 1)[0]
    # 动手前必须问一句「还有谁依赖它」，否则 purge 会连带卸掉用户的包
    assert "_pkg_foreign_dependents(pkg)" in body
    assert "保留 %s：仍被 %s 依赖" in src


def test_cleanup_failure_never_blocks_install():
    src = _read("app/server/panel.py")
    body = src.split("def purge_legacy_optional():", 1)[1].split("\ndef ", 1)[0]
    assert "return True" in body, "清理失败不能把安装判失败"
    assert "return False" not in body


def _load_func(name, extra_globals):
    """把 panel.py 里的某个函数单独取出来执行，省得 import 整个面板。"""
    src = _read("app/server/panel.py")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            mod = ast.Module(body=[node], type_ignores=[])
            ns = {"_P": types.SimpleNamespace(**extra_globals)}
            exec(compile(mod, "<panel>", "exec"), ns)  # noqa: S102
            return ns[name]
    raise AssertionError("panel.py 里找不到 %s" % name)


def test_rdepends_header_is_not_a_dependency():
    """apt-cache rdepends 的表头不能当成依赖。

    真机踩过：表头「Reverse Depends:」在第二行，按「跳过第一行」过滤时它会
    留下来，于是每个包都被判成「仍被 Reverse Depends 依赖」，一个都没清掉。
    """
    out = "websockify\nReverse Depends:\n  python3-websockify\n  novnc\n"

    def fake_run(cmd, timeout=60):
        return 0, out

    fn = _load_func("_pkg_foreign_dependents",
                    {"run": fake_run,
                     "LEGACY_OPTIONAL_PKGS": ("novnc", "websockify")})
    got = fn("websockify")
    assert got == ["python3-websockify"], got


def test_rdepends_keeps_foreign_dependents():
    out = "x11vnc\nReverse Depends:\n  some-other-app\n"

    def fake_run(cmd, timeout=60):
        return 0, out

    fn = _load_func("_pkg_foreign_dependents",
                    {"run": fake_run, "LEGACY_OPTIONAL_PKGS": ("x11vnc",)})
    assert fn("x11vnc") == ["some-other-app"]

