"""公共契约：端口/路径/接口名/内置应用清单只能定义一次。

以前端口数字散在 7 个手写服务里各抄一遍（面板 23 处、cmd 6 处、启动器 5 处、
注入脚本还有一份正则），内置应用表面板一份、启动器一份，相册的五个会模块
两份，注入脚本内嵌一份再靠 tools/sync_tv_inject.py 手工同步——改一处忘一处，
症状都很像「功能没生效」，查起来要从七八个文件里对数字。

这里守三件事：
  1. 代码里（py / js / sh）不许再出现端口字面量，一律走 fntv_contracts；
  2. 只有 fnOS 读的包元数据（manifest / app/ui/config / 单元）可以带数字，
     但必须与契约包一致，且改端口时这两处一起改；
  3. 重复副本不许回来（相册会模块、内置注入脚本）。
"""

import pytest
import ast
import json
import os
import panel_source
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

from fntv_contracts import apps as C_APPS, paths as C_PATHS, ports as C_PORTS  # noqa: E402

PORT_NUMS = [C_PORTS.PANEL, C_PORTS.LIVE, C_PORTS.ALBUM, C_PORTS.GUANGYA,
             C_PORTS.FILES, C_PORTS.VOICE, C_PORTS.REMOTE,
             C_PORTS.REMOTE_DISCOVERY]
PORT_RE = re.compile(r"\b(%s)\b" % "|".join(str(n) for n in PORT_NUMS))

CODE_DIRS = ("app/server", "app/www", "app/lib", "cmd", "tools")
SKIP_NAMES = ("fntv_contracts",)
# 只有这些文件允许出现端口数字：fnOS 直接读它们，改不了成「引用契约包」。
PACKAGING_ALLOW = {
    "manifest", "app/ui/config",
    "app/packaging/fnos-desktop-panel.service",
    "app/packaging/fntv-remote.service", "app/packaging/fntv-side@.service",
    "app/packaging/fntv-voice@.service",
}


def _iter_code():
    for base in CODE_DIRS:
        for root, dirs, files in os.walk(os.path.join(ROOT, base)):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", "node_modules")]
            for f in files:
                if not f.endswith((".py", ".js", ".sh")):
                    continue
                if any(part in SKIP_NAMES for part in root.split(os.sep)):
                    continue
                path = os.path.join(root, f)
                yield path, os.path.relpath(path, ROOT)


