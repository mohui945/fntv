"""架构门控规则的正反例测试；fixture 只含 AST 文本，不加载业务模块。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import check_architecture as gates  # noqa: E402


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def spec(depends=(), test="tests/test_feature.py", **extra):
    value = {
        "layer": "service",
        "summary": "独立用例服务，不负责 UI 或进程装配",
        "depends_on": list(depends),
        "tests": [test] if test else [],
    }
    value.update(extra)
    return value


def project(tmp_path: Path, sources: dict[str, str], **config) -> Path:
    for rel, text in sources.items():
        write(tmp_path, rel, text)
    value = {
        "schema_version": 1,
        "composition_roots": [
            "app/server/panel.py",
            "app/server/fnos-tv-launcher.py",
        ],
        "legacy_modules": [],
        "modules": {},
    }
    value.update(config)
    write(tmp_path, "architecture.json", json.dumps(value, ensure_ascii=False))
    return tmp_path


def rules(report: gates.Report) -> set[str]:
    return {item.rule for item in report.violations}


def test_current_repository_baseline_passes():
    report = gates.check(ROOT)
    assert report.ok, "\n".join(v.format() for v in report.violations)
    assert report.modules >= 78
    assert report.legacy >= 78
    assert report.proxy_refs <= 2532


def test_valid_governed_module_passes(tmp_path):
    feature = "app/server/feature.py"
    root = project(tmp_path, {
        "app/server/store.py": "class Store: pass\n",
        feature: (
            "from store import Store\n"
            "__all__ = ['Feature']\n"
            "class Feature:\n"
            "    def __init__(self, store: Store): self._store = store\n"
        ),
        "tests/test_feature.py": "class FakeStore: pass\n",
    }, legacy_modules=["app/server/store.py"], modules={
        feature: spec(["app/server/store.py"]),
    })
    report = gates.check(root)
    assert report.ok, report.violations
    assert (report.modules, report.legacy, report.governed) == (2, 1, 1)


def test_unregistered_new_module_fails(tmp_path):
    root = project(tmp_path, {"app/server/feature.py": "__all__=['X']\nX=1\n"})
    assert "UNREGISTERED_MODULE" in rules(gates.check(root))


def test_undeclared_local_dependency_fails(tmp_path):
    feature = "app/server/feature.py"
    root = project(tmp_path, {
        "app/server/store.py": "class Store: pass\n",
        feature: "import store\n__all__=['Store']\n",
        "tests/test_feature.py": "",
    }, legacy_modules=["app/server/store.py"], modules={feature: spec()})
    assert "UNDECLARED_DEPENDENCY" in rules(gates.check(root))


@pytest.mark.parametrize("module,filename", [
    ("panel", "panel.py"),
    ("fnos_tv_launcher", "fnos-tv-launcher.py"),
])
def test_new_module_cannot_import_composition_root(tmp_path, module, filename):
    feature = "app/server/feature.py"
    target = f"app/server/{filename}"
    root = project(tmp_path, {
        target: "",
        feature: f"import {module}\n__all__=['X']\nX=1\n",
        "tests/test_feature.py": "",
    }, legacy_modules=[target], modules={feature: spec()})
    assert "COMPOSITION_IMPORT" in rules(gates.check(root))


@pytest.mark.parametrize("source,expected", [
    ("_P.value\n__all__=['X']\nX=1\n", "GLOBAL_PROXY"),
    ("STATE=0\ndef f():\n    global STATE\n__all__=['f']\n", "GLOBAL_STATE"),
    ("import sys\nsys.modules['x']\n__all__=['X']\nX=1\n", "SERVICE_LOCATOR"),
])
def test_new_module_forbids_global_backdoors(tmp_path, source, expected):
    feature = "app/server/feature.py"
    root = project(tmp_path, {
        feature: source,
        "tests/test_feature.py": "",
    }, modules={feature: spec()})
    assert expected in rules(gates.check(root))


@pytest.mark.parametrize("exports,expected", [
    ("X=1\n", "PUBLIC_API_REQUIRED"),
    ("__all__=['_hidden']\n_hidden=1\n", "INVALID_PUBLIC_API"),
    ("__all__=[]\n", "INVALID_PUBLIC_API"),
])
def test_new_module_requires_public_api(tmp_path, exports, expected):
    feature = "app/server/feature.py"
    root = project(tmp_path, {
        feature: exports,
        "tests/test_feature.py": "",
    }, modules={feature: spec()})
    assert expected in rules(gates.check(root))


@pytest.mark.parametrize("source,expected", [
    ("from store import _hidden\n__all__=['X']\nX=_hidden\n", "PRIVATE_IMPORT"),
    ("import store\n__all__=['X']\nX=store._hidden\n", "PRIVATE_ATTRIBUTE"),
])
def test_new_module_cannot_use_private_local_interfaces(tmp_path, source, expected):
    feature = "app/server/feature.py"
    store = "app/server/store.py"
    root = project(tmp_path, {
        store: "_hidden=1\n",
        feature: source,
        "tests/test_feature.py": "",
    }, legacy_modules=[store], modules={feature: spec([store])})
    assert expected in rules(gates.check(root))


def test_dynamic_loading_requires_explicit_capability(tmp_path):
    feature = "app/server/feature.py"
    sources = {
        feature: "import importlib.util\n__all__=['X']\nX=1\n",
        "tests/test_feature.py": "",
    }
    root = project(tmp_path, sources, modules={feature: spec()})
    assert "DYNAMIC_IMPORT" in rules(gates.check(root))

    root = project(tmp_path, sources, modules={
        feature: spec(capabilities=[gates.DYNAMIC_CAPABILITY]),
    })
    assert gates.check(root).ok


def test_dynamic_loading_cannot_hide_composition_import(tmp_path):
    feature = "app/server/feature.py"
    panel = "app/server/panel.py"
    root = project(tmp_path, {
        panel: "",
        feature: (
            "import importlib\n"
            "panel = importlib.import_module('panel')\n"
            "__all__=['panel']\n"
        ),
        "tests/test_feature.py": "",
    }, legacy_modules=[panel], modules={
        feature: spec(capabilities=[gates.DYNAMIC_CAPABILITY]),
    })
    assert "DYNAMIC_COMPOSITION_IMPORT" in rules(gates.check(root))


def test_new_import_cycle_fails(tmp_path):
    a, b = "app/server/a.py", "app/server/b.py"
    root = project(tmp_path, {
        a: "import b\n__all__=['b']\n",
        b: "import a\n__all__=['a']\n",
        "tests/test_feature.py": "",
    }, modules={
        a: spec([b]),
        b: spec([a]),
    })
    assert "NEW_IMPORT_CYCLE" in rules(gates.check(root))


@pytest.mark.parametrize("test_source,extra_sources,expected", [
    (None, {}, "MISSING_TEST"),
    ("import panel\n", {"app/server/panel.py": ""}, "TEST_IMPORTS_COMPOSITION"),
    ("_P.value\n", {}, "TEST_USES_GLOBAL_PROXY"),
])
def test_isolation_test_contract_is_enforced(tmp_path, test_source, extra_sources, expected):
    feature = "app/server/feature.py"
    sources = {
        feature: "__all__=['X']\nX=1\n",
        **extra_sources,
    }
    if test_source is not None:
        sources["tests/test_feature.py"] = test_source
    legacy = [p for p in extra_sources]
    root = project(tmp_path, sources, legacy_modules=legacy, modules={feature: spec()})
    assert expected in rules(gates.check(root))


def test_isolation_test_must_stay_under_tests(tmp_path):
    feature = "app/server/feature.py"
    root = project(tmp_path, {
        feature: "__all__=['X']\nX=1\n",
    }, modules={feature: spec(test="../outside.py")})
    assert "INVALID_TEST_PATH" in rules(gates.check(root))


def test_dependency_declaration_must_be_a_string_list(tmp_path):
    feature = "app/server/feature.py"
    contract = spec()
    contract["depends_on"] = "app/server/store.py"
    root = project(tmp_path, {
        feature: "__all__=['X']\nX=1\n",
        "tests/test_feature.py": "",
    }, modules={feature: contract})
    assert "INVALID_DEPENDENCIES" in rules(gates.check(root))


def test_legacy_inventory_cannot_expand_or_silently_change(tmp_path):
    a, b = "app/server/a.py", "app/server/b.py"
    sources = {a: "", b: ""}
    root = project(tmp_path, sources, legacy_modules=[a, b], legacy_module_limit=1)
    assert "LEGACY_MODULE_INCREASE" in rules(gates.check(root))

    root = project(tmp_path, sources, legacy_modules=[a],
                   legacy_inventory_sha256="0" * 64)
    assert "LEGACY_INVENTORY_CHANGED" in rules(gates.check(root))


def test_legacy_proxy_budget_decreases_but_never_increases(tmp_path):
    legacy = "app/server/legacy.py"
    sources = {legacy: "value = _P.value\n"}
    root = project(tmp_path, sources, legacy_modules=[legacy], legacy_proxy_budget={})
    assert "LEGACY_PROXY_INCREASE" in rules(gates.check(root))

    root = project(tmp_path, sources, legacy_modules=[legacy], legacy_proxy_budget={legacy: 1})
    assert gates.check(root).ok

    root = project(tmp_path, {legacy: ""}, legacy_modules=[legacy],
                   legacy_proxy_budget={legacy: 2})
    assert gates.check(root).ok


def test_legacy_dependency_edges_cannot_expand(tmp_path):
    legacy, store = "app/server/legacy.py", "app/server/store.py"
    sources = {legacy: "import store\n", store: ""}
    root = project(tmp_path, sources, legacy_modules=[legacy, store])
    assert "NEW_LEGACY_DEPENDENCY" in rules(gates.check(root))

    root = project(tmp_path, sources, legacy_modules=[legacy, store],
                   legacy_dependencies={legacy: [store]})
    assert gates.check(root).ok


def test_legacy_private_import_and_attribute_need_exact_baseline(tmp_path):
    legacy, store = "app/server/legacy.py", "app/server/store.py"
    common = dict(legacy_modules=[legacy, store], legacy_dependencies={legacy: [store]})

    root = project(tmp_path, {
        legacy: "from store import _hidden\n", store: "_hidden=1\n",
    }, **common)
    assert "NEW_LEGACY_PRIVATE_IMPORT" in rules(gates.check(root))

    root = project(tmp_path, {
        legacy: "import store\nvalue=store._hidden\n", store: "_hidden=1\n",
    }, **common)
    assert "NEW_LEGACY_PRIVATE_ATTRIBUTE" in rules(gates.check(root))


def test_legacy_dynamic_budget_and_main_line_cap(tmp_path):
    legacy = "app/server/legacy.py"
    root = project(tmp_path, {legacy: "import importlib\n"},
                   legacy_modules=[legacy], legacy_dynamic_budget={})
    assert "LEGACY_DYNAMIC_INCREASE" in rules(gates.check(root))

    root = project(tmp_path, {legacy: "a=1\nb=2\n"},
                   legacy_modules=[legacy], max_lines={legacy: 1})
    assert "MAIN_FILE_GREW" in rules(gates.check(root))


def test_vendor_tree_is_not_first_party_module(tmp_path):
    root = project(tmp_path, {
        "app/server/voice-assets/pkg/module.py": "import panel\n_P.x\n",
    })
    report = gates.check(root)
    assert report.ok
    assert report.modules == 0


def test_relative_submodule_import_does_not_create_false_package_cycle():
    modules = gates.discover_modules(ROOT)
    gates.analyze_all(modules)
    apps = modules["app/lib/fntv_contracts/apps.py"]
    assert "app/lib/fntv_contracts/ports.py" in apps.dependencies
    assert "app/lib/fntv_contracts/__init__.py" not in apps.dependencies
    assert list(gates._strongly_connected(modules)) == [[
        "app/server/fnos_tv_bundle.py", "app/server/panel.py",
    ]]
