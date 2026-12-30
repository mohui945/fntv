"""文件管理后端（8768）纯逻辑回归测试：分类、路径安全、目录列举。

不联网：安装链路只测本机前置校验；应用中心调用在真机安装验证阶段核对。
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
FILES_SERVER = REPO / "app" / "www" / "files" / "server.py"


def _load():
    spec = importlib.util.spec_from_file_location("tv_files_server", FILES_SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tv_files_server"] = mod
    spec.loader.exec_module(mod)
    return mod


fs = _load()


def test_kind_classification():
    assert fs.kind_of("a.mp4", False) == "video"
    assert fs.kind_of("b.flac", False) == "audio"
    assert fs.kind_of("c.JPG", False) == "image"
    assert fs.kind_of("d.fpk", False) == "fpk"
    assert fs.kind_of("e.txt", False) == "other"
    assert fs.kind_of("dir", True) == "dir"


def test_ext_of():
    assert fs.ext_of("movie.MKV") == "mkv"
    assert fs.ext_of("noext") == ""


def test_safe_resolve_inside_root(tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setattr(fs, "ROOTS", [os.path.realpath(root)])
    sub = tmp_path / "sub"
    sub.mkdir()
    target = fs.safe_resolve(str(sub))
    assert target == os.path.realpath(str(sub))


def test_safe_resolve_rejects_dotdot(tmp_path, monkeypatch):
    monkeypatch.setattr(fs, "ROOTS", [os.path.realpath(str(tmp_path))])
    assert fs.safe_resolve(str(tmp_path) + "/../../etc") is None
    assert fs.safe_resolve("") is None
    assert fs.safe_resolve("/") is None
    assert fs.safe_resolve("/etc/passwd") is None


def test_list_dir_order_and_hidden(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.mp3").write_bytes(b"1")
    (tmp_path / "b.png").write_bytes(b"2")
    (tmp_path / ".hidden").write_bytes(b"3")
    (tmp_path / ".hidden-dir").mkdir()
    monkeypatch.setattr(fs, "ROOTS", [os.path.realpath(str(tmp_path))])

    parent, entries = fs.list_dir(str(tmp_path))
    names = [e["name"] for e in entries]
    assert ".hidden" not in names and ".hidden-dir" not in names
    # 目录排在文件前面
    assert names[0] == "sub"
    by_kind = {e["name"]: e["kind"] for e in entries}
    assert by_kind["a.mp3"] == "audio"
    assert by_kind["b.png"] == "image"


def test_name_key_case_insensitive():
    assert fs._name_key("Photos") == fs._name_key("photos")


def test_list_dir_same_group_locale_order(tmp_path, monkeypatch):
    for n in ["zebra", "apple", "Mango"]:
        (tmp_path / n).mkdir()
    monkeypatch.setattr(fs, "ROOTS", [os.path.realpath(str(tmp_path))])
    _parent, entries = fs.list_dir(str(tmp_path))
    names = [e["name"] for e in entries]
    assert names == sorted(names, key=fs._name_key)


def test_personal_root_prefers_vol1_uid(tmp_path, monkeypatch):
    (tmp_path / "vol1" / "1000").mkdir(parents=True)
    (tmp_path / "vol2" / "1000").mkdir(parents=True)
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    root = fs.personal_root(str(tmp_path))
    assert root == os.path.realpath(str(tmp_path / "vol1" / "1000"))


def test_personal_root_none_when_missing(tmp_path, monkeypatch):
    (tmp_path / "vol1" / "1000").mkdir(parents=True)
    monkeypatch.setattr(os, "getuid", lambda: 9999)
    assert fs.personal_root(str(tmp_path)) is None


def test_list_dir_rejects_symlink_escape(tmp_path, monkeypatch):
    secret = tmp_path.parent / "secret_dir"
    secret.mkdir(exist_ok=True)
    link = tmp_path / "escape"
    try:
        os.symlink(str(secret), str(link))
    except OSError:
        pytest.skip("当前环境不支持软链")
    monkeypatch.setattr(fs, "ROOTS", [os.path.realpath(str(tmp_path))])
    parent, entries = fs.list_dir(str(tmp_path))
    assert all(e["name"] != "escape" for e in entries)


def test_install_rejects_non_fpk(tmp_path):
    bad = tmp_path / "readme.txt"
    bad.write_text("x")
    with pytest.raises(fs.AppCenterError) as ei:
        fs.install_fpk(str(bad))
    assert ei.value.kind == "bad_package"


def test_install_rejects_non_regular(tmp_path):
    d = tmp_path / "dir.fpk"
    d.mkdir()
    with pytest.raises(fs.AppCenterError) as ei:
        fs.install_fpk(str(d))
    assert ei.value.kind == "bad_package"


def test_install_body_matches_web_ui_shape(tmp_path, monkeypatch):
    """安装请求体必须与 Web UI 一致：卷号放在 systemParameters.dataVolumeId。"""
    pkg = tmp_path / "demo.fpk"
    pkg.write_bytes(b"x" * 100)
    seen = {}

    def fake_ac(method, path, data=None, timeout=None):
        if path.endswith("/download/task"):
            return {"downloadTaskId": "file_1"}
        if "/download/status" in path:
            return {"data": {"status": 2, "appName": "demo", "version": "1.0.0",
                             "packageType": "path"}}
        if "/install/info" in path:
            return {"code": 0, "data": {"hasWizard": False, "hasLicense": False}}
        if "/sysconfig" in path:
            return {"data": {"downloadAndInstallVolumeID": 1}}
        if path.endswith("/install/task"):
            seen.update(data)
            return {"code": 0, "data": {"taskId": "t1"}}
        raise AssertionError(path)

    monkeypatch.setattr(fs, "ac_request", fake_ac)
    monkeypatch.setattr(fs.time, "sleep", lambda *_: None)
    res = fs.install_fpk(str(pkg))

    assert res["taskId"] == "t1"
    assert seen["appName"] == "demo" and seen["version"] == "1.0.0"
    assert seen["packageType"] == "path"
    sp = seen["systemParameters"]
    assert sp["dataVolumeId"] == 1 and sp["agreedToProtocol"] is True
    assert sp["immediateStart"] is True
    # 顶层不能带 path / 卷号：后端只认 systemParameters 里的 dataVolumeId
    assert "path" not in seen and "dataVolumeId" not in seen and "volumeID" not in seen


def test_group_roots_excludes_personal_and_splits_by_mount(tmp_path, monkeypatch):
    p = tmp_path / "vol1" / "1000"
    p.mkdir(parents=True)
    e1 = tmp_path / "vol02" / "1000-0-abc"
    e1.mkdir(parents=True)
    e2 = tmp_path / "vol2" / "影视大全"
    e2.mkdir(parents=True)
    d1 = tmp_path / "vol3" / "USB"
    d1.mkdir(parents=True)
    d_normal = tmp_path / "vol3" / "1000"
    d_normal.mkdir(parents=True)
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    root = str(tmp_path)
    pr = fs.personal_root(root)
    roots = [os.path.realpath(str(x)) for x in (p, e1, e2, d1, d_normal)]
    mounts = [
        ("//192.168.1.5/share", os.path.realpath(str(e1)), "cifs"),
        ("GuangyapanDrive", os.path.dirname(os.path.realpath(str(e2))), "fuse.guangyapan"),
        ("/dev/sdb1", os.path.realpath(str(d1)), "ext4"),
        ("/dev/sda1", str(tmp_path / "vol3"), "btrfs"),
    ]
    remote, disk = fs._group_roots(roots, pr=pr, mounts=mounts)
    assert os.path.realpath(str(p)) not in remote + disk
    assert os.path.realpath(str(e1)) in remote
    assert os.path.realpath(str(e2)) in remote
    assert os.path.realpath(str(d1)) in disk
    # 卷内普通目录（如 HOME 回退值）不能算外接存储，只有挂载点本身算
    assert os.path.realpath(str(d_normal)) not in remote + disk


def test_external_mount_roots_discovers_usb_and_ignores_main_volumes(monkeypatch):
    mounts = [
        ("/dev/mapper/trim_root", "/vol1", "btrfs"),
        ("/dev/sdb1", "/vol00/HIKSEMI", "exfat"),
        ("/dev/sdb2", "/vol00/HIKSEMI_1", "vfat"),
        ("//192.168.5.17/share", "/vol02/1000-0-abc", "cifs"),
        ("tmpfs", "/run", "tmpfs"),
    ]
    monkeypatch.setattr(fs, "_mount_entries", lambda *a, **k: mounts)
    monkeypatch.setattr(fs, "_is_efi_partition", lambda src: src == "/dev/sdb2")
    assert fs._external_mount_roots(mounts) == ["/vol00/HIKSEMI"]
    entries = fs._remote_external_entries()
    assert [e["name"] for e in entries] == ["HIKSEMI"]
    assert entries[0]["path"] == "fnfile:vol00/HIKSEMI"
    assert entries[0]["kind"] == "disk" and entries[0]["sub"] == "外接存储"
    monkeypatch.setattr(fs, "_remote_session", lambda: {"root_rel": "vol1/1000"})
    monkeypatch.setattr(fs, "_remote_mount_roots", lambda *a, **k: [])
    parts = fs.partitions()
    ext = [p for p in parts if p["key"] == "external"][0]
    assert ext["roots"] == ["fnfile:vol00/HIKSEMI"]


def test_mount_kind_classifies():
    mounts = [
        ("//192.168.1.5/share", "/vol02/1000-0-abc", "cifs"),
        ("GuangyapanDrive", "/vol2", "fuse.guangyapan"),
        ("/dev/sdb1", "/vol3", "ext4"),
    ]
    assert fs._mount_kind("/vol02/1000-0-abc", mounts) == "remote"
    assert fs._mount_kind("/vol2", mounts) == "remote"
    assert fs._mount_kind("/vol3", mounts) == "disk"
    assert fs._mount_kind("/none", mounts) is None
    # 子目录向上匹配到最近挂载点
    assert fs._mount_kind("/vol02/1000-0-abc/sub/deep", mounts) == "remote"


def test_partitions_labels_split():
    parts = [p for p in fs.partitions() if p["key"] != "personal"]
    for p in parts:
        assert p["key"] in ("remote", "external")
        assert p["label"] in (fs.REMOTE_LABEL, fs.EXTERNAL_LABEL)
        assert p["label"] == (fs.REMOTE_LABEL if p["key"] == "remote"
                              else fs.EXTERNAL_LABEL)

def test_partitions_always_three_in_flyniu_order(monkeypatch, tmp_path):
    """外接存储没有设备时也要保留入口，顺序对齐飞牛左侧栏。"""
    pr = str(tmp_path / "vol1" / "1000")
    os.makedirs(pr, exist_ok=True)
    monkeypatch.setattr(fs, "personal_root", lambda *a, **k: pr)
    monkeypatch.setattr(fs, "_group_roots",
                        lambda *a, **k: (["/vol02/1000-0-abc"], []))
    monkeypatch.setattr(fs, "_remote_mount_roots",
                        lambda *a, **k: ["/vol02/1000-0-abc"])
    keys = [p["key"] for p in fs.partitions()]
    assert keys == ["personal", "external", "remote"]
    ext = [p for p in fs.partitions() if p["key"] == "external"][0]
    assert ext["roots"] == [] and ext["root"] == ""


def test_mount_label_prefers_share_name(monkeypatch):
    mounts = [("//192.168.5.13/DSH", "/vol02/1000-0-3ff50ca0", "cifs")]
    assert fs._mount_label("//192.168.5.13/DSH", "/vol02/1000-0-3ff50ca0",
                           mounts) == "DSH"
    # 网盘挂在卷号目录上：改取同源另一个挂载点的可读目录名
    mounts.append(("GuangyapanDrive", "/vol2", "fuse.guangyapan"))
    mounts.append(("GuangyapanDrive", "/vol1/1000/光鸭云盘", "fuse.guangyapan"))
    assert fs._mount_label("GuangyapanDrive", "/vol2", mounts) == "光鸭云盘"


def test_remote_root_lists_mount_points(tmp_path, monkeypatch):
    """远程挂载分区根视图列挂载点，不把各挂载的内容平铺聚合。"""
    e1 = tmp_path / "vol02" / "1000-0-abc"
    (e1 / "inner").mkdir(parents=True)
    e2 = tmp_path / "vol2"
    (e2 / "影视").mkdir(parents=True)
    roots = [str(e1), str(e2)]
    mounts = [("//192.168.1.5/DSH", str(e1), "cifs"),
              ("GuangyapanDrive", str(e2), "fuse.guangyapan")]
    monkeypatch.setattr(fs, "_group_roots", lambda *a, **k: (roots, []))
    monkeypatch.setattr(fs, "_free_bytes", lambda p: (0, 0))
    entries = fs._partition_mount_entries("remote", roots=roots, pr=None,
                                          mounts=mounts)
    names = [e["name"] for e in entries]
    # 网盘这条没有同源的其他挂载点，退回来源名；真机上还有
    # /vol1/1000/光鸭云盘，会显示成「光鸭云盘」（见 test_mount_label_…）
    assert set(names) == {"DSH", "GuangyapanDrive"}
    assert all(e["dir"] for e in entries)
    assert all(e["kind"] == "remote" for e in entries)
    # 绝不能出现被聚合进来的挂载内条目
    assert "inner" not in names and "影视" not in names
    by_name = {e["name"]: e for e in entries}
    assert "SMB" in by_name["DSH"]["sub"]


def test_mount_label_uses_drive_name_for_subdir(monkeypatch):
    """网盘挂在卷号目录的子目录上时，名字取网盘名，不能是子目录名。"""
    mounts = [("GuangyapanDrive", "/vol2", "fuse.guangyapan"),
              ("GuangyapanDrive", "/vol1/1000/光鸭云盘", "fuse.guangyapan")]
    assert fs._mount_label("GuangyapanDrive", "/vol2/影视大全", mounts) == "光鸭云盘"
    assert fs._mount_label("GuangyapanDrive", "/vol2", mounts) == "光鸭云盘"
    # SMB 共享名永远优先，不受"挂载点下子目录"影响
    smb = [("//192.168.5.13/DSH", "/vol02/1000-0-3ff50ca0", "cifs")]
    assert fs._mount_label("//192.168.5.13/DSH", "/vol02/1000-0-3ff50ca0/apk",
                           smb) == "DSH"


def test_usage_text_is_used_over_total():
    assert fs._usage_text(0, 0) == ""
    txt = fs._usage_text(500 * 1024 ** 4, 200 * 1024 ** 4)
    assert txt.startswith("已用 ") and " / 共 " in txt


def test_free_bytes_cached_within_ttl(monkeypatch):
    calls = {"n": 0}

    class St:
        f_blocks = f_frsize = f_bavail = 1

    def fake_statvfs(_p):
        calls["n"] += 1
        return St()

    monkeypatch.setattr(fs.os, "statvfs", fake_statvfs)
    fs._FREE_CACHE.clear()
    fs._free_bytes("/tmp/x")
    fs._free_bytes("/tmp/x")
    assert calls["n"] == 1


def test_free_bytes_stale_value_served_immediately(monkeypatch):
    """过期也不等网络：先把旧数字返回，刷新放后台。"""
    class St:
        f_blocks = f_frsize = 1
        f_bavail = 0

    calls = {"n": 0}
    threads = []

    class FakeThread:
        def __init__(self, target=None, daemon=None, **_kw):
            self._target = target

        def start(self):
            threads.append(self._target)      # 不真跑，验证是异步

    monkeypatch.setattr(fs.os, "statvfs", lambda p: (calls.__setitem__("n", calls["n"] + 1) or St()))
    monkeypatch.setattr(fs.threading, "Thread", FakeThread)
    fs._FREE_CACHE.clear()
    fs._free_bytes("/tmp/y")                   # 首次同步取
    fs._FREE_CACHE["/tmp/y"] = (10, 5, 0.0)    # 假装早就过期
    total, free = fs._free_bytes("/tmp/y")
    assert (total, free) == (10, 5)            # 立即拿到旧值
    assert len(threads) == 1                   # 后台刷新已排队
    assert calls["n"] == 1                     # 没有在请求里再 statvfs
    fs._FREE_CACHE.clear()


def test_is_slow_mount_detects_net_and_fuse():
    mounts = [("//192.168.5.13/DSH", "/vol02/1000-0-abc", "cifs"),
              ("GuangyapanDrive", "/vol2", "fuse.guangyapan"),
              ("/dev/sda1", "/vol1", "btrfs")]
    assert fs._is_slow_mount("/vol02/1000-0-abc", mounts)
    assert fs._is_slow_mount("/vol2/影视大全", mounts)
    assert not fs._is_slow_mount("/vol1/1000", mounts)


def test_personal_root_skips_network_volumes(monkeypatch, tmp_path):
    """网盘卷（/vol2 这种 fuse）下不可能有本机个人目录，探测要等网络，必须跳过。"""
    vol1 = tmp_path / "vol1"
    (vol1 / "1000").mkdir(parents=True)
    vol2 = tmp_path / "vol2"
    (vol2 / "1000").mkdir(parents=True)
    mounts = [("/dev/md0", str(vol1), "btrfs"),
              ("GuangyanpanDrive", str(vol2), "fuse.guangyapan")]
    monkeypatch.setattr(fs, "_mount_entries", lambda *a, **k: mounts)
    monkeypatch.setattr(fs.os, "getuid", lambda: 1000)
    monkeypatch.setattr(fs, "_list_volumes",
                        lambda root="/": [str(vol1), str(vol2)])
    got = []

    real_isdir = fs._isdir_fast

    def watch(path, mounts=None):
        got.append(path)
        return real_isdir(path, mounts)

    monkeypatch.setattr(fs, "_isdir_fast", watch)
    fs._PERSONAL_CACHE["at"] = 0
    assert fs.personal_root() == str(vol1 / "1000")
    assert not any(str(vol2) in p for p in got)   # 没碰网盘卷


def test_remote_mount_roots_merges_same_source(monkeypatch):
    """光鸭网盘挂了 /vol2 和 /vol1/1000/光鸭云盘 两条，只出一条。

    路径优先取不在个人目录里的那条（/vol2）：挂在个人目录里的挂载点如果
    被当成挂载根，进去以后面包屑和返回键都会按个人目录处理。
    """
    mounts = [("GuangyapanDrive", "/vol1/1000/光鸭云盘", "fuse.guangyapan"),
              ("GuangyapanDrive", "/vol2", "fuse.guangyapan"),
              ("//192.168.5.13/DSH", "/vol02/1000-0-abc", "cifs"),
              ("/dev/sda1", "/vol1", "btrfs"),
              ("tmpfs", "/run", "tmpfs")]
    roots = fs._remote_mount_roots(mounts, pr="/vol1/1000")
    assert roots == ["/vol2", "/vol02/1000-0-abc"]


def test_mount_partition_keeps_main_volume_personal():
    mounts = [("/dev/md0", "/vol1", "btrfs"),
              ("GuangyapanDrive", "/vol1/1000/光鸭云盘", "fuse.guangyapan"),
              ("/dev/sdb1", "/vol1/1000/外挂盘", "ext4"),
              ("//192.168.5.13/DSH", "/vol02/1000-0-abc", "cifs")]
    # 个人目录里的网盘挂载点算远程，不能算个人
    assert fs._mount_partition("/vol1/1000/光鸭云盘/x", mounts) == "remote"
    assert fs._mount_partition("/vol1/1000/外挂盘", mounts) == "external"
    # 主数据卷本身不是外接存储
    assert fs._mount_partition("/vol1/1000/媒体测试", mounts) is None
