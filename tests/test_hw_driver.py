#!/usr/bin/env python3
# coding: utf-8
"""hw_driver.py 的单元测试。

跑法（两种都行）：
    python3 tests/test_hw_driver.py
    python3 -m pytest tests/test_hw_driver.py -q

测试刻意不碰真机硬件：凡是「探测 / 装包」的地方一律注入假实现，只验证**判定
逻辑**与**备份回滚的原子性**。真机那一层由面板实测覆盖（见 docs/ 里的记录）。
"""

import os
import panel_source
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))

import hw_driver as hw                                    # noqa: E402

GOOD = b"good-driver-bytes"
BAD = b"bad-driver-bytes"


# ------------------------------------------------------------------ 工具

class _Tmp:
    """临时目录 + 把 hw_driver 的数据目录指过去，测完还原。"""

    def __enter__(self):
        self.path = tempfile.mkdtemp(prefix="hwd-test-")
        self._old_var = hw.VAR_DIR
        hw.VAR_DIR = self.path
        hw.invalidate_cache()
        return self

    def __exit__(self, *exc):
        hw.VAR_DIR = self._old_var
        hw.invalidate_cache()
        shutil.rmtree(self.path, ignore_errors=True)
        return False


def _fake_probe(driver_path):
    """按文件内容判断健康的假探测：内容 == GOOD 才算好。

    这比「返回固定字典」更接近真实：回滚到底有没有把文件写回去，由它说了算。
    """
    def _probe():
        try:
            with open(driver_path, "rb") as fh:
                data = fh.read()
        except OSError:
            data = b""
        ok = data == GOOD
        return {
            "ok": ok,
            "reason": "硬解可用" if ok else "驱动损坏",
            "va": "1.17", "vendor": "fake", "package": "",
            "driver": driver_path,
            "entrypoints": [{"name": os.path.basename(driver_path),
                             "path": driver_path, "size": len(data), "md5": "",
                             "entrypoints": ["1_17"], "compatible": True,
                             "used": True}],
            "pkgs": {}, "tampered": {}, "vendor_kind": "intel", "pkg": "",
            "missing_pkgs": [], "log": "", "key_lines": [],
        }
    return _probe


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


# ------------------------------------------------------------ 入口点兼容判定

def test_compatible_rules():
    """驱动入口点与 libva 版本的兼容判定。

    这张表就是真机事故的抽象：飞牛把 36MB 的私有驱动（只导出 1_25）盖到系统
    目录上，而 libva 是 1.17 —— libva 从 __vaDriverInit_1_17 一路退到 1_0 全
    落空，va_openDriver() 返回 -1，播放器静默软解。
    """
    cases = [
        (["1_17"], "1.17", True),      # 正好对上
        (["1_12"], "1.17", True),      # 比 libva 旧：会被退到
        (["1_20"], "1.17", False),     # 比 libva 新：全部落空（事故现场）
        (["1_25"], "1.17", False),     # 飞牛私有驱动
        (["1_0", "1_25"], "1.17", True),   # 有一个能用就行
        (["0_31"], "1.17", True),      # 低 major 也会被退到
        ([], "1.17", False),           # 一个都没有
        (["1_17"], "", None),          # libva 版本读不出来 → 不下结论
        (["bad-token"], "1.17", False),
    ]
    for eps, va, want in cases:
        got = hw._compatible(eps, va)
        assert got == want, "入口点 %s vs libva %s：期望 %s，实际 %s" % (eps, va, want, got)


def test_explain_names_the_real_file():
    """原因说明必须点名 libva 真正打开的那个文件，不能按文件名张冠李戴。

    /usr/lib 和 /tmp 下可能各有一份同名驱动，入口点完全不同；只按 basename 找
    就会把「正常那份」的入口点安到「坏的那份」头上，结论直接说反。
    """
    video = {
        "va": "1.17.0",
        "log": "libva info: VA-API version 1.17.0\n"
               "libva error: /tmp/baddrv/iHD_drv_video.so has no function __vaDriverInit_1_0\n",
        "entrypoints": [
            {"name": "iHD_drv_video.so", "path": "/usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so",
             "entrypoints": ["1_17"]},
            {"name": "iHD_drv_video.so", "path": "/tmp/baddrv/iHD_drv_video.so",
             "entrypoints": ["1_20"]},
        ],
        "sub_error": "vaInitialize 失败 rc=-1",
    }
    reason, key = hw._explain_va_failure(video)
    assert "1_20" in reason, "应指向坏的那份驱动的入口点 1_20，实际：%s" % reason
    assert "1_17" not in reason, "不该把同名正常文件的入口点混进来：%s" % reason
    assert any("has no function" in ln for ln in key), "必须保留 libva 原文"


