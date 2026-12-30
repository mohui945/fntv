"""装完就是电视：默认开机自启，不需要用户再去面板点一次「启动」。

电视盒子没有键鼠，装完停在登录界面或命令行等于不可用。这里锁住三条：
1. DEFAULTS 里 autostart 默认开启；
2. 向导字段默认开启（安装页与设置页都一致）；
3. 安装回调在向导没给值时按「开启」落盘。
"""

import pytest
import json
import os
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    if rel.endswith("panel.py"):
        return panel_source.read_all()
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_defaults_enable_autostart():
    src = _read("app/server/panel.py")
    assert '"autostart": "1"' in src, "DEFAULTS 里 autostart 必须默认开启"


def test_wizards_default_autostart_on():
    for rel in ("wizard/install", "wizard/config"):
        steps = json.loads(_read(rel))
        items = {it["field"]: it for step in steps for it in step["items"]
                 if it.get("field")}
        assert items["wizard_autostart"]["initValue"] == "true", rel


def test_install_callback_falls_back_to_on():
    src = _read("cmd/install_callback")
    assert '${wizard_autostart:-1}' in src, "安装回调缺省值必须是 1"


def test_install_starts_desktop_only_when_enabled():
    src = panel_source.strip_proxy(_read("app/server/panel.py"))
    body = src.split("def install_now():", 1)[1].split("\ndef cmd_purge_plan", 1)[0]
    # 关掉自启时不能重启 lightdm（会把显示器抢过去停在登录界面）
    assert 'if conf["autostart"] == "1":' in body
    assert 'run(["systemctl", "stop", "lightdm"]' in body
    # 而开了自启就必须验到桌面进程，不能只发个 restart 就当成功了：
    # 2.2.0 装机真机停在登录框，日志里却写着「全部完成」。
    assert "wait_desktop_up(user)" in body
    assert "桌面已启动并接管显示器" in body


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_install_callback_initializes_wizard_user_before_logging():
    """CLI/无人值守安装不传向导变量，set -u 下不能引用未定义的 wizard_user。"""
    src = _read("cmd/install_callback")
    init = src.index('wizard_user="${wizard_user:-}"')
    use = src.index("沿用 user=")
    assert init < use


def test_wizards_are_package_user_only_without_legacy_fields():
    """应用中心向导不能继续展示已废弃的 root/LightDM/桌面用户名选项。"""
    for rel in ("wizard/install", "wizard/config"):
        steps = json.loads(_read(rel))
        fields = {it.get("field") for step in steps for it in step["items"]
                  if it.get("field")}
        assert "wizard_audio" in fields
        assert "wizard_autostart" in fields
        for legacy in ("wizard_user", "wizard_root_login", "wizard_stop_deps"):
            assert legacy not in fields, rel
    uninstall = json.loads(_read("wizard/uninstall"))
    items = {it.get("field"): it for step in uninstall for it in step["items"]
             if it.get("field")}
    # 卸载向导默认清理；升级不展示向导（wizard_action 为空）时 uninstall_callback 保留数据。
    assert set(items) == {"wizard_action"}
    assert items["wizard_action"].get("initValue") == "clean"
    values = {o.get("value") for o in items["wizard_action"].get("options", [])}
    assert values == {"clean", "keep"}
