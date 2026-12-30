# -*- coding: utf-8 -*-
"""按键入口契约：**每一个**能处理按键的地方，都必须对音量键明确表态。

## 这条测试在防什么

音量键在这套桌面里坏了四次，四次都是同一个病：新增了一个「能收按键的进程/控件」，
而音量没有被顺手接过去 —— 一旦那个入口的默认动作是「吞掉」（本项目里普遍如此，
为了拦住方向键），用户看到的就是「按了完全没反应」，且不报错、不提示。

历史上具体踩过的：
- 直播原生窗口：`eventFilter` 无条件 return True，音量分支只有裸 `return`；
- 原生播放器：`handle_key` 用了 PyQt6 里不存在的 `Key_AudioVolume*`；
- 原生播放器：python-xlib 抓键在真机上（没装 Xlib）从来没生效过。

所以这里不测「某个函数怎么实现」，而是测**覆盖面**：
1. 源码里所有 eventFilter / on_key / handle_key / keyPressEvent 都必须出现在下面的
   清单里 —— 新增一个入口就会红，逼着人来这里回答「音量归谁管」；
2. 除了白名单里那几个「明确不归它管」的，每个入口的函数体都必须提到音量
   （调 tv_volume、转给 _handle_key、或者转给 on_key）。

## 怎么加新入口

先问一句：这个入口收到音量键时应该发生什么？
- 该生效 → 在函数体里调 tv_volume.step()（或转给它）；
- 不该生效 → 加进 EXEMPT，并写清理由（这就是本次评审要看的那个决定）。
"""
import re
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[3] / "app" / "server"
ENTRIES = ("eventFilter", "on_key", "handle_key", "keyPressEvent")

# 已经存在的「按键入口」全集。新增任何一个都会让 test_no_new_entry_point 变红。
EXPECTED = {
    ("fnos-tv-launcher.py", "eventFilter"),
    ("fnos-tv-launcher.py", "keyPressEvent"),
    ("tv_pointer_click.py", "eventFilter"),   # 只处理鼠标左键，不消费键盘
    ("live_native.py", "eventFilter"),
    ("live_native.py", "keyPressEvent"),
    ("live_native.py", "on_key"),
}

# 白名单：这些入口**故意**不处理音量，理由必须能说服人。
EXEMPT = {
    ("fnos-tv-launcher.py", "keyPressEvent"):
        "MainWindow 空实现，按键统一走 eventFilter -> _handle_key -> Action.VOLUME_*",
    ("tv_pointer_click.py", "eventFilter"):
        "统一点击分发器只处理鼠标左键 MouseButtonPress，不消费键盘事件",
}

# 函数体里出现任意一个，就算「对音量有表态」。
MARKERS = ("tv_volume", "_volume_up", "_volume_down", "_volume_mute",
           "VOLUME", "_handle_key", "self.on_key")


def _scan():
    """返回 [(文件名, 函数名, 起始行号, 函数体源码)]。"""
    found = []
    for path in sorted(SERVER.glob("*.py")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"^(\s*)def (%s)\s*\(" % "|".join(ENTRIES), line)
            if not m:
                continue
            indent = len(m.group(1))
            body = []
            for nxt in lines[i + 1:]:
                stripped = nxt.strip()
                if stripped and not stripped.startswith("#"):
                    here = len(nxt) - len(nxt.lstrip())
                    if here <= indent:
                        break
                body.append(nxt)
            found.append((path.name, m.group(2), i + 1, "\n".join(body)))
    return found


def test_no_new_entry_point_without_a_volume_decision():
    """新增按键入口必须来这里登记 —— 否则「谁都能忘」的病会再来一次。"""
    found = {(name, func) for name, func, _line, _body in _scan()}
    unknown = found - set(EXPECTED)
    assert not unknown, (
        "发现未登记的按键入口：%s\n"
        "请在 test_key_entry_contract.py 里回答：它收到音量键时该怎样？"
        "该生效就调 tv_volume.step()，不该生效就写进 EXEMPT 并说明理由。"
        % sorted(unknown))
    missing = set(EXPECTED) - found
    assert not missing, "清单里登记了、源码里已经找不到（改名/删除？）：%s" % sorted(missing)


def test_every_entry_point_states_its_volume_ownership():
    for name, func, line, body in _scan():
        if (name, func) in EXEMPT:
            continue
        assert any(marker in body for marker in MARKERS), (
            "%s:%d %s() 没有对音量表态。\n"
            "这个入口收到 Key_VolumeUp 会怎样？不会有人替你处理 —— 历史上四次"
            "「音量失效」都是这么来的。" % (name, line, func))


