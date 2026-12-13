"""装完到桌面之间要有画面，且面板重启不能把页面钉在「连不上」。

真机 2026-12-08（另一台 fnOS 1.2.1202）：装完显示器一片黑，等一分钟桌面才
出来；面板页停在「桌面已关闭 / 无图形会话 / 无法连接面板服务」，手动刷新才
正常。三个洞：

1. 全新机器上根本没有 plymouth（或是命令行只写了 quiet，没写 splash），
   主题装得再齐也不会画出来；
2. 安装那几分钟没人占屏——plymouth 只负责开机，装的时候本来就黑；
3. 面板被应用中心停了再拉起，页面第一次失败后不重试。

这里锁住：缺什么补什么、安装期占屏并在启动 lightdm 前交还、页面失败会重试。
"""
import ast
import importlib.util
import os
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "app", "server", "panel.py")

_spec = importlib.util.spec_from_file_location("panel_splash", PANEL)
panel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel)


def _src():
    return panel_source.read_all()


# ---------------------------------------------------------------- 占屏时机

def _install_now_calls():
    """按出现顺序列出 install_now 里调用到的本模块函数名。"""
    tree = ast.parse(_src())
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "install_now":
            names = []
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    f = sub.func
                    if isinstance(f, ast.Name):
                        names.append((sub.lineno, f.id))
                    elif isinstance(f, ast.Attribute):
                        names.append((sub.lineno, f.attr))
            return [n for _line, n in sorted(names)]
    raise AssertionError("找不到 install_now")


def test_install_puts_splash_up_before_setup():
    names = _install_now_calls()
    assert "splash_prepare" in names, "安装一开始就要把画面顶上去"
    assert names.index("splash_prepare") < names.index("setup")


def test_install_releases_display_after_setup():
    names = _install_now_calls()
    assert "splash_end" in names
    assert names.index("setup") < names.index("splash_end"), \
        "plymouth 拿着 DRM 时 X 起不来，必须在下一次 lightdm 之前退出"


def test_splash_skipped_when_desktop_alive(monkeypatch):
    """升级安装时桌面对着人，抢走 DRM 就是把用户屏幕变黑。"""
    monkeypatch.setattr(panel, "run", lambda *a, **k: (0, "active\n"))
    monkeypatch.setattr(panel, "plymouth_present", lambda: True)
    assert panel.splash_begin() is False


def test_splash_skipped_without_plymouth(monkeypatch):
    monkeypatch.setattr(panel, "plymouth_present", lambda: False)
    assert panel.splash_begin() is False


def test_splash_prepare_skips_when_desktop_alive(monkeypatch):
    monkeypatch.setattr(panel, "run", lambda *a, **k: (0, "active\n"))
    monkeypatch.setattr(panel, "ensure_plymouth_pkg",
                        lambda: (_ for _ in ()).throw(AssertionError("不该装包")))
    assert panel.splash_prepare() is False


# ---------------------------------------------------------------- 命令行 splash

def test_grub_line_gets_splash_and_quiet():
    line, hit = panel.add_splash_to_grub_line('GRUB_CMDLINE_LINUX_DEFAULT="quiet"')
    assert hit and line == 'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"'


def test_grub_line_without_quotes():
    line, hit = panel.add_splash_to_grub_line("GRUB_CMDLINE_LINUX_DEFAULT=quiet")
    assert hit and "splash" in line.split()


def test_grub_line_single_quotes_is_kept():
    line, _hit = panel.add_splash_to_grub_line(
        "GRUB_CMDLINE_LINUX_DEFAULT='acpi=off'")
    assert line.startswith("GRUB_CMDLINE_LINUX_DEFAULT='")
    assert "splash" in line


def test_other_grub_lines_untouched():
    for raw in ("# GRUB_CMDLINE_LINUX_DEFAULT=quiet",
                "GRUB_CMDLINE_LINUX='x'", ""):
        line, hit = panel.add_splash_to_grub_line(raw)
        assert line == raw and hit is False


def test_install_step_installs_plymouth_first():
    src = panel_source.strip_proxy(_src())
    body = src[src.index("def ensure_plymouth_theme"):]
    body = body[:body.index("def restore_plymouth_theme")]
    assert body.index("ensure_plymouth_pkg()") < body.index(
        "if not plymouth_present()")
    assert "ensure_kernel_splash()" in body


# ---------------------------------------------------------------- 面板页重试

def test_panel_page_retries_instead_of_red_error():
    src = _src()
    assert "function panelOfflineTick" in src
    assert "function panelOnline" in src
    assert "panelOfflineTick(e)" in src, "拉不到状态要进重试态（并把错误原文带进去）"
    # 失败不能只是傻等：连续失败要自己重载页面，否则真机上会永远停在「重启中」
    assert "location.reload()" in src, "连续失败要能自愈重载"
    assert "sessionStorage.getItem('fnosTvReloadAt')" in src, "重载要节流，不能变成死循环"
    # 旧的「一失败就写死红字」不能回来
    assert "catch(function(){msg('msg','无法连接面板服务',false);})" not in src


def test_panel_page_reports_recovery():
    src = _src()
    assert "面板正在重启" in src
    assert "面板已恢复连接" in src
    # 恢复后必须把状态样式从「重启中」改回来，不能只改文字
    assert "panelOnline();" in src
