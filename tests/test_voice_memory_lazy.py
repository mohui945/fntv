"""桌面启动内存：识别模型按需加载，没麦克风不加载唤醒模型。"""
import importlib.util
import inspect
import json
import os
import socket
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "app" / "server"
sys.path.insert(0, str(SERVER))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SERVER / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_asr_defaults_to_cold_start():
    asr = _load("voice_asr_lazy_defaults", "voice_asr_server.py")
    srv = asr.AsrServer("/tmp/fntv-test-lazy.sock")
    old = asr.read_voice_conf
    try:
        asr.read_voice_conf = lambda: {}
        assert srv._cold_start() is True
        asr.read_voice_conf = lambda: {"asr_keep_warm": True}
        assert srv._cold_start() is False
    finally:
        asr.read_voice_conf = old


def test_asr_warmup_skips_at_boot_but_force_warms_for_voice():
    asr = _load("voice_asr_lazy_warm", "voice_asr_server.py")
    srv = asr.AsrServer("/tmp/fntv-test-lazy.sock")
    loaded = []
    old_load, old_conf, old_ready, old_sense = (
        srv._load, asr.read_voice_conf, asr.sense_ready, asr.SENSE_MODEL)
    try:
        asr.read_voice_conf = lambda: {"engine": "sensevoice", "http_url": ""}
        asr.sense_ready = lambda _path: True
        srv._load = lambda kind, target: loaded.append((kind, target))
        srv.warm_up()
        assert loaded == []
        srv.warm_up(force=True)
        assert [k for k, _ in loaded] == ["sensevoice"]
    finally:
        srv._load, asr.read_voice_conf, asr.sense_ready, asr.SENSE_MODEL = (
            old_load, old_conf, old_ready, old_sense)


def test_asr_warm_command_forces_prewarm_in_cold_mode():
    asr = _load("voice_asr_lazy_warm_cmd", "voice_asr_server.py")
    srv = asr.AsrServer("/tmp/fntv-test-lazy.sock")
    calls = []
    srv.warm_up = lambda force=False: calls.append(force)
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        left.sendall(b'{"t":"warm"}\n')
        srv.handle(right)
        reply = json.loads(left.recv(4096).decode("utf-8").strip())
        assert reply["ok"] is True
        assert calls == [True]
    finally:
        left.close()
        right.close()


def test_panel_and_voice_input_default_to_lazy_mode():
    panel = _load("panel_voice_lazy_defaults", "panel.py")
    vi = _load("voice_input_lazy_defaults", "voice_input.py")
    assert panel.VOICE_DEFAULTS["asr_keep_warm"] is False
    assert vi.DEFAULTS["asr_keep_warm"] is False


def test_wake_word_loads_model_only_after_mic_is_ready():
    wake = _load("wake_word_lazy_order", "wake_word.py")
    body = inspect.getsource(wake.Listener._run)
    assert body.index("DeviceWatch") < body.index("self.open_mic_wait()")
    assert body.index("self.open_mic_wait()") < body.index("self.load_model()")


def test_launcher_prewarms_asr_when_voice_starts():
    launcher = _load("launcher_voice_prewarm", "fnos-tv-launcher.py")
    sock_path = "/tmp/fntv-test-prewarm-%d.sock" % os.getpid()
    try:
        os.unlink(sock_path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(1)
    got = []
    ready = threading.Event()

    def _serve():
        conn, _ = srv.accept()
        with conn:
            got.append(conn.makefile("rb").readline().decode("utf-8").strip())
        ready.set()

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    old_socket = launcher.ASR_SOCKET
    try:
        launcher.ASR_SOCKET = sock_path
        launcher.VoiceControlMixin._asr_prewarm(object())
        assert ready.wait(3.0)
        assert json.loads(got[0]) == {"t": "warm"}
    finally:
        launcher.ASR_SOCKET = old_socket
        srv.close()
        try:
            os.unlink(sock_path)
        except OSError:
            pass


def test_panel_wake_vosk_status_uses_actual_model_memory():
    src = (SERVER / "panel_voice.py").read_text(encoding="utf-8")
    assert 'rt["wake_rss_mb"] >= 80' in src
    assert 'vosk_resident = bool(vosk_in_asr or wake_vosk)' in src
