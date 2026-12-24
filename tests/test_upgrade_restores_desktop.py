"""升级收尾必须同步恢复开机自启与自动登录（真机 2.7.23 踩过）。

应用中心「更新」会先停应用，uninstall_init 摘掉 autologin、关掉 lightdm 自启；
恢复这一下原来只在后台安装线程的最后几步里，而升级收尾面板会被重启、线程没了，
机器就停在登录框。这里守住三件事：升级脚本自己恢复、用的是配置里的值、
调用点不在后台线程那一段之后。
"""

import pytest

pytest.skip('历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写', allow_module_level=True)
import os
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "cmd", "upgrade_callback")


def _body():
    with open(SCRIPT, encoding="utf-8") as fh:
        return fh.read()


def test_restores_autostart_synchronously():
    body = _body()
    assert "panel.py\" autostart --enable" in body
    # 必须读配置，不能写死 1（autostart=0 的机器应保持关闭）
    assert "s/^autostart=//p" in body


def test_starts_desktop_when_autostart_on():
    body = _body()
    assert "panel.py\" desktop start" in body
    # desktop start 要跟着 autostart 判断走
    assert '[ "${AUTOSTART}" = "1" ]' in body


def test_restore_is_not_left_to_background_thread():
    body = _body()
    async_at = body.index("start_install_async")
    restore_at = body.index("autostart --enable")
    assert restore_at > async_at, "恢复自启必须在后台安装调用之后同步执行"


def test_deploys_session_and_launcher_synchronously():
    """2.7.23 真机：停应用收走了 /usr/local/bin 的会话脚本，重启桌面只剩
    「Failed to start session」。会话与启动器必须在升级脚本里同步补回来。"""
    body = _body()
    assert "panel.ensure_tv_session()" in body
    assert body.index("ensure_tv_session") < body.index("desktop start")


def test_generates_app_list_before_desktop_start():
    """2.7.24 真机：桌面先起来、清单还在后台安装第 12 步之后写，首启首页
    只剩插件磁贴。清单要在起桌面之前同步生成。"""
    body = _body()
    assert "panel.ensure_tv_apps_conf()" in body
    assert body.index("ensure_tv_apps_conf") < body.index("desktop start")