def test_key_lines_extracted_from_libva_log():
    """从 libva 日志里只挑关键行，别把 "libva info:" 那堆噪音也丢给用户。"""
    log = ("libva info: VA-API version 1.17.0\n"
           "libva info: Trying to open /x/iHD_drv_video.so\n"
           "libva error: /x/iHD_drv_video.so has no function __vaDriverInit_1_0\n"
           "libva info: va_openDriver() returns -1\n")
    lines = hw._libva_key_lines(log)
    assert len(lines) == 1, lines
    assert "has no function" in lines[0], lines


def test_explain_falls_back_without_log():
    """libva 没给日志时不能编原因，要如实说「没有具体原因」。"""
    reason, key = hw._explain_va_failure({"log": "", "va": "", "sub_error": ""})
    assert "没有给出具体原因" in reason, reason
    assert key == []


# ------------------------------------------------------------ 备份 / 回滚

def test_snapshot_and_rollback_roundtrip():
    """备份→改坏→回滚，文件必须逐字节还原，并且回滚后要真的复检。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, GOOD)
        probe = _fake_probe(drv)
        bid = hw.snapshot(probe(), tag="ok")
        assert bid, "健康状态必须能建立备份"

        _write(drv, BAD)
        hw.video_probe = probe                     # 回滚后的复检也走假探测
        ok, msg = hw.rollback()
        assert ok, "回滚应当成功：%s" % msg
        with open(drv, "rb") as fh:
            assert fh.read() == GOOD, "文件没有还原成备份里的内容"


def test_rollback_without_backup_fails():
    """没有备份时必须明确失败，不能假装成功。"""
    with _Tmp():
        ok, msg = hw.rollback()
        assert ok is False
        assert "没有可用" in msg, msg


def test_broken_backup_never_used_for_rollback():
    """坏状态的存档绝不能参与回滚——从坏的地方退回更坏的地方毫无意义。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, BAD)
        probe = _fake_probe(drv)
        bid = hw.snapshot(probe(), tag="broken")
        assert bid
        assert [b for b in hw.list_backups() if b["tag"] == "ok"] == []
        ok, msg = hw.rollback()
        assert ok is False, "只有 broken 存档时不许回滚"
        assert "没有可用" in msg


def test_ensure_baseline_is_idempotent():
    """已经有 ok 备份时不要重复备份（一份 14MB，升级一次就多一份）。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, GOOD)
        probe = _fake_probe(drv)
        first = hw.ensure_baseline(probe())
        assert first
        second = hw.ensure_baseline(probe())
        assert second == "", "已有健康备份时不该再建"
        assert len([b for b in hw.list_backups() if b["tag"] == "ok"]) == 1


def test_prune_keeps_only_latest_good():
    """ok 备份只留 KEEP_GOOD 份，broken 存档只留 1 份，避免把数据目录塞满。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, GOOD)
        probe = _fake_probe(drv)
        for _ in range(hw.KEEP_GOOD + 2):
            hw.snapshot(probe(), tag="ok")
        for _ in range(3):
            hw.snapshot(probe(), tag="broken")
        hw._prune()
        good = [b for b in hw.list_backups() if b["tag"] == "ok"]
        broken = [b for b in hw.list_backups() if b["tag"] != "ok"]
        assert len(good) == hw.KEEP_GOOD, "ok 备份应保留 %d 份，实际 %d" % (
            hw.KEEP_GOOD, len(good))
        assert len(broken) == 1, "broken 存档应只留 1 份，实际 %d" % len(broken)


# ---------------------------------------------------- 修复路径的先后顺序

def test_install_prefers_local_backup_over_apt():
    """修驱动必须先试本地备份，不能动不动就联网 apt。

    这既是「断网也能修」的要求，也是「不打断用户正在播放」的考虑——apt 重装
    驱动会牵动一堆依赖，能不动就不动。
    """
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, GOOD)
        probe = _fake_probe(drv)
        hw.snapshot(probe(), tag="ok")             # 先有基线
        _write(drv, BAD)                           # 再被「系统升级」覆盖

        def _boom(*_a, **_k):
            raise AssertionError("有本地备份时不该走 apt")

        old_re, old_in = hw._apt_reinstall, hw._apt_install
        hw._apt_reinstall, hw._apt_install = _boom, _boom
        hw.video_probe = probe
        try:
            ok, msg = hw.install_video(probe())
        finally:
            hw._apt_reinstall, hw._apt_install = old_re, old_in
        assert ok is True, "应当用本地备份修好：%s" % msg
        assert "本地备份" in msg, msg
        with open(drv, "rb") as fh:
            assert fh.read() == GOOD, "文件没被修复"


