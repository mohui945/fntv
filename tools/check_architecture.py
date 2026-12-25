#!/usr/bin/env python3
"""fnos-tv-desktop 一方 Python 模块架构门控。

只使用标准库解析 AST，不 import 被检查模块，因此不需要 Qt、NAS 或系统服务。
规则与存量基线见 architecture.json、docs/architecture-gates-report.md。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCAN_ROOTS = ("app/server", "app/lib")
EXCLUDED_PARTS = {"voice-assets", "__pycache__"}
LAYERS = {"domain", "adapter", "service", "route", "ui", "entrypoint"}
DYNAMIC_CAPABILITY = "dynamic_loading"


@dataclass
class Module:
    path: str
    import_name: str
    tree: ast.AST
    line_count: int
    dependencies: set[str] = field(default_factory=set)
    private_imports: set[tuple[str, str]] = field(default_factory=set)
    private_attributes: set[tuple[str, str]] = field(default_factory=set)
    proxy_refs: int = 0
    global_statements: int = 0
    sys_modules_refs: int = 0
    dynamic_imports: int = 0
    composition_dynamic_load: bool = False


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    message: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.message}"


@dataclass
class Report:
    modules: int
    legacy: int
    governed: int
    proxy_refs: int
    violations: list[Violation]

    @property
    def ok(self) -> bool:
        return not self.violations


def _import_name(root: Path, path: Path) -> str:
    rel = path.relative_to(root)
    if rel.parts[:2] == ("app", "server"):
        parts = rel.parts[2:]
    elif rel.parts[:2] == ("app", "lib"):
        parts = rel.parts[2:]
    else:
        parts = rel.parts
    parts = tuple(p[:-3] if p.endswith(".py") else p for p in parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def discover_modules(root: Path) -> dict[str, Module]:
    """读取并解析全部一方模块；key 是仓库相对路径。"""
    result: dict[str, Module] = {}
    for scan_root in SCAN_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root)
            if any(part in EXCLUDED_PARTS for part in rel.parts):
                continue
            rel_s = rel.as_posix()
            source = path.read_text(encoding="utf-8")
            try:
                tree = ast.parse(source, filename=rel_s)
            except SyntaxError as exc:
                # 用只有一个 SyntaxError 节点的调用方不可行，直接抛出带位置的
                # ValueError；CLI 转为配置/输入错误，pytest 也能精确看到路径。
                raise ValueError(f"{rel_s}:{exc.lineno}: Python 语法错误：{exc.msg}") from exc
            result[rel_s] = Module(
                path=rel_s,
                import_name=_import_name(root, path),
                tree=tree,
                line_count=len(source.splitlines()),
            )
    return result


def _index(modules: dict[str, Module]) -> dict[str, str]:
    result = {m.import_name: path for path, m in modules.items() if m.import_name}
    launcher = "app/server/fnos-tv-launcher.py"
    if launcher in modules:
        result.setdefault("fnos_tv_launcher", launcher)
    return result


def _resolve(name: str, index: dict[str, str]) -> str | None:
    """按最长已知包前缀解析 import；未命中表示标准库/三方库。"""
    parts = name.split(".") if name else []
    for end in range(len(parts), 0, -1):
        found = index.get(".".join(parts[:end]))
        if found:
            return found
    return None


def _relative_base(module: Module, level: int) -> str:
    parts = module.import_name.split(".") if module.import_name else []
    if not module.path.endswith("/__init__.py"):
        parts = parts[:-1]
    up = level - 1
    if up:
        if up > len(parts):
            return ""
        parts = parts[:-up]
    return ".".join(parts)


def _join(base: str, child: str) -> str:
    return ".".join(p for p in (base, child) if p)


def _composition_string(value: str) -> bool:
    base = value.replace("\\", "/").rsplit("/", 1)[-1]
    if base.endswith(".py"):
        base = base[:-3]
    return base in {"panel", "fnos-tv-launcher", "fnos_tv_launcher"}


def _call_name(node: ast.Call) -> str:
    parts: list[str] = []
    cur = node.func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def analyze_module(module: Module, index: dict[str, str]) -> None:
    """填充本地依赖、私有接口、代理和动态加载指标。"""
    aliases: dict[str, str] = {}

    def add_dependency(target: str | None) -> None:
        if target and target != module.path:
            module.dependencies.add(target)

    for node in ast.walk(module.tree):
        if isinstance(node, ast.Name) and node.id == "_P":
            module.proxy_refs += 1
        elif isinstance(node, ast.Global):
            module.global_statements += 1
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "sys" and node.attr == "modules":
                module.sys_modules_refs += 1
        elif isinstance(node, ast.Import):
            for alias in node.names:
                target = _resolve(alias.name, index)
                add_dependency(target)
                if target:
                    aliases[alias.asname or alias.name.split(".")[0]] = target
                if alias.name == "importlib" or alias.name.startswith("importlib."):
                    module.dynamic_imports += 1
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            if node.level:
                base = _join(_relative_base(module, node.level), node.module or "")
            else:
                base = node.module or ""
            base_target = _resolve(base, index)
            if base == "importlib" or base.startswith("importlib."):
                module.dynamic_imports += 1
            for alias in node.names:
                candidate = _join(base, alias.name)
                candidate_target = index.get(candidate)
                target = candidate_target or base_target
                # from package import submodule 的真实一方依赖是 submodule；
                # 不再额外把 package.__init__ 算作一条边，避免制造伪依赖环。
                add_dependency(target)
                if target and alias.name.startswith("_"):
                    module.private_imports.add((target, alias.name))
                if target:
                    aliases[alias.asname or alias.name] = target
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name == "__import__":
                module.dynamic_imports += 1
            if name == "__import__" or name.endswith((
                "import_module", "spec_from_file_location", "SourceFileLoader",
            )):
                values = list(node.args)
                values += [k.value for k in node.keywords]
                if any(isinstance(v, ast.Constant) and isinstance(v.value, str)
                       and _composition_string(v.value) for v in values):
                    module.composition_dynamic_load = True

    # import foo as f; f._private 与 from foo import bar; bar._private。
    for node in ast.walk(module.tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.attr.startswith("_")):
            target = aliases.get(node.value.id)
            if target and target != module.path:
                module.private_attributes.add((target, node.attr))


def analyze_all(modules: dict[str, Module]) -> None:
    index = _index(modules)
    for module in modules.values():
        analyze_module(module, index)


def _strongly_connected(modules: dict[str, Module]) -> Iterable[list[str]]:
    """Tarjan SCC；只返回大小大于 1 的真实依赖环。"""
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    components: list[list[str]] = []

    def visit(path: str) -> None:
        nonlocal index
        indices[path] = low[path] = index
        index += 1
        stack.append(path)
        on_stack.add(path)
        for target in sorted(modules[path].dependencies):
            if target not in modules:
                continue
            if target not in indices:
                visit(target)
                low[path] = min(low[path], low[target])
            elif target in on_stack:
                low[path] = min(low[path], indices[target])
        if low[path] != indices[path]:
            return
        component: list[str] = []
        while True:
            item = stack.pop()
            on_stack.remove(item)
            component.append(item)
            if item == path:
                break
        if len(component) > 1:
            components.append(sorted(component))

    for path in sorted(modules):
        if path not in indices:
            visit(path)
    return components


def _tuple_set(items: Any, key: str) -> set[tuple[str, str, str]]:
    result: set[tuple[str, str, str]] = set()
    for item in items or []:
        try:
            result.add((str(item["file"]), str(item["target"]), str(item[key])))
        except (KeyError, TypeError) as exc:
            raise ValueError(f"architecture.json 的私有接口基线条目无效：{item!r}") from exc
    return result


def _literal_public_exports(module: Module) -> tuple[bool, list[str]]:
    for node in module.tree.body:  # type: ignore[attr-defined]
        value: ast.AST | None = None
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
            value = node.value
        elif (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
              and node.target.id == "__all__"):
            value = node.value
        if value is None:
            continue
        if not isinstance(value, (ast.List, ast.Tuple)):
            return True, []
        names = [e.value for e in value.elts
                 if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if len(names) != len(value.elts):
            return True, []
        return True, names
    return False, []


def check(root: Path, config_path: Path | None = None) -> Report:
    root = root.resolve()
    config_path = config_path or root / "architecture.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 {config_path}: {exc}") from exc
    if config.get("schema_version") != 1:
        raise ValueError("architecture.json 需要 schema_version=1")

    modules = discover_modules(root)
    analyze_all(modules)
    legacy = set(config.get("legacy_modules") or [])
    legacy_limit = int(config.get("legacy_module_limit", len(legacy)))
    legacy_inventory_hash = str(config.get("legacy_inventory_sha256") or "")
    governed = config.get("modules") or {}
    if not isinstance(governed, dict):
        raise ValueError("architecture.json 的 modules 必须是对象")
    composition = set(config.get("composition_roots") or [])
    legacy_deps = {k: set(v) for k, v in (config.get("legacy_dependencies") or {}).items()}
    proxy_budget = {k: int(v) for k, v in (config.get("legacy_proxy_budget") or {}).items()}
    dynamic_budget = {k: int(v) for k, v in (config.get("legacy_dynamic_budget") or {}).items()}
    max_lines = {k: int(v) for k, v in (config.get("max_lines") or {}).items()}
    allowed_private_imports = _tuple_set(config.get("legacy_private_imports"), "name")
    allowed_private_attrs = _tuple_set(config.get("legacy_private_attributes"), "name")
    allowed_cycles = {tuple(sorted(c)) for c in config.get("legacy_cycles") or []}

    violations: list[Violation] = []

    def add(rule: str, path: str, message: str, line: int = 0) -> None:
        violations.append(Violation(rule, path, line, message))

    current_legacy_count = len(legacy & set(modules))
    if current_legacy_count > legacy_limit:
        add("LEGACY_MODULE_INCREASE", "architecture.json",
            f"当前 legacy 模块 {current_legacy_count} 个，超过上限 {legacy_limit}；新文件必须登记到 modules")
    if legacy_inventory_hash:
        actual_hash = hashlib.sha256("\n".join(sorted(legacy)).encode("utf-8")).hexdigest()
        if actual_hash != legacy_inventory_hash:
            add("LEGACY_INVENTORY_CHANGED", "architecture.json",
                "legacy_modules 清单已变化但摘要未同步；不得把新模块加入 legacy 绕过严格规则")

    for path in sorted(legacy & set(governed)):
        add("DUPLICATE_REGISTRATION", path, "不能同时登记为 legacy 与新模块")
    for path, spec in governed.items():
        if path not in modules:
            add("MISSING_MODULE", path, "新模块登记存在，但源码文件不存在")
        if not isinstance(spec, dict):
            add("INVALID_CONTRACT", path, "模块契约必须是对象")
            continue
        if spec.get("layer") not in LAYERS:
            add("INVALID_LAYER", path, f"layer 必须是 {sorted(LAYERS)} 之一")
        if not str(spec.get("summary") or "").strip():
            add("MISSING_SUMMARY", path, "必须写清模块职责与不负责的范围")
        tests = spec.get("tests")
        if not isinstance(tests, list) or not tests:
            add("TEST_REQUIRED", path, "新模块必须登记至少一个隔离测试文件")
        dependencies = spec.get("depends_on") or []
        if (not isinstance(dependencies, list)
                or any(not isinstance(dep, str) for dep in dependencies)):
            add("INVALID_DEPENDENCIES", path, "depends_on 必须是仓库相对路径字符串数组")
            dependencies = []
        for dep in dependencies:
            if dep not in modules:
                add("UNKNOWN_DEPENDENCY", path, f"登记的本地依赖不存在：{dep}")
            if dep in composition:
                add("COMPOSITION_DEPENDENCY", path, f"新模块不得依赖组合根：{dep}")
        unknown_caps = set(spec.get("capabilities") or []) - {DYNAMIC_CAPABILITY}
        if unknown_caps:
            add("UNKNOWN_CAPABILITY", path, f"未定义的能力声明：{sorted(unknown_caps)}")

    for path, module in modules.items():
        is_legacy = path in legacy
        is_governed = path in governed
        if not is_legacy and not is_governed:
            add("UNREGISTERED_MODULE", path,
                "新生产模块必须先在 architecture.json 的 modules 登记层级、依赖和隔离测试")
            continue
        if is_legacy:
            allowed = legacy_deps.get(path, set())
            for dep in sorted(module.dependencies - allowed):
                add("NEW_LEGACY_DEPENDENCY", path, f"旧模块新增本地依赖边：{dep}；请改为显式接口注入")
            budget = proxy_budget.get(path, 0)
            if module.proxy_refs > budget:
                add("LEGACY_PROXY_INCREASE", path,
                    f"_P 引用 {module.proxy_refs} 处，超过存量上限 {budget}；旧模块只能减少不能增加")
            dynamic = dynamic_budget.get(path, 0)
            if module.dynamic_imports > dynamic:
                add("LEGACY_DYNAMIC_INCREASE", path,
                    f"动态加载点 {module.dynamic_imports} 处，超过存量上限 {dynamic}")
            for target, name in sorted(module.private_imports):
                if (path, target, name) not in allowed_private_imports:
                    add("NEW_LEGACY_PRIVATE_IMPORT", path, f"新增私有导入 {target}:{name}")
            for target, name in sorted(module.private_attributes):
                if (path, target, name) not in allowed_private_attrs:
                    add("NEW_LEGACY_PRIVATE_ATTRIBUTE", path, f"新增私有属性访问 {target}.{name}")
            if path in max_lines and module.line_count > max_lines[path]:
                add("MAIN_FILE_GREW", path,
                    f"当前 {module.line_count} 行，超过基线 {max_lines[path]}；新能力应进入独立模块")
            continue

        spec = governed[path]
        if not isinstance(spec, dict):
            continue
        raw_dependencies = spec.get("depends_on") or []
        declared = set(raw_dependencies) if isinstance(raw_dependencies, list) else set()
        for dep in sorted(module.dependencies - declared):
            add("UNDECLARED_DEPENDENCY", path, f"本地依赖未登记：{dep}")
        for dep in sorted(module.dependencies & composition):
            add("COMPOSITION_IMPORT", path, f"新模块不得导入主程序/组合根：{dep}")
        if module.proxy_refs:
            add("GLOBAL_PROXY", path, f"新模块不得使用 _P（{module.proxy_refs} 处）")
        if module.global_statements:
            add("GLOBAL_STATE", path,
                f"新模块不得使用 global（{module.global_statements} 处）；状态放进实例或注入的状态适配器")
        if module.sys_modules_refs:
            add("SERVICE_LOCATOR", path, "新模块不得通过 sys.modules 查找服务或模块全局状态")
        if module.dynamic_imports and DYNAMIC_CAPABILITY not in (spec.get("capabilities") or []):
            add("DYNAMIC_IMPORT", path,
                "动态加载必须在 modules 契约显式声明 dynamic_loading；不得以它绕过依赖注入")
        if module.composition_dynamic_load:
            add("DYNAMIC_COMPOSITION_IMPORT", path, "不得通过动态加载引用 panel 或 launcher")
        for target, name in sorted(module.private_imports):
            add("PRIVATE_IMPORT", path, f"不得导入本地模块私有符号 {target}:{name}")
        for target, name in sorted(module.private_attributes):
            add("PRIVATE_ATTRIBUTE", path, f"不得访问本地模块私有属性 {target}.{name}")
        present, exports = _literal_public_exports(module)
        if not present:
            add("PUBLIC_API_REQUIRED", path, "新模块必须定义字面量 __all__ 公共接口")
        elif not exports or any(not n or n.startswith("_") for n in exports):
            add("INVALID_PUBLIC_API", path, "__all__ 必须非空、只含字符串且不导出下划线私有名")

        test_files = spec.get("tests") if isinstance(spec.get("tests"), list) else []
        for test in test_files:
            test = str(test)
            test_path = Path(test)
            if test_path.is_absolute() or ".." in test_path.parts or not test.startswith("tests/"):
                add("INVALID_TEST_PATH", path, f"隔离测试必须位于 tests/ 内：{test}")
                continue
            full = root / test_path
            if not full.is_file():
                add("MISSING_TEST", path, f"隔离测试不存在：{test}")
                continue
            try:
                tree = ast.parse(full.read_text(encoding="utf-8"), filename=test)
            except (OSError, SyntaxError) as exc:
                add("INVALID_TEST", path, f"隔离测试无法解析：{test}: {exc}")
                continue
            test_module = Module(test, "", tree, 0)
            analyze_module(test_module, _index(modules))
            if test_module.dependencies & composition or test_module.composition_dynamic_load:
                add("TEST_IMPORTS_COMPOSITION", test,
                    f"{path} 的隔离测试不得导入/动态加载 panel 或 launcher")
            if test_module.proxy_refs:
                add("TEST_USES_GLOBAL_PROXY", test,
                    f"{path} 的隔离测试不得使用 _P；请传 fake 依赖")

    for component in _strongly_connected(modules):
        key = tuple(component)
        if key not in allowed_cycles:
            add("NEW_IMPORT_CYCLE", component[0], "形成未登记的 import 环：" + " <-> ".join(component))

    violations.sort(key=lambda v: (v.path, v.line, v.rule, v.message))
    return Report(
        modules=len(modules),
        legacy=len(legacy & set(modules)),
        governed=len(set(governed) & set(modules)),
        proxy_refs=sum(m.proxy_refs for m in modules.values()),
        violations=violations,
    )


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="检查一方模块边界、隐式全局依赖和存量防退化基线")
    parser.add_argument("--root", type=Path, default=default_root, help="仓库根目录")
    parser.add_argument("--config", type=Path, default=None, help="默认 <root>/architecture.json")
    args = parser.parse_args(argv)
    try:
        report = check(args.root, args.config)
    except (OSError, ValueError) as exc:
        print(f"ARCHITECTURE ERROR: {exc}", file=sys.stderr)
        return 2
    for violation in report.violations:
        print(violation.format())
    print(
        f"ARCHITECTURE {'OK' if report.ok else 'FAILED'}: "
        f"{report.modules} modules ({report.legacy} legacy, {report.governed} governed), "
        f"_P={report.proxy_refs}, violations={len(report.violations)}"
    )
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
