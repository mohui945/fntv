# -*- coding: utf-8 -*-
"""直播「接着上次的台播」：退出再进不能从第 1 个开始（用户要求）。

钉住四点：
1. 存/读 roundtrip，落盘 0600、原子替换（不能留半个 JSON）；
2. 恢复时**按 url 优先**、名字兜底——不能存索引，换源/增删台会让索引漂到别的台；
3. 找不到上次的台 → 退回 0，不能因为恢复失败就不播；
4. 状态目录必须在持久位置（XDG_STATE_HOME / ~/.local/state），
   不能落到 XDG_RUNTIME_DIR（tmpfs，重启就没了）。
"""
import json
import os

import pytest

import live_native as L

CH = [{"name": "CCTV1综合", "url": "http://x/1.m3u8"},
      {"name": "CCTV2财经", "url": "http://x/2.m3u8"},
      {"name": "CCTV5体育", "url": "http://x/5.m3u8"}]


@pytest.fixture()
def state(tmp_path, monkeypatch):
    """把状态目录指到 tmp，避免污染真实 home。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    return tmp_path / "state" / "fnos-tv-live"


def test_state_dir_is_persistent_not_runtime(tmp_path, monkeypatch):
    """状态必须落在 XDG_STATE_HOME 下；绝不能是 XDG_RUNTIME_DIR（tmpfs）。"""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    d = L._state_dir()
    assert d.startswith(str(tmp_path / "st")), d
    assert not d.startswith(str(tmp_path / "run")), d


def test_state_dir_mode_is_0700(state):
    assert L.last_channel_path()
    mode = os.stat(os.path.dirname(L.last_channel_path())).st_mode & 0o777
    assert mode == 0o700, oct(mode)


def test_roundtrip(state):
    L.save_last_channel(CH[2])
    got = L.load_last_channel()
    assert got == {"name": "CCTV5体育", "url": "http://x/5.m3u8"}
    assert os.stat(L.last_channel_path()).st_mode & 0o777 == 0o600


def test_missing_file_is_none(state):
    assert L.load_last_channel() is None


def test_corrupt_file_is_none(state):
    path = L.last_channel_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{ not json")
    assert L.load_last_channel() is None


def test_empty_fields_is_none(state):
    path = L.last_channel_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"name": "", "url": ""}, fh)
    assert L.load_last_channel() is None


def test_resume_by_url():
    assert L.resume_index(CH, {"name": "改过名字", "url": "http://x/5.m3u8"}) == 2


def test_resume_by_name_when_url_changed():
    """签名 URL 每次不同：url 找不到时用名字兜底。"""
    assert L.resume_index(CH, {"name": "CCTV2财经", "url": "http://y/new.m3u8"}) == 1


def test_resume_url_wins_over_name():
    saved = {"name": "CCTV1综合", "url": "http://x/5.m3u8"}
    assert L.resume_index(CH, saved) == 2


def test_resume_unknown_channel_falls_back_to_first():
    """上次的台被删了：从第 1 个开始，不能崩、也不能不播。"""
    assert L.resume_index(CH, {"name": "已下架台", "url": "http://x/gone"}) == 0


def test_resume_without_saved_state():
    assert L.resume_index(CH, None) == 0
    assert L.resume_index([], {"name": "CCTV1综合"}) == 0


def test_save_then_resume_after_restart(state, monkeypatch):
    """模拟一次完整流程：播第 3 个 → 进程退出 → 重进按同一份频道表恢复。"""
    L.save_last_channel(CH[2])
    # 进程重启后读同一份状态
    saved = L.load_last_channel()
    assert L.resume_index(CH, saved) == 2