def test_install_reports_unknown_vendor_instead_of_guessing():
    """认不出显卡厂商时不许瞎装包，要如实报「不知道该装哪个」。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, BAD)
        video = _fake_probe(drv)()
        video["vendor_kind"] = "unknown"
        video["pkg"] = ""

        def _boom(*_a, **_k):
            raise AssertionError("厂商未知时不该调用 apt")

        old_re, old_in = hw._apt_reinstall, hw._apt_install
        hw._apt_reinstall, hw._apt_install = _boom, _boom
        try:
            ok, msg = hw.install_video(video)
        finally:
            hw._apt_reinstall, hw._apt_install = old_re, old_in
        assert ok is False
        assert "不知道该装哪个" in msg, msg


def test_install_healthy_is_noop_and_creates_baseline():
    """本来就正常时不该动手，但要顺手建立备份基线。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, GOOD)
        probe = _fake_probe(drv)

        def _boom(*_a, **_k):
            raise AssertionError("健康状态下不该执行任何写操作")

        old_re = hw._apt_reinstall
        hw._apt_reinstall = _boom
        try:
            ok, msg = hw.install_video(probe())
        finally:
            hw._apt_reinstall = old_re
        assert ok is True
        assert "本来就正常" in msg, msg
        assert len([b for b in hw.list_backups() if b["tag"] == "ok"]) == 1


# ------------------------------------------------------------ 缓存

def test_detect_cache_and_force():
    """体检结果要缓存（面板每 6 秒拉一次，不能每次都跑 dpkg），force 要绕过。"""
    calls = {"v": 0, "a": 0}

    def v():
        calls["v"] += 1
        return {"ok": True, "reason": "ok"}

    def a():
        calls["a"] += 1
        return {"ok": True, "reason": "ok"}

    old_v, old_a = hw.video_probe, hw.audio_probe
    hw.video_probe, hw.audio_probe = v, a
    hw.invalidate_cache()
    try:
        d1 = hw.detect()
        assert calls["v"] == 1 and d1["cached"] is False
        d2 = hw.detect()
        assert calls["v"] == 1, "第二次应当命中缓存"
        assert d2["cached"] is True
        d3 = hw.detect(force=True)
        assert calls["v"] == 2, "force 必须绕过缓存"
        assert d3["cached"] is False
    finally:
        hw.video_probe, hw.audio_probe = old_v, old_a
        hw.invalidate_cache()


def test_repair_returns_明细与汇总():
    """repair() 要把视频/音频两项结论都带回来，且整体 ok 是两者相与。"""
    with _Tmp() as tmp:
        drv = os.path.join(tmp.path, "iHD_drv_video.so")
        _write(drv, GOOD)
        probe = _fake_probe(drv)
        old_v, old_a = hw.video_probe, hw.audio_probe
        old_in = hw.install_audio
        hw.video_probe = probe
        hw.audio_probe = lambda: {"ok": True, "reason": "声卡正常"}
        hw.install_audio = lambda audio=None: (True, "音频正常")
        try:
            ok, msg, details = hw.repair()
        finally:
            hw.video_probe, hw.audio_probe, hw.install_audio = old_v, old_a, old_in
            hw.invalidate_cache()
        assert ok is True
        assert [d[0] for d in details] == ["视频", "音频"]
        assert "音频正常" in msg


# ------------------------------------------------------------ 面板侧约定

def test_panel_step_never_blocks_install():
    """安装流程里的驱动自检必须永远返回 True。

    驱动修不好不该让整个桌面安装判失败——那样用户连桌面都没了。这条不变式
    一旦破了，一次网络抖动就能把用户挡在图形界面之外。
    """
    tmp = tempfile.mkdtemp(prefix="hwd-panel-")
    old_var = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    sys.path.insert(0, os.path.join(ROOT, "app", "server"))
    try:
        import panel
        # ① 模块缺失
        old = panel.hw_driver
        panel.hw_driver = None
        assert panel.ensure_hw_drivers() is True
        panel.hw_driver = old
        # ② 检测抛异常
        class _Boom:
            @staticmethod
            def detect(force=False):
                raise RuntimeError("模拟探测崩溃")
        panel.hw_driver = _Boom
        assert panel.ensure_hw_drivers() is True
        panel.hw_driver = old
    finally:
        if old_var is None:
            os.environ.pop("TRIM_PKGVAR", None)
        else:
            os.environ["TRIM_PKGVAR"] = old_var
        shutil.rmtree(tmp, ignore_errors=True)


