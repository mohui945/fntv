"""段与段之间的静音必须裁掉：edge-tts 每条都带 ~0.85 秒尾巴。"""
import array
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))

import tts_engine  # noqa: E402


def _write(path, head_s, body_s, tail_s, rate=44100, amp=3000):
    def silence(sec):
        return array.array("h", [0] * int(rate * sec))
    tone = array.array("h", [amp if i % 2 else -amp
                             for i in range(int(rate * body_s))])
    data = silence(head_s) + tone + silence(tail_s)
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(rate)
        fh.writeframes(data.tobytes())


def _dur(path):
    with wave.open(str(path), "rb") as fh:
        return fh.getnframes() / float(fh.getframerate())


def test_trim_removes_head_and_tail(tmp_path):
    wav = tmp_path / "a.wav"
    _write(wav, 0.18, 1.0, 0.86)
    before = _dur(wav)
    assert tts_engine.trim_wav_silence(str(wav)) is True
    after = _dur(wav)
    assert after < before - 0.7
    assert abs(after - 1.14) < 0.12          # 1 秒正片 + 0.06/0.08 余量


def test_trim_leaves_clean_audio_alone(tmp_path):
    wav = tmp_path / "b.wav"
    _write(wav, 0.05, 1.0, 0.05)
    assert tts_engine.trim_wav_silence(str(wav)) is False


def test_trim_all_silence_is_noop(tmp_path):
    wav = tmp_path / "c.wav"
    with wave.open(str(wav), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(44100)
        fh.writeframes(array.array("h", [0] * 44100).tobytes())
    assert tts_engine.trim_wav_silence(str(wav)) is False
