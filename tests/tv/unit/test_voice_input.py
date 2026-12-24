"""语音输入后台：配置合并、VAD 切句、三种识别引擎的契约。

硬件拾音器不在单测里出现：这里用合成 WAV，只验证「录音之后」的软件链路。
"""
import array
import json
import math
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

import voice_input as vi


def _make_wav(path, seconds=2.0, freq=220):
    """0.9 秒有声 + 1.1 秒静音，模拟说完一句后的停顿。"""
    n = int(vi.SAMPLE_RATE * seconds)
    pcm = array.array("h")
    for i in range(n):
        t = i / vi.SAMPLE_RATE
        amp = 2600 if t < 0.9 else 0
        pcm.append(int(amp * math.sin(2 * math.pi * freq * t)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(vi.SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    return str(path)


def test_load_config_merges_defaults_and_ignores_unknown(tmp_path):
    p = tmp_path / "voice.json"
    p.write_text(json.dumps({"mock_text": "测试", "wat": 1}), encoding="utf-8")
    cfg = vi.load_config(p)
    assert cfg["mock_text"] == "测试"
    assert cfg["threshold_db"] == vi.DEFAULTS["threshold_db"]
    assert "wat" not in cfg


def test_run_wav_emits_text_with_mock(tmp_path, capsys):
    wav = _make_wav(tmp_path / "speech.wav")
    cfg = dict(vi.DEFAULTS, engine="mock", mock_text="打开相册里的全部照片",
               threshold_db=-30, silence_ms=600)
    assert vi.run_wav(wav, cfg) == 0
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
    names = [e["event"] for e in events]
    assert "speech" in names and names[-1] == "text"
    assert events[-1]["text"] == "打开相册里的全部照片"
    assert events[-1]["engine"] == "mock"


def test_http_engine_posts_openai_multipart(tmp_path):
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["auth"] = self.headers.get("Authorization")
            seen["ctype"] = self.headers.get("Content-Type")
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen["body"] = body
            payload = json.dumps({"text": "打开设置"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        wav = _make_wav(tmp_path / "speech.wav")
        cfg = dict(vi.DEFAULTS, engine="http",
                   http_url="http://127.0.0.1:%d/v1/audio/transcriptions" % srv.server_port,
                   http_api_key="sk-test", http_model="whisper-1")
        assert vi.transcribe(wav, cfg) == ("打开设置", "http")
        assert seen["auth"] == "Bearer sk-test"
        assert "multipart/form-data" in seen["ctype"]
        assert b'name="file"' in seen["body"] and b"RIFF" in seen["body"]
    finally:
        srv.shutdown()


def test_command_engine_stdout_is_text(tmp_path):
    wav = _make_wav(tmp_path / "speech.wav")
    cfg = dict(vi.DEFAULTS, engine="command",
               command="python3 -c \"print('命令识别')\" {wav}")
    assert vi.transcribe(wav, cfg) == ("命令识别", "command")


def test_auto_without_engine_is_a_clear_error(tmp_path, monkeypatch):
    # 隔离真机状态：装了离线语音模型的机器上 auto 会命中 vosk 而不报错，
    # 本用例只验证「什么都没配」时的明确报错，把默认模型路径指到不存在处。
    monkeypatch.setattr(vi, "DEFAULT_VOSK_MODELS", (tmp_path / "no-such-model",))
    monkeypatch.setattr(vi, "sense_model_dir", lambda cfg: None)
    wav = _make_wav(tmp_path / "speech.wav")
    try:
        vi.transcribe(wav, dict(vi.DEFAULTS, engine="auto"))
    except RuntimeError as exc:
        assert "还没配置" in str(exc)
    else:
        raise AssertionError("未配置引擎必须明确报错，不能静默返回空")


def test_offline_voice_model_is_downloaded_not_packaged():
    """Vosk 66MB 模型 + libvosk 26MB 不随包，安装完成后由面板自动下载。"""
    from pathlib import Path
    repo = Path(__file__).resolve().parents[3]
    assets = repo / "app" / "server" / "voice-assets"
    assert not (assets / "vosk-model-small-cn-0.22" / "am" / "final.mdl").exists()
    assert not (assets / "voice-py" / "vosk" / "libvosk.so").exists()