def test_panel_step_tolerates_repair_failure():
    """检测到了问题、但修复也失败时，安装流程同样不能判失败。

    这是上一条的另一半：只测「模块缺失 / 探测抛异常」还不够，真正会走到的是
    「检测出不健康 → 去修 → 修也失败」这条路。这里要是 return False，
    一次断网就能让整个桌面安装失败，用户连图形界面都进不去。
    """
    tmp = tempfile.mkdtemp(prefix="hwd-panel2-")
    old_var = os.environ.get("TRIM_PKGVAR")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "fnos-desktop")
    sys.path.insert(0, os.path.join(ROOT, "app", "server"))
    try:
        import panel

        class _Bad:
            @staticmethod
            def detect(force=False):
                return {"ok": False,
                        "video": {"ok": False, "reason": "驱动坏了"},
                        "audio": {"ok": False, "reason": "声卡没认出来"}}

            @staticmethod
            def install_video(video=None):
                return False, "装不上"

            @staticmethod
            def install_audio(audio=None):
                return False, "装不上"

            @staticmethod
            def ensure_baseline(video):
                return ""

            @staticmethod
            def invalidate_cache():
                pass

        old = panel.hw_driver
        panel.hw_driver = _Bad
        try:
            assert panel.ensure_hw_drivers() is True, \
                "修复失败也不能让安装流程失败"
        finally:
            panel.hw_driver = old
    finally:
        if old_var is None:
            os.environ.pop("TRIM_PKGVAR", None)
        else:
            os.environ["TRIM_PKGVAR"] = old_var
        shutil.rmtree(tmp, ignore_errors=True)


def test_panel_shows_libva_log_in_its_own_node():
    """libva 原文必须写在独立节点里，不能和操作结果抢同一个 div。

    这曾经是个真 bug：hwLoad 先 hwRender、紧接着 hwAction，两者都往 #hwmsg
    写；hwAction 又会把「上一次操作结果」重新贴上去，于是每次渲染，失败证据
    都被那条旧提示盖掉——面板上永远看不到 libva 到底说了什么。现在原文走
    #hwraw，操作结果走 #hwmsg，两边互不干扰。
    """
    src = panel_source.read_all()
    assert 'id="hwraw"' in src, "面板里缺少 #hwraw 节点"
    start = src.index("function hwRender(")
    end = src.index("function hwAction(")
    body = src[start:end]
    assert "#hwraw" in body, "hwRender 没有渲染 libva 原文"
    # 只认真正的写入调用；注释里提一嘴 #hwmsg 是允许的（那正是解释为什么要分家）
    assert "msg('hwmsg'" not in body and '$(\'hwmsg\')' not in body, \
        "hwRender 又去写 #hwmsg 了，会和 hwAction 抢节点，失败证据会被覆盖"
    # 操作结果得带时间戳，否则「上次修好了」会跟「现在还是红的」自相矛盾
    act = src[src.index("function hwAction("):src.index("function hwLoad(")]
    assert "st.ts" in act, "hwAction 的输出没带时间戳"


def main():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:                  # noqa: BLE001
            failed += 1
            print("FAIL %-52s %r" % (name, exc))
        else:
            print("ok   %s" % name)
    print("\n%d/%d 通过" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())


def test_pkg_tampered_ignores_dpkg_warnings(monkeypatch):
    """dpkg -V 的权限警告不能当成「驱动文件被第三方替换」。"""
    out = ("dpkg: 警告: 无法打开配置文件 /var/lib/fnos-desktop/home/.dpkg.cfg "
           "以便读取：权限不够\n"
           "??5??????   /usr/lib/x86_64-linux-gnu/dri/i965_drv_video.so\n")
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=60, env=None: (0, out))
    got = hw._pkg_tampered("i965-va-driver")
    assert got == ["??5??????   /usr/lib/x86_64-linux-gnu/dri/i965_drv_video.so"], got


def test_package_mode_detects_bundled_audio_tools(tmp_path, monkeypatch):
    """包用户模式看随包 aplay/amixer，不能因为宿主没装 alsa-utils 就判音频坏。"""
    vendor = tmp_path / "vendor"
    (vendor / "bin").mkdir(parents=True)
    for tool in ("aplay", "amixer"):
        p = vendor / "bin" / tool
        p.write_text("#!/bin/sh\n")
        p.chmod(0o755)
    monkeypatch.setenv("FNOS_TV_PACKAGE_MODE", "1")
    monkeypatch.setenv("FNOS_TV_VENDOR", str(vendor))
    assert hw._package_mode() is True
    assert hw._vendor_tool("aplay") == str(vendor / "bin" / "aplay")
    assert hw._vendor_tool("amixer") == str(vendor / "bin" / "amixer")
    assert hw._vendor_tool("missing") == ""
    monkeypatch.setenv("FNOS_TV_PACKAGE_MODE", "0")
    assert hw._package_mode() is False
