"""开机到桌面之间要先有东西顶着屏幕。

两段空档，两套兜底：
1. 内核起来到 X 起来 —— plymouth 主题（安装时换掉 fnOS 的 portrait）；
2. X 起来到首页画出来 —— 启动器的 BootSplash，画法和主题一致，切过去看不出来。

这里锁住「装得上、卸得干净、接得上」，不依赖真机重启。
"""

import pytest
import ast
import os
import panel_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    if rel.endswith("panel.py"):
        return panel_source.read_all()
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_theme_assets_are_complete():
    d = os.path.join(ROOT, "app", "server", "tv-assets", "plymouth")
    names = os.listdir(d)
    assert "fnos-tv.plymouth" in names
    assert "watermark.png" in names, "two-step 的水印图必须叫 watermark.png"
    frames = [n for n in names if n.startswith("throbber-")]
    assert len(frames) >= 8, "跑马灯至少 8 帧，太少会一顿一顿"
    # 帧名必须连号：two-step 是按序号一直找下一帧的
    nums = sorted(int(n.split("-")[1].split(".")[0]) for n in frames)
    assert nums == list(range(1, len(nums) + 1))


def test_theme_uses_two_step_plugin():
    """用 two-step 而不是 script：script 主题一旦写错，开机就是纯黑，
    而且没法在桌面里预览；two-step 只有配置和图片，出错概率低得多。"""
    conf = _read("app/server/tv-assets/plymouth/fnos-tv.plymouth")
    assert "ModuleName=two-step" in conf
    assert "ImageDir=/usr/share/plymouth/themes/fnos-tv" in conf


def test_install_step_and_uninstall_restore():
    src = _read("app/server/panel.py")
    assert "安装启动画面" in src
    assert "ensure_plymouth_theme" in src
    # 卸载要还原成安装前的主题，不能把 fnOS 的 portrait 顶掉不管
    assert "restore_plymouth_theme()" in src
    assert "plymouth-set-default-theme" in src


def test_bootstrap_logo_ships_to_assets():
    """启动器从 /usr/local/share/fnos-tv/assets 取图，ensure_tv_assets 只拷顶层
    文件——所以启动图必须放在 tv-assets 根目录，不能只放 plymouth/ 子目录。"""
    assert os.path.isfile(os.path.join(ROOT, "app", "server", "tv-assets",
                                       "boot-logo.png"))


def test_launcher_shows_splash_before_webview():
    src = _read("app/server/fnos-tv-launcher.py")
    tree = ast.parse(src)
    names = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
    assert "BootSplash" in names
    main = [n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "main"][0]
    body = ast.get_source_segment(src, main)
    # splash 必须在主窗口之前起来，否则等于没挡住空档
    assert body.index("BootSplash(") < body.index("MainWindow(conf, nas_url)")


def test_splash_does_not_steal_keys():
    """splash 是置顶窗口：它一旦接受焦点，遥控器第一下就丢了。"""
    src = _read("app/server/fnos-tv-launcher.py")
    body = src.split("class BootSplash", 1)[1].split("class MainWindow", 1)[0]
    assert "WA_ShowWithoutActivating" in body
    assert "WA_TransparentForMouseEvents" in body


# ---------------------------------------------------------------- 卸载还原

@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_uninstall_restores_both_paths():
    """两种卸载（保留桌面 / 彻底卸载）都必须还原开机画面。

    真机教训（2026-12-08）：只在 panel.py 的 purge() 里还原，可是应用中心的
    卸载根本不走 panel.py——它走 cmd/uninstall_init 生成的自包含执行器。
    结果 2.1.0 卸载后 /etc/plymouth/plymouthd.conf 仍是 Theme=fnos-tv，
    主题目录随包删掉以后，开机就是一路黑屏。
    """
    src = _read("cmd/uninstall_init")
    assert "restore-boot-splash" in src, "卸载必须生成自包含的还原器"
    assert 'setsid flock' in src, "保留桌面这条路径要脱离终端后台跑还原"
    # 彻底卸载的执行器里也要调它，而且是在装包之前
    assert 'flock -w 900' in src and '${SPLASH_RESTORE}' in src
    pre, runner = src.split("<<RUNNER_EOF", 1)
    assert "restore-boot-splash" in pre
    # 彻底卸载的执行器里，还原要排在卸包之前
    assert runner.index("flock -w 900") < runner.index("systemctl disable lightdm")


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_restore_script_is_valid_bash():
    import subprocess
    import tempfile
    src = _read("cmd/uninstall_init")
    body = src.split("<<'SPLASH_EOF'\n", 1)[1].split("\nSPLASH_EOF", 1)[0]
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False,
                                     encoding="utf-8") as fh:
        fh.write(body)
        path = fh.name
    try:
        rc = subprocess.run(["bash", "-n", path], capture_output=True).returncode
    finally:
        os.unlink(path)
    assert rc == 0
    assert "plymouth-set-default-theme" in body
    assert "portrait" in body, "读不到备份时必须退回 fnOS 自带的 portrait"


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_initramfs_rebuild_is_serialised():
    """安装时的重建和卸载时的还原共用一把锁：并发写 initrd 会写坏。"""
    src = _read("app/server/panel.py")
    assert "PLYMOUTH_LOCK" in src
    for fn in ("def ensure_plymouth_theme", "def restore_plymouth_theme"):
        body = src.split(fn, 1)[1].split("\ndef ", 1)[0]
        # 安装路径用 plymouth_lock(timeout=60)，卸载路径用默认值，都要持锁
        assert "plymouth_lock(" in body, fn + " 必须持锁"
    # 卸载脚本用的是 flock(1)，同一个锁文件
    assert "plymouth.lock" in _read("cmd/uninstall_init")