def test_volume_implementation_lives_in_exactly_one_place():
    """pactl 的「调音量」只许出现在 tv_volume.py。

    这条是「一个实现」的守门员：任何一处把 pactl 抄回去，两份就会开始漂移，
    然后用户又来说「音量又不好使了」。

    两处例外，都是**非音量键路径**，已在下面写明理由，并限死条数 —— 数量一变
    就要重新评审，不能悄悄长大。
    """
    allowed = {
        # 桌面声音开关（装/开桌面时用一次）；已随音频模块拆到 panel_audio.py
        "panel_audio.py": 1,
        # 音频输出自动切换（已拆到 fnos_tv_launcher_audio.py）：挑对 sink 后
        # 如果它是静音/0 音量，补一个可听值。这是"选输出设备"的收尾，不是
        # 音量键路径，目标也是具体 sink 不是默认 sink。
        "fnos_tv_launcher_audio.py": 1,
        "tv_volume.py": None,       # 唯一实现在这里，不限
    }
    problems = []
    for path in sorted(SERVER.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        count = text.count("set-sink-volume") + text.count("get-sink-volume")
        if not count:
            continue
        limit = allowed.get(path.name, 0)
        if limit is None or count <= limit:
            continue
        problems.append("%s: %d 处（上限 %s）" % (path.name, count, limit))
    assert not problems, "音量实现又分散了：%s" % problems


def test_launcher_grabs_volume_keys_at_session_scope():
    """启动器必须真的把抓键启动起来，而且只启动一次。

    只写一个 Hotkeys 类却没人调用，是本次重构最容易犯的错（也是 python-xlib
    那套的老路：代码在，永不执行）。
    """
    src = (SERVER / "fnos-tv-launcher.py").read_text(encoding="utf-8")
    assert "tv_volume.Hotkeys()" in src
    assert src.count("_volume_hotkeys_start(") == 2      # 定义 + 调用
    assert "hotkeys.poll()" in src


def test_grab_failure_is_logged_not_silent():
    """抓不到键必须留日志：否则以后又是「按了没反应，谁也不知道为什么」。"""
    src = (SERVER / "fnos-tv-launcher.py").read_text(encoding="utf-8")
    i = src.index("def _volume_hotkeys_start")
    body = src[i:i + 1600]
    assert "全局抓取失败" in body


def test_missing_volume_module_does_not_kill_the_desktop():
    """tv_volume.py 没部署成功时，启动器必须还能起来。

    这是个**新增的独立文件**，它要是裸 `import`，升级时那一拷贝失败了
    （权限 / 磁盘满 / 文件被锁），启动器就 ImportError 直接退出 —— 电视
    黑在那儿，而病因只是一个音量键。代价完全不对等，所以必须是软导入 +
    替身。这里锁两件事：导入在 try 里、替身覆盖了调用点用到的全部 API。
    """
    src = (SERVER / "fnos-tv-launcher.py").read_text(encoding="utf-8")
    assert "class _NoVolume" in src, "缺少 tv_volume 缺失时的替身"
    i = src.index("class _NoVolume")
    # 用带缩进的 `try:\n    import tv_volume` 定位真正的导入语句：
    # 替身的文档里也写着「裸 import tv_volume」，用裸字符串会切到那句注释上。
    j = src.index("try:\n    import tv_volume", i)
    stub = src[i:j]
    # 调用点用到的 API（grep 'tv_volume\.' 得出），替身必须都有
    for api in ("STEP", "available", "pct", "set_pct", "muted", "toggle_mute",
                "step", "persist_path", "saved", "save", "restore", "Hotkeys"):
        assert api in stub, "替身缺 %s：漏一个就是 AttributeError → qFatal" % api
    # 导入必须包在 try 里，且失败时落到替身
    k = src.index("try:\n    import tv_volume")
    assert "except Exception" in src[k:k + 400]
    assert "_NoVolume()" in src[k:k + 600]


@pytest.mark.parametrize("page", ["home", "list"])
def test_route_table_still_maps_volume_keys(tvmod, page):
    """抓键失败时的兜底：路由表这三格必须还在。"""
    Qt = tvmod.Qt
    assert tvmod.route_key(page, Qt.Key.Key_VolumeUp) is tvmod.Action.VOLUME_UP
    assert tvmod.route_key(page, Qt.Key.Key_VolumeDown) is tvmod.Action.VOLUME_DOWN
    assert tvmod.route_key(page, Qt.Key.Key_VolumeMute) is tvmod.Action.VOLUME_MUTE