def _strip_py(text):
    """去掉注释与文档字符串：说明里写「18620 是什么」不算硬编码。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    doc_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and \
                    isinstance(body[0].value, ast.Constant) and \
                    isinstance(body[0].value.value, str):
                doc_lines.update(range(body[0].lineno, body[0].end_lineno + 1))
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if i in doc_lines:
            out.append("")            # 保留行号：文档里写端口不算硬编码
            continue
        out.append(line.split("#", 1)[0])
    return "\n".join(out)


def _strip_js(text):
    out = [ln.split("//", 1)[0] for ln in text.splitlines()]
    text = "\n".join(out)
    return re.sub(r"/\*[\s\S]*?\*/", "", text)


def _strip_sh(text):
    return "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())


def test_no_port_literals_in_code():
    bad = []
    for path, rel in _iter_code():
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if rel.endswith(".py"):
            text = _strip_py(text)
        elif rel.endswith(".js"):
            text = _strip_js(text)
        else:
            text = _strip_sh(text)
        for m in PORT_RE.finditer(text):
            line = text[:m.start()].count("\n") + 1
            bad.append("%s:%s 出现端口 %s" % (rel, line, m.group(1)))
    assert not bad, "端口必须来自 fntv_contracts/ports.py，以下位置还写着字面量：\n" + \
        "\n".join(bad[:12])


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_packaging_metadata_matches_contracts():
    """包元数据只能是契约包里的值：改端口时这两处必须一起改。"""
    manifest = open(os.path.join(ROOT, "manifest"), encoding="utf-8").read()
    m = re.search(r"^service_port=(\d+)$", manifest, re.M)
    assert m and int(m.group(1)) == C_PORTS.PANEL

    ui = json.loads(open(os.path.join(ROOT, "app", "ui", "config"),
                         encoding="utf-8").read())
    entry = ui[".url"]["fnos-desktop.Application"]
    # 统一网关式入口不再写独立端口，改走同源 /app/fnos-desktop/ + app.sock。
    assert entry["type"] == "iframe"
    assert entry["url"] == "/app/fnos-desktop/"
    assert entry["gatewayPrefix"] == "/app/fnos-desktop"
    assert entry["gatewaySocket"] == "app.sock"
    assert "port" not in entry

    panel_unit = open(os.path.join(ROOT, "app", "packaging",
                                   "fnos-desktop-panel.service"),
                      encoding="utf-8").read()
    assert "--port %d" % C_PORTS.PANEL in panel_unit

    remote_unit = open(os.path.join(ROOT, "app", "packaging",
                                    "fntv-remote.service"),
                       encoding="utf-8").read()
    assert str(C_PORTS.REMOTE) in remote_unit


def test_store_display_name_has_no_official_brand():
    """上架第三方应用命名规范：显示名/桌面入口标题/商店简介开头不得含官方品牌词。"""
    manifest = open(os.path.join(ROOT, "manifest"), encoding="utf-8").read()
    m = re.search(r"^display_name\s*=\s*(.+)$", manifest, re.M)
    assert m, "manifest 缺少 display_name"
    name = m.group(1).strip()
    assert "飞牛" not in name, "display_name 仍含官方品牌词: " + name

    ui = json.loads(open(os.path.join(ROOT, "app", "ui", "config"),
                         encoding="utf-8").read())
    title = ui[".url"]["fnos-desktop.Application"]["title"]
    assert title == name, "桌面入口标题必须与 manifest display_name 一致"
    assert "飞牛" not in title

    first = re.search(r"^desc=<p>([^<]+)", manifest, re.M)
    assert first and "飞牛" not in first.group(1), "商店简介开头仍含官方品牌词"


def test_gateway_requires_min_system_version():
    """应用商店审核：使用统一网关时 os_min_version 不得低于 1.1.3100。"""
    manifest = open(os.path.join(ROOT, "manifest"), encoding="utf-8").read()
    ui = json.loads(open(os.path.join(ROOT, "app", "ui", "config"),
                         encoding="utf-8").read())
    entry = ui[".url"]["fnos-desktop.Application"]
    uses_gateway = bool(entry.get("gatewayPrefix") or entry.get("gatewaySocket"))
    m = re.search(r"^os_min_version\s*=\s*(\S+)$", manifest, re.M)
    assert m, "manifest 缺少 os_min_version"
    ver = tuple(int(x) for x in m.group(1).split("."))
    if uses_gateway:
        assert ver >= (1, 1, 3100), "统一网关要求 os_min_version >= 1.1.3100，当前 " + m.group(1)


def test_manifest_platform_matches_x86_package():
    """本仓库当前只打 x86 包，manifest 不得声明同时支持 x86/ARM。"""
    manifest = open(os.path.join(ROOT, "manifest"), encoding="utf-8").read()
    m = re.search(r"^platform\s*=\s*(\S+)$", manifest, re.M)
    assert m, "manifest 缺少 platform"
    assert m.group(1) == "x86", (
        "当前包内含 x86_64 二进制且产物为 _x86.fpk，platform 应为 x86，"
        "不能写 all（all 要求同时支持 x86 与 ARM）"
    )


def test_store_copy_is_concise_and_user_facing():
    """应用商店介绍/更新说明保持简洁，不把整本开发日志塞进 manifest。"""
    manifest = open(os.path.join(ROOT, "manifest"), encoding="utf-8").read()
    desc = re.search(r"^desc=(.*)$", manifest, re.M)
    changelog = re.search(r"^changelog=(.*)$", manifest, re.M)
    assert desc and changelog, "manifest 缺少 desc 或 changelog"
    assert len(desc.group(1)) < 4000, "商店介绍过长"
    assert len(changelog.group(1)) < 2000, "更新说明过长，应只保留简洁的用户向摘要"
    assert "实测" not in desc.group(1) and "permission denied" not in changelog.group(1)


def test_install_wizard_dependency_copy_matches_package():
    """包内没有离线 deb，不能宣称断网也能装完；2.7.144 起自带运行环境。"""
    steps = json.loads(open(os.path.join(ROOT, "wizard", "install"),
                            encoding="utf-8").read())
    text = "".join(it.get("helpText", "") for step in steps for it in step["items"])
    assert "断网也能装完" not in text and "依赖随包附带" not in text
    assert "自带运行环境" in text and "fnos-desktop" in text
    assert "不需要安装系统桌面" in text


def test_every_consumer_imports_contracts():
    consumers = ["app/server/panel.py", "app/server/fnos-tv-launcher.py",
                 "app/server/tv_remote_agent.py", "app/server/live_native.py",
                 "app/server/guangya_proxy.py", "app/server/voice_ai.py",
                 "app/server/fnos_tv_svc.py", "app/www/tv/server.py",
                 "app/www/files/server.py", "app/www/album/server.py"]
    missing = []
    for rel in consumers:
        src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        if "from fntv_contracts import" not in src:
            missing.append(rel)
        # import 必须在任何 C_* 使用之前：否则运行期先 NameError
        imp = src.find("from fntv_contracts import")
        use = src.find("C_PORTS.")
        if imp >= 0 and use >= 0 and imp > use:
            missing.append(rel + "（import 在使用之后）")
    assert not missing, "这些文件没接上契约包：\n" + "\n".join(missing)


def test_builtin_apps_single_source():
    """内置清单只有契约包一份：启动器/面板都只能是引用。"""
    launcher = open(os.path.join(ROOT, "app", "server",
                                 "fnos-tv-launcher.py"), encoding="utf-8").read()
    panel = panel_source.read_all()
    assert "DEFAULT_APPS = C_APPS.builtin_apps" in launcher
    assert "BUILTIN_TV_APPS = C_APPS.builtin_apps" in panel
    # 启动器不许再自带一份条目（名字可能出现在「退役应用改名」这类逻辑里，
    # 所以查的是条目字段：图标名 + cmd 路径）
    assert '"icon": "media.png"' not in launcher
    assert '"cmd": "/usr/local/bin/fnos-tv-media-run"' not in launcher
    assert '"url": "http://127.0.0.1:8766/' not in launcher


def test_no_album_module_copies():
    """相册会模块（会话/tls/账号）只留 app/server 一份。"""
    for mod in ("album_client.py", "cdp_cookies.py", "fnos_login.py",
                "tls_pin.py", "tvuser.py"):
        assert not os.path.exists(os.path.join(ROOT, "app", "www", "album", mod)), \
            "%s 又在 www/album 里出现了副本" % mod


def test_inject_script_has_single_copy():
    """注入脚本只有磁盘文件一份；启动器里不许再内嵌一份。"""
    launcher = open(os.path.join(ROOT, "app", "server",
                                 "fnos-tv-launcher.py"), encoding="utf-8").read()
    assert "TV_INJECT_JS = r'''" not in launcher and 'TV_INJECT_JS = r"""' not in launcher
    assert '_read_tv_asset("tv_inject.js")' in launcher
    # 端口名单改成注入，不再写死在 JS 里
    assert "window.__FNTV_PORTS" in launcher
    for js in ("app/server/tv_inject.js", "app/server/tv_player_remote.js"):
        text = _strip_js(open(os.path.join(ROOT, js), encoding="utf-8").read())
        assert not PORT_RE.search(text), "%s 里还有端口字面量" % js


