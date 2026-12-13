"""架构第 3 项回归：配置文件只有一个权威副本，镜像只能派生。

规矩（见 app/lib/fntv_contracts/state.py）：
  1. 每份状态只声明一个 canonical；
  2. 镜像由 canonical 派生、只读，读配置必须 canonical → mirror 回退；
  3. 读改写持 state_lock，写盘原子。
"""
import json
import os
import re
import stat
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "lib"))

from fntv_contracts import state as C_STATE   # noqa: E402


def test_declarations_are_unique():
    names = [c.name for c in C_STATE.CONFIGS.values()]
    assert len(names) == len(set(names))
    canon = [c.canonical for c in C_STATE.CONFIGS.values()]
    assert len(canon) == len(set(canon)), "两份状态共用了同一个权威路径"
    # 镜像不能和别的配置的权威路径撞车
    mirrors = [m for c in C_STATE.CONFIGS.values() for m in c.mirrors]
    assert not (set(mirrors) & set(canon))
    for c in C_STATE.CONFIGS.values():
        assert c.writer == "panel", "%s 的写者不止一个：%s" % (c.name, c.writer)


def test_panel_paths_come_from_contracts():
    src = open(os.path.join(ROOT, "app", "server", "panel.py"),
               encoding="utf-8").read()
    assert 'TV_CONF_MIRROR = C_STATE.TV_APPS.mirrors[0]' in src
    assert 'LIVE_SOURCE_MIRROR = C_STATE.LIVE_SOURCE.mirrors[0]' in src
    # 字面路径不许再当代码里的常量（注释里提到路径没关系，漂移的根源是常量）
    for lineno, line in enumerate(src.splitlines(), 1):
        code = line.split("#", 1)[0]
        for path in ("/usr/local/share/fnos-tv/tv_apps.json",
                     "/usr/local/share/fnos-tv/live_source.json"):
            assert path not in code, "panel.py:%d 仍硬编码镜像路径" % lineno


def test_read_falls_back_from_canonical_to_mirror(tmp_path):
    conf = C_STATE.ConfigFile(
        "t_read", str(tmp_path / "canonical.json"),
        mirrors=(str(tmp_path / "mirror.json"),))
    # 只有镜像：仍可读（部署早期只有镜像的老机器）
    conf.mirrors and (tmp_path / "mirror.json").write_text(
        json.dumps({"a": 1}), encoding="utf-8")
    assert conf.read() == {"a": 1}
    # 权威副本出现后以它为准
    (tmp_path / "canonical.json").write_text(json.dumps({"a": 2}), encoding="utf-8")
    assert conf.read() == {"a": 2}
    # 全坏返回 None，交给默认值
    (tmp_path / "canonical.json").write_text("{broken", encoding="utf-8")
    (tmp_path / "mirror.json").write_text("{broken", encoding="utf-8")
    assert conf.read() is None


def test_publish_writes_canonical_then_mirror(tmp_path, monkeypatch):
    conf = C_STATE.ConfigFile(
        "t_pub", str(tmp_path / "etc" / "c.json"),
        mirrors=(str(tmp_path / "share" / "c.json"),), mode=0o600)
    monkeypatch.setitem(C_STATE.CONFIGS, "t_pub", conf)
    written = C_STATE.publish("t_pub", {"v": 1})
    assert len(written) == 2
    modes = [stat.S_IMODE(os.stat(p).st_mode) for p in written]
    assert modes == [0o600, 0o644]
    for p in written:
        assert json.load(open(p, encoding="utf-8")) == {"v": 1}


def test_publish_lock_is_per_name():
    assert C_STATE.state_lock("tv_apps") is C_STATE.state_lock("tv_apps")
    assert C_STATE.state_lock("tv_apps") is not C_STATE.state_lock("screen")


def test_no_second_writer_in_code():
    """配置文件的写操作只能经 state 模块，别的文件不许直接写这些路径。"""
    offenders = []
    for dirpath, _dirs, files in os.walk(os.path.join(ROOT, "app")):
        for fn in files:
            if not fn.endswith(".py") or fn == "state.py":
                continue
            path = os.path.join(dirpath, fn)
            for lineno, line in enumerate(
                    open(path, encoding="utf-8"), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if "publish_mirrors" in line or "C_STATE.publish" in line:
                    continue      # 经契约包的派生路径是允许的
                if not re.search(r"atomic_write\(|open\([^)]*[\"']\w[\"']|json\.dump", line):
                    continue
                if ".json" not in line:
                    continue
                if "fnos-tv" not in line and "tv_apps" not in line \
                        and "live_source" not in line and "voice.json" not in line:
                    continue
                offenders.append("%s:%d %s" % (path, lineno, stripped[:90]))
    assert not offenders, "这些地方在绕过 state 模块写配置：\n%s" % "\n".join(offenders)
