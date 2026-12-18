#!/usr/bin/env python3
# coding: utf-8
"""豆芽回复播报期间必须压住其他音频，播完再恢复。"""

import importlib.util
import os
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "app" / "server"))

import wake_word  # noqa: E402


def _load_launcher():
    path = ROOT / "app" / "server" / "fnos-tv-launcher.py"
    spec = importlib.util.spec_from_file_location("launcher_speech_hold", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def audio_env(monkeypatch, tmp_path):
    streams = {
        "1": [False, "mpv"],
        "2": [False, "fnos-tv-ai-answer"],
        "3": [False, "chrome"],
    }
    state = {"sink_muted": False, "sink_calls": [], "mute_calls": []}
    hold = {
        "lock": threading.RLock(),
        "generation": 0,
        "tokens": {},
        "ids": set(),
        "apps": set(),
        "stop": None,
        "thread": None,
        "unmuted_sink": False,
    }
    logs = []
    monkeypatch.setattr(wake_word, "_HOLD", hold)
    monkeypatch.setattr(wake_word, "SPEECH_HOLD_DIR", tmp_path / "holds")
    monkeypatch.setattr(wake_word, "AUTO_MUTE_MARK", str(tmp_path / "auto-mute"))
    monkeypatch.setattr(wake_word, "log", logs.append)

    def sink_inputs():
        return [(sid, bool(v[0]), v[1]) for sid, v in streams.items()]

    def input_mute(sid, on):
        if sid not in streams:
            return False
        streams[sid][0] = bool(on)
        state["mute_calls"].append((sid, bool(on)))
        return True

    def sink_mute(on):
        state["sink_muted"] = bool(on)
        state["sink_calls"].append(bool(on))
        return True

    monkeypatch.setattr(wake_word, "_sink_inputs", sink_inputs)
    monkeypatch.setattr(wake_word, "_input_mute", input_mute)
    monkeypatch.setattr(wake_word, "_sink_mute_state", lambda: state["sink_muted"])
    monkeypatch.setattr(wake_word, "_sink_mute", sink_mute)
    env = types.SimpleNamespace(streams=streams, state=state, logs=logs, hold=hold)
    yield env
    wake_word.release_other_audio(None)


def test_hold_mutes_other_streams_and_restores(audio_env):
    token = wake_word.hold_other_audio("reply-1")
    assert audio_env.streams["1"][0] is True
    assert audio_env.streams["2"][0] is False      # TTS 自己不能被静音
    assert audio_env.streams["3"][0] is True
    assert wake_word.speech_hold_active() is True

    assert wake_word.release_other_audio(token) is True
    assert audio_env.streams["1"][0] is False
    assert audio_env.streams["2"][0] is False
    assert audio_env.streams["3"][0] is False
    assert wake_word.speech_hold_active() is False
    assert any("先静下其他声音" in line for line in audio_env.logs)
    assert any("恢复其他声音" in line for line in audio_env.logs)


def test_hold_keeps_manual_muted_stream_muted(audio_env):
    audio_env.streams["4"] = [True, "vlc"]
    token = wake_word.hold_other_audio("reply-2")
    assert audio_env.streams["4"][0] is True
    wake_word.release_other_audio(token)
    assert audio_env.streams["4"][0] is True       # 用户自己静的音不能被顺手解开
    assert audio_env.streams["1"][0] is False


def test_new_stream_during_hold_is_muted_and_restored(audio_env):
    token = wake_word.hold_other_audio("reply-3")
    audio_env.streams["5"] = [False, "firefox"]
    with wake_word._HOLD["lock"]:
        wake_word._hold_sweep_locked()
    assert audio_env.streams["5"][0] is True
    assert any("补静下新出现" in line for line in audio_env.logs)
    wake_word.release_other_audio(token)
    assert audio_env.streams["5"][0] is False
    assert audio_env.streams["1"][0] is False


def test_auto_mute_handoff_unmutes_sink_for_reply(audio_env):
    Path(wake_word.AUTO_MUTE_MARK).write_text(str(int(time.time())))
    audio_env.state["sink_muted"] = True
    for item in audio_env.streams.values():
        item[0] = True

    token = wake_word.hold_other_audio("reply-4")
    assert audio_env.state["sink_muted"] is False   # 否则 TTS 自己也听不见
    assert not os.path.exists(wake_word.AUTO_MUTE_MARK)
    assert any("解除聆听期" in line for line in audio_env.logs)

    wake_word.release_other_audio(token)
    assert audio_env.streams["1"][0] is False
    assert audio_env.streams["3"][0] is False
    assert audio_env.streams["2"][0] is True        # TTS 那条不归本次恢复管


def test_nested_holds_restore_only_after_last_release(audio_env):
    t1 = wake_word.hold_other_audio("nested-1")
    t2 = wake_word.hold_other_audio("nested-2")
    assert audio_env.streams["1"][0] is True
    wake_word.release_other_audio(t1)
    assert audio_env.streams["1"][0] is True
    assert wake_word.speech_hold_active() is True
    wake_word.release_other_audio(t2)
    assert audio_env.streams["1"][0] is False
    assert wake_word.speech_hold_active() is False


def test_wake_restore_defers_while_speech_hold(audio_env, monkeypatch):
    audio_env.streams["1"][0] = True
    monkeypatch.setattr(wake_word, "_MUTE_LOCK", {
        "ids": ["1"], "apps": ["mpv"], "sink": False, "at": 0.0})
    monkeypatch.setattr(wake_word, "_RECOVER", {"apps": [], "until": 0.0})
    token = wake_word.hold_other_audio("wake-handoff")

    # 唤醒进程迟到的恢复动作在播报期间必须让路，不能把音乐解出来
    assert wake_word.restore_after_command() is False
    assert audio_env.streams["1"][0] is True
    assert wake_word._MUTE_LOCK["ids"] == ["1"]

    wake_word.release_other_audio(token)
    assert wake_word.restore_after_command() is True
    assert audio_env.streams["1"][0] is False


def test_speech_hold_active_cleans_dead_and_expired_markers(tmp_path, monkeypatch):
    holds = tmp_path / "holds"
    holds.mkdir()
    monkeypatch.setattr(wake_word, "SPEECH_HOLD_DIR", holds)

    dead = holds / "dead"
    dead.write_text("99999999\n", encoding="utf-8")
    assert wake_word.speech_hold_active() is False
    assert not dead.exists()

    old = holds / "old"
    old.write_text("%d\n" % os.getpid(), encoding="utf-8")
    stale_t = time.time() - wake_word._SPEECH_HOLD_TTL - 10
    os.utime(old, (stale_t, stale_t))
    assert wake_word.speech_hold_active() is False
    assert not old.exists()

    live = holds / "live"
    live.write_text("%d\n" % os.getpid(), encoding="utf-8")
    assert wake_word.speech_hold_active() is True


def test_speech_hold_active_cross_process_dead_pid(tmp_path, monkeypatch):
    holds = tmp_path / "holds"
    holds.mkdir()
    monkeypatch.setattr(wake_word, "SPEECH_HOLD_DIR", holds)
    # fork 一个马上退出的子进程，它的 pid 写入标记后应被判为过期
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    (holds / "child").write_text("%d\n" % pid, encoding="utf-8")
    assert wake_word.speech_hold_active() is False


def test_launcher_speech_hold_helpers(monkeypatch):
    L = _load_launcher()
    calls = []
    fake = types.SimpleNamespace(
        hold_other_audio=lambda: (calls.append("begin"), "tok-9")[1],
        release_other_audio=lambda token: calls.append(("end", token)),
    )
    monkeypatch.setattr(L, "_load_app_module",
                        lambda name: fake if name == "wake_word" else None)
    token = L._speech_audio_hold_begin()
    assert token == "tok-9"
    L._speech_audio_hold_end(token)
    assert calls == ["begin", ("end", "tok-9")]


def test_speak_worker_releases_hold_even_on_error(monkeypatch):
    L = _load_launcher()
    released = []

    class Dummy:
        def _speak_worker_body(self, pieces):
            raise RuntimeError("boom")

    monkeypatch.setattr(L, "_speech_audio_hold_end", released.append)
    with pytest.raises(RuntimeError):
        L.MainWindow._speak_worker(Dummy(), ["你好"], "tok-x")
    assert released == ["tok-x"]


def test_answer_speak_holds_before_starting_worker(monkeypatch):
    L = _load_launcher()
    begun = []
    fake_thread_args = []

    class FakeThread:
        def __init__(self, target=None, args=(), daemon=None):
            fake_thread_args.append((target, args))

        def start(self):
            pass

    class Hide:
        def stop(self):
            pass

    class Tick:
        def start(self):
            pass

    class Dummy:
        _speak_subtitle = True
        _answer_card = None

        def _voice_show(self, *args, **kwargs):
            pass

        def _voice_hide_obj(self):
            pass

        def _pet_rest(self):
            pass

        def _pet_stream_finish(self):
            pass

        def _voice_hide(self):
            pass

    dummy = types.SimpleNamespace(
        _voice_mode="idle", _answer_card=None, _voice_overlay=None,
        _voice_show=lambda *a, **k: None, _voice_hide=Hide(),
        _speak_tick=Tick(),
        _speak_worker=lambda pieces, hold_token=None: None,
    )
    monkeypatch.setattr(L, "_speech_audio_hold_begin",
                        lambda: (begun.append(True), "tok-answer")[1])
    monkeypatch.setattr(L.threading, "Thread", FakeThread)
    L.MainWindow._answer_speak(dummy, ["第一句", "第二句"], "联网", subtitle=True)
    assert begun == [True]
    assert fake_thread_args and fake_thread_args[0][1] == (["第一句", "第二句"], "tok-answer")