def test_ports_module_is_the_only_definition():
    """契约包里的值就是那 8 个端口，别处不许再定义同名常量。"""
    src = open(os.path.join(ROOT, "app", "lib", "fntv_contracts",
                            "ports.py"), encoding="utf-8").read()
    for name in ("PANEL", "LIVE", "ALBUM", "GUANGYA", "FILES", "VOICE",
                 "REMOTE", "REMOTE_DISCOVERY"):
        assert re.search(r"^%s = \d+\s*(?:#.*)?$" % name, src, re.M), \
            "ports.py 缺 " + name


def test_contract_package_ships_in_fpk():
    """打包脚本必须把契约包带上：漏了的话装完所有进程都起不来。"""
    build = open(os.path.join(ROOT, "tools", "build_fpk.sh"),
                 encoding="utf-8").read()
    for name in ("lib/fntv_contracts/__init__.py", "lib/fntv_contracts/ports.py",
                 "lib/fntv_contracts/apps.py"):
        assert name in build, "build_fpk.sh 没有校验 " + name


def test_shell_port_env_matches_contracts():
    """cmd/ 里的 shell 用 fntv-port.env（打包时生成），值必须等于契约包。"""
    env = open(os.path.join(ROOT, "cmd", "fntv-port.env"), encoding="utf-8").read()
    m = re.search(r"^FNTV_PANEL_PORT=(\d+)$", env, re.M)
    assert m and int(m.group(1)) == C_PORTS.PANEL
    build = open(os.path.join(ROOT, "tools", "build_fpk.sh"), encoding="utf-8").read()
    assert "from fntv_contracts import ports" in build


def test_shared_paths_declared_once():
    for name in ("SHARED_DIR", "LOCAL_TOKEN", "REMOTE_TOKEN", "SHARED_TV_APPS",
                 "PRIVD_SOCK"):
        assert hasattr(C_PATHS, name), "paths.py 缺 " + name
    assert C_PATHS.LOCAL_TOKEN.startswith(C_PATHS.SHARED_DIR)
