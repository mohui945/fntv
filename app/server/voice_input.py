# -*- coding: utf-8 -*-
"""电视桌面语音输入的后台进程。

职责单一：录音 / VAD 切句 / 生成 WAV / 调识别引擎 / 往 stdout 打 JSON 事件。
界面（启动器）只读事件流，不碰音频和网络；识别引擎可换，硬件麦克风不绑定。

事件：
  {"event":"ready"}
  {"event":"level","db":-32.5,"value":0.55}
  {"event":"speech"}
  {"event":"recognizing"}
  {"event":"text","text":"打开相册","engine":"http"}
  {"event":"error","code":"asr_not_configured","message":"..."}

引擎：
  auto    有 HTTP 地址先走 HTTP；否则 SenseVoice；否则本机命令；
          否则 mock_text；都没有则明确报「未配置/需下载 SenseVoice」。
          **不再把 Vosk 当指令兜底**（J3455 实测 7.2 秒/句，等于按了没反应）。
  http    OpenAI /v1/audio/transcriptions 兼容接口（multipart 上传 WAV）
  command 本机命令，stdout 即识别文本，支持 {wav} 占位符
  vosk    离线 Vosk 模型目录：只建议排障/低速设备显式选择，面板会标慢
  sensevoice 离线 SenseVoice（sherpa-onnx，面板里下载；语音指令默认引擎）
  mock    联调用：直接返回 mock_text，不录音也可测 UI / 注入

为什么独立进程：录音和云端识别都可能卡几秒，不能占住 Qt 主线程；独立进程
崩了也只影响这一次语音，不会把整个桌面拖黑。隐私上音频只写临时文件，识别
完成即删；stdout 只给启动器，不落盘、不打日志正文。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

CONF = Path.home() / ".config" / "fnos-desktop" / "voice.json"
# 2.7.119 起权威配置在 shared：面板用户写、桌面用户按 Users 组 0640 读。
# 旧家目录 / 镜像留给升级前或迁移未完成时只读回退。
SHARED = Path("/var/lib/fnos-tv/shared/voice.json")
MIRROR = Path("/usr/local/share/fnos-tv/voice.json")
# 唤醒词用的 Vosk 运行时/模型由面板安装后自动下载到固定目录；语音指令的
# SenseVoice 在独立目录。这里保留两个路径给显式 Vosk 排障和本地兜底加载。
VOICE_PY_DIR = Path("/usr/local/share/fnos-tv/voice-py")
# SenseVoice 的推理库和模型由面板下载到独立目录：/usr/local/share/fnos-tv
# 每次安装都会重铺，250MB 的下载成果放那儿等于每次升级重下。
VOICE_STORE_DIR = Path("/usr/local/share/fnos-tv-voice")
DEFAULT_VOSK_MODELS = (VOICE_STORE_DIR / "vosk-model-small-cn-0.22",
                       Path("/usr/local/share/fnos-tv/vosk-model-small-cn-0.22"))
DEFAULT_SENSE_MODEL = VOICE_STORE_DIR / "sense-voice"
# 常驻识别服务（voice_asr_server.py）的默认 socket：模型只在桌面会话里加载
# 一次，语音键不再每次等 0.8 秒。连不上就回退成原来的本地加载，不影响可用性。
DEFAULT_ASR_SOCKET = "/tmp/fnos-tv-asr-%d.sock" % os.getuid()
for _p in (VOICE_PY_DIR, VOICE_STORE_DIR / "voice-py"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
DEFAULTS = {
    "enabled": True,
    "engine": "auto",
    "http_url": "",
    "http_model": "whisper-1",
    "http_language": "zh",
    "http_api_key": "",
    "http_timeout": 45,
    "response_path": "text",
    "command": "",
    "vosk_model": "",
    # SenseVoice：留空用标准目录；线程数给 4 核小机器取 3
    "sense_model": "",
    "sense_threads": 3,
    # 常驻识别服务：默认开；关掉就回到每次自行加载模型的老路径
    "asr_daemon": True,
    "asr_socket": "",
    # 识别模型内存模式：True=常驻内存；False=按需加载（录音前预热、空闲 60s 释放）
    "asr_keep_warm": False,
    "mock_text": "",
    "device": "",
    "threshold_db": -38,
    "silence_ms": 1200,
    "min_speech_ms": 500,
    "max_seconds": 15,
    "no_speech_timeout": 6,
    # 唤醒词（常驻监听在 wake_word.py 里，配置共用这一份）
    "wake_enabled": True,
    "wake_word": "你好飞牛",
    "wake_reply": "主人我在",
    # 回声消除：录音前确保 PulseAudio 有 fnos_tv_ec，把电视自己放的声音减掉
    "aec": True,
}
SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
_STOP = False


class AsrError(RuntimeError):
    """识别链路的可展示错误：code 决定电视上提示什么。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = str(code or "asr_failed")


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def fail(code, message):
    emit({"event": "error", "code": code, "message": message})
    return 2


def load_config(path=None):
    """shared 权威配置优先；没有再回退旧家目录、共享默认，最后合并内置默认值。"""
    cfg = dict(DEFAULTS)
    candidates = [Path(path)] if path else [SHARED, CONF, MIRROR]
    for p in candidates:
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
                break
        except (OSError, ValueError):
            continue
    return cfg


def _arg_value(cfg, path, default=None):
    if not path:
        return default
    cur = cfg
    for part in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return default
        if cur is None:
            return default
    return cur


def _decode_http_json(payload, cfg):
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return ""
        # 有些接口把一整段文本直接放 text 字段，有些放 result/result[0]
        return text
    if isinstance(payload, dict):
        for key in ("text", "result", "transcript", "sentence"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, list) and val:
                first = val[0]
                if isinstance(first, str):
                    return first.strip()
                if isinstance(first, dict):
                    for k in ("text", "sentence", "result"):
                        if isinstance(first.get(k), str) and first[k].strip():
                            return first[k].strip()
        path = str(cfg.get("response_path") or "").strip()
        if path:
            val = _arg_value(payload, path)
            if isinstance(val, str):
                return val.strip()
    return ""


def transcribe_http(wav_path, cfg):
    url = str(cfg.get("http_url") or "").strip()
    if not url:
        raise RuntimeError("未配置语音识别接口地址")
    boundary = "----fnosvoice" + uuid.uuid4().hex
    fields = {
        "model": str(cfg.get("http_model") or "whisper-1"),
        "language": str(cfg.get("http_language") or "zh"),
        "response_format": "json",
    }
    parts = []
    for k, v in fields.items():
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, k, v)).encode("utf-8"))
    name = os.path.basename(wav_path)
    with open(wav_path, "rb") as fh:
        audio = fh.read()
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                  "filename=\"%s\"\r\nContent-Type: audio/wav\r\n\r\n"
                  % (boundary, name)).encode("utf-8"))
    parts.append(audio)
    parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(parts)
    headers = {"Content-Type": "multipart/form-data; boundary=%s" % boundary,
               "Accept": "application/json"}
    key = str(cfg.get("http_api_key") or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    timeout = max(5, int(cfg.get("http_timeout") or 45))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        snippet = b""
        try:
            snippet = exc.read(300)
        except Exception:
            pass
        raise RuntimeError("识别接口 HTTP %s：%s" % (exc.code, snippet.decode("utf-8", "ignore")))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("识别接口连接失败：%s" % exc)
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        data = raw.decode("utf-8", "ignore")
    return _decode_http_json(data, cfg)


def transcribe_command(wav_path, cfg):
    cmd = str(cfg.get("command") or "").strip()
    if not cmd:
        raise RuntimeError("未配置本机识别命令")
    if "{wav}" in cmd:
        cmd = cmd.replace("{wav}", wav_path)
    else:
        cmd = cmd + " " + shlex.quote(wav_path)
    try:
        env = dict(os.environ)
        env.setdefault("PYTHONUNBUFFERED", "1")
        out = subprocess.run(shlex.split(cmd), capture_output=True, text=True,
                             timeout=max(10, int(cfg.get("http_timeout") or 45)),
                             env=env)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise RuntimeError("本机识别命令失败：%s" % exc)
    if out.returncode != 0:
        tail = (out.stderr or out.stdout or "")[-300:].strip()
        raise RuntimeError("本机识别命令返回 %s：%s" % (out.returncode, tail))
    text = (out.stdout or "").strip()
    if not text:
        raise RuntimeError("本机识别命令没有输出文字")
    return text


def _read_wav_pcm(path):
    with wave.open(path, "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise RuntimeError("WAV 必须是 16k 单声道 16-bit")
        if wf.getframerate() != SAMPLE_RATE:
            raise RuntimeError("WAV 采样率必须是 16000")
        return wf.readframes(wf.getnframes())


def _asr_socket_path(cfg):
    return (str(cfg.get("asr_socket") or "").strip() or DEFAULT_ASR_SOCKET)


def transcribe_vosk_via_daemon(wav_path, model_dir, cfg):
    """交给常驻识别服务，省掉每次 0.8 秒的模型加载。

    返回识别文字；服务不在、版本旧、或明确报错时返回 None，调用方按老路径
    自己加载模型——这条兜底不能丢，否则装完新版第一次按语音键就没反应。
    """
    return transcribe_via_daemon(wav_path, "vosk", model_dir, cfg)


def transcribe_via_daemon(wav_path, engine, model_dir, cfg):
    '''常驻服务的通用调用：engine 是 "vosk" 或 "sensevoice"，各按目录缓存。'''
    if not bool(cfg.get("asr_daemon", True)):
        return None
    path = _asr_socket_path(cfg)
    timeout = max(20.0, float(cfg.get("http_timeout") or 45))
    payload = (json.dumps({"wav": str(wav_path), "engine": engine, "model": model_dir},
                          ensure_ascii=False) + "\n").encode("utf-8")
    last = None
    for attempt in range(3):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(path)
                sock.sendall(payload)
                line = sock.makefile("rb").readline()
            reply = json.loads(line.decode("utf-8", "ignore") or "{}")
            if isinstance(reply, dict) and "text" in reply:
                return str(reply.get("text") or "").strip()
            if isinstance(reply, dict) and reply.get("code"):
                # 新服务会带 code：模型没下载/引擎不支持就别再回退本地加载，
                # 直接把可操作的提示交给启动器（否则又变成按了没反应）。
                raise AsrError(str(reply.get("code")),
                               str(reply.get("error") or "识别服务拒绝了请求"))
            last = (reply or {}).get("error") if isinstance(reply, dict) else reply
            break
        except (OSError, ValueError) as exc:
            last = exc
            if attempt < 2:
                time.sleep(0.25)      # 服务刚被拉起时给它一个就绪窗口
        except AsrError:
            raise
    print("[voice] 常驻识别服务不可用（%r），回退本地加载模型" % (last,),
          file=sys.stderr, flush=True)
    return None


def sense_model_dir(cfg):
    """SenseVoice 目录：配置优先，留空用标准目录；文件不全就当没有。"""
    d = str(cfg.get("sense_model") or "").strip() or str(DEFAULT_SENSE_MODEL)
    if not (os.path.isfile(os.path.join(d, "model.int8.onnx"))
            and os.path.isfile(os.path.join(d, "tokens.txt"))):
        return ""
    return d


def transcribe_sense(wav_path, cfg):
    """SenseVoice（sherpa-onnx，离线，中英日韩粤，带标点）。

    先让常驻服务干（模型已加载）；服务不在才在本进程里现场加载——现场
    加载要 4~5 秒，只在兜底路径上出现。
    """
    model_dir = sense_model_dir(cfg)
    if not model_dir:
        raise AsrError(
            "sensevoice_missing",
            "语音指令需要 SenseVoice：请到面板「语音模型」下载（约253MB）。"
            "Vosk 只用于唤醒词，不再兜底语音指令。")
    text = transcribe_via_daemon(wav_path, "sensevoice", model_dir, cfg)
    if text is not None:
        return text
    try:
        from sherpa_onnx import OfflineRecognizer
    except ImportError as exc:
        raise AsrError("sensevoice_unavailable",
                       "sherpa-onnx 推理库缺失：%r；请到面板「语音模型」"
                       "重新下载/校验" % (exc,))
    pcm = _read_wav_pcm(wav_path)
    try:
        import numpy as np
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:                 # noqa: BLE001 — 没 numpy 也能跑
        import array
        arr = array.array("h")
        arr.frombytes(pcm)
        samples = [v / 32768.0 for v in arr]
    rec = OfflineRecognizer.from_sense_voice(
        model=os.path.join(model_dir, "model.int8.onnx"),
        tokens=os.path.join(model_dir, "tokens.txt"),
        num_threads=max(1, int(cfg.get("sense_threads") or 3)),
        use_itn=True)
    stream = rec.create_stream()
    stream.accept_waveform(SAMPLE_RATE, samples)
    rec.decode_stream(stream)
    return str(stream.result.text or "").strip()


def transcribe_vosk(wav_path, cfg):
    model_dir = str(cfg.get("vosk_model") or "").strip()
    if model_dir and not os.path.isdir(model_dir):
        model_dir = ""
    if not model_dir:
        for _m in DEFAULT_VOSK_MODELS:
            if _m.is_dir():
                model_dir = str(_m)
                break
    if not model_dir:
        raise AsrError("vosk_missing", "Vosk 模型没下载完：请等面板自动下载，"
                                      "或改用 SenseVoice")
    # 先试常驻服务：模型已经在内存里，只有解码本身的开销
    text = transcribe_vosk_via_daemon(wav_path, model_dir, cfg)
    if text is not None:
        return text.replace(" ", "").strip()
    try:
        from vosk import Model, KaldiRecognizer, SetLogLevel
    except ImportError:
        raise AsrError("vosk_missing", "未安装 vosk：请等面板自动下载，"
                                       "或改用 SenseVoice")
    SetLogLevel(-1)
    model = Model(model_dir)
    rec = KaldiRecognizer(model, SAMPLE_RATE)
    rec.SetWords(False)
    pcm = _read_wav_pcm(wav_path)
    if rec.AcceptWaveform(pcm):
        data = json.loads(rec.Result())
    else:
        data = json.loads(rec.FinalResult())
    return str(data.get("text") or "").replace(" ", "").strip()


def transcribe(wav_path, cfg):
    engine = str(cfg.get("engine") or "auto").strip().lower()
    if engine == "sense":
        engine = "sensevoice"
    if engine == "auto":
        if str(cfg.get("http_url") or "").strip():
            engine = "http"
        elif sense_model_dir(cfg):
            engine = "sensevoice"
        elif str(cfg.get("command") or "").strip():
            engine = "command"
        elif str(cfg.get("mock_text") or "").strip():
            engine = "mock"
        else:
            # J3455 上 Vosk 单句 7 秒，做指令兜底只会让用户以为按键坏了。
            # Vosk 只保留给唤醒词；这里明确要求 SenseVoice，并把下载入口告诉用户。
            if (str(cfg.get("vosk_model") or "").strip()
                    or any(m.is_dir() for m in DEFAULT_VOSK_MODELS)):
                raise AsrError(
                    "sensevoice_missing",
                    "语音指令需要 SenseVoice：请到面板「语音模型」下载（约253MB）。"
                    "Vosk 只用于唤醒词，不再兜底语音指令。")
            raise AsrError(
                "asr_not_configured",
                "语音识别还没配置：请在面板下载 SenseVoice，或填 HTTP 接口/本机命令")
    if engine == "mock":
        return str(cfg.get("mock_text") or "").strip(), engine
    if engine == "http":
        return transcribe_http(wav_path, cfg), engine
    if engine == "command":
        return transcribe_command(wav_path, cfg), engine
    if engine == "vosk":
        return transcribe_vosk(wav_path, cfg), engine
    if engine == "sensevoice":
        try:
            return transcribe_sense(wav_path, cfg), engine
        except AsrError as exc:
            # 明确错误（模型没下载/推理库缺失）直接交给启动器提示下载。
            # 只有用户另外配了命令/mock（开发/自检）才继续走它们，绝不回落 Vosk。
            if str(cfg.get("command") or "").strip():
                print("[voice] SenseVoice 不可用（%r），走显式配置的命令引擎" % (exc,),
                      file=sys.stderr, flush=True)
                return transcribe_command(wav_path, cfg), "command"
            if str(cfg.get("mock_text") or "").strip():
                return str(cfg.get("mock_text") or "").strip(), "mock"
            raise
        except Exception as exc:      # noqa: BLE001
            if str(cfg.get("command") or "").strip():
                print("[voice] SenseVoice 不可用（%r），走显式配置的命令引擎" % (exc,),
                      file=sys.stderr, flush=True)
                return transcribe_command(wav_path, cfg), "command"
            if str(cfg.get("mock_text") or "").strip():
                return str(cfg.get("mock_text") or "").strip(), "mock"
            raise AsrError(
                "sensevoice_unavailable",
                "SenseVoice 加载失败：%r；请到面板「语音模型」重新校验/下载" % (exc,))
    raise AsrError("bad_engine", "未知识别引擎：%s" % engine)


def _rms(frame):
    """纯 Python RMS：不依赖 audioop（Python 3.13 起该模块已移除）。"""
    if not frame:
        return 0
    n = len(frame) // 2
    if n <= 0:
        return 0
    total = 0
    for i in range(0, n * 2, 2):
        v = frame[i] | (frame[i + 1] << 8)
        if v >= 32768:
            v -= 65536
        total += v * v
    return int(math.sqrt(total / n))


def _db(rms):
    if rms <= 0:
        return -90.0
    return 20.0 * math.log10(rms / 32768.0)


def _iter_frames(pcm):
    for i in range(0, len(pcm) - FRAME_SAMPLES * 2 + 1, FRAME_SAMPLES * 2):
        yield pcm[i:i + FRAME_SAMPLES * 2]


def capture_from_pcm(pcm, cfg, manual_stop=False):
    """对一段 16k/16-bit 单声道 PCM 做 VAD 切句，返回 (pcm, had_speech)。"""
    threshold = float(cfg.get("threshold_db") or -38)
    silence_frames = max(1, int(cfg.get("silence_ms") or 1200) // FRAME_MS)
    min_frames = max(1, int(cfg.get("min_speech_ms") or 500) // FRAME_MS)
    max_frames = max(1, int(cfg.get("max_seconds") or 15) * 1000 // FRAME_MS)
    pre = []
    out = []
    speaking = False
    voiced = 0
    quiet = 0
    emitted = 0
    total = 0
    for frame in _iter_frames(pcm):
        total += 1
        if total > max_frames:
            break
        d = _db(_rms(frame))
        active = d >= threshold
        if emitted == 0:
            emit({"event": "level", "db": round(d, 1),
                  "value": round(max(0.0, min(1.0, (d + 60) / 50.0)), 3)})
        emitted += 1
        if not speaking:
            pre.append(frame)
            pre = pre[-10:]
            if active:
                voiced += 1
                if voiced >= 3:
                    speaking = True
                    emit({"event": "speech"})
                    out.extend(pre)
            else:
                voiced = 0
            continue
        out.append(frame)
        if active:
            quiet = 0
            voiced += 1
        else:
            quiet += 1
            if quiet >= silence_frames and len(out) >= min_frames:
                break
            if manual_stop and len(out) >= min_frames:
                break
        if emitted % 3 == 0:
            emit({"event": "level", "db": round(d, 1),
                  "value": round(max(0.0, min(1.0, (d + 60) / 50.0)), 3)})
    return b"".join(out), bool(speaking and len(out) >= min_frames)


def pick_input_source(aec=True) -> str:
    """挑一个真实麦克风（带回声消除优先）。

    具体逻辑在 tv_audio_sources.py，和唤醒进程共用一份：parecord 不给
    --device 时用的是 PulseAudio 默认源，而默认源完全可以被设成
    alsa_output.*.monitor（声卡输出的回环）——这时候「录音」录的是电脑
    自己放的声音，屋里安静就永远是 -90dB，VAD 一句都切不出来。
    """
    try:
        import tv_audio_sources as tas
        return tas.pick_input_source(aec=aec)
    except Exception:
        pass
    try:
        out = subprocess.run(["pactl", "list", "short", "sources"],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    names = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            names.append(parts[1].strip())
    real = [n for n in names if not n.endswith(".monitor")]
    if not real:
        return ""
    for kw in ("usb-", "mic", "input"):
        for n in real:
            if kw in n.lower():
                return n
    return real[0]


class Recorder:
    """PulseAudio 优先，ALSA 兜底；命令只负责吐 16k/16-bit/单声道裸流。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.proc = None
        self.path = None
        self.stop_requested = False
        self.last_error = ""
        self.source = ""

    def _argv(self):
        device = str(self.cfg.get("device") or "").strip()
        parecord = shutil.which("parecord")
        if parecord:
            if not device:
                device = pick_input_source(bool(self.cfg.get("aec", True)))
                if device:
                    print("[voice] 自动选择输入源 %s" % device, file=sys.stderr, flush=True)
            self.source = device
            argv = [parecord, "--format=s16le", "--rate=16000", "--channels=1",
                    "--raw", "--latency-msec=50"]
            if device:
                argv.insert(1, "--device=%s" % device)
            return argv
        arecord = shutil.which("arecord")
        if not arecord:
            raise RuntimeError("系统没有 parecord/arecord，无法录音")
        argv = [arecord, "-q", "-r", "16000", "-c", "1", "-f", "S16_LE", "-t", "raw"]
        if device:
            argv.extend(["-D", device])
        return argv

    def open(self):
        self.path = None
        self.proc = subprocess.Popen(self._argv(), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return self

    def close(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        finally:
            self.proc = None

    def record(self):
        cfg = self.cfg
        threshold = float(cfg.get("threshold_db") or -38)
        silence_frames = max(1, int(cfg.get("silence_ms") or 1200) // FRAME_MS)
        min_frames = max(1, int(cfg.get("min_speech_ms") or 500) // FRAME_MS)
        max_frames = max(1, int(cfg.get("max_seconds") or 15) * 1000 // FRAME_MS)
        no_speech_frames = max(1, int(cfg.get("no_speech_timeout") or 6) * 1000 // FRAME_MS)
        pre, out = [], []
        speaking = False
        voiced = quiet = total = 0
        last_emit = 0.0
        while True:
            if self.stop_requested or _STOP:
                break
            if self.proc is None:
                break
            r, _, _ = select.select([self.proc.stdout, self.proc.stderr], [], [], 0.2)
            if self.proc.stderr in r:
                # parecord/arecord 的报错必须边录边抽走，否则管道写满会把
                # 录音进程卡住；同时保留尾部用来告诉用户麦克风为什么打不开。
                try:
                    chunk = os.read(self.proc.stderr.fileno(), 4096)
                    if chunk:
                        self.last_error = (self.last_error +
                                           chunk.decode("utf-8", "ignore"))[-400:]
                except OSError:
                    pass
            if not r:
                if self.proc.poll() is not None:
                    break
                continue
            if self.proc.stdout not in r:
                continue
            frame = self.proc.stdout.read(FRAME_SAMPLES * 2)
            if not frame:
                break
            total += 1
            if total > max_frames:
                break
            d = _db(_rms(frame))
            active = d >= threshold
            now = time.monotonic()
            if now - last_emit >= 0.09:
                emit({"event": "level", "db": round(d, 1),
                      "value": round(max(0.0, min(1.0, (d + 60) / 50.0)), 3)})
                last_emit = now
            if not speaking:
                pre.append(frame)
                pre = pre[-10:]
                if active:
                    voiced += 1
                    if voiced >= 3:
                        speaking = True
                        emit({"event": "speech"})
                        out.extend(pre)
                else:
                    voiced = 0
                    if total >= no_speech_frames:
                        break
                continue
            out.append(frame)
            if active:
                quiet = 0
                voiced += 1
            else:
                quiet += 1
                if quiet >= silence_frames and len(out) >= min_frames:
                    break
        if total == 0 and self.proc is not None:
            try:
                err = self.proc.stderr.read().decode("utf-8", "ignore").strip()
            except Exception:
                err = ""
            if err:
                self.last_error = err[-200:]
        return b"".join(out), bool(speaking and len(out) >= min_frames)

    def write_wav(self, pcm):
        fd, path = tempfile.mkstemp(prefix="fnos-voice-", suffix=".wav")
        os.close(fd)
        os.chmod(path, 0o600)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)
        self.path = path
        return path



def strip_wake_word(text, cfg):
    """唤醒词是在录音开始前说的，VAD 会把同一句话的头带进来。

    「你好飞牛，打开音乐」如果整句进了识别结果，意图解析就看到一条没有动词
    开头的句子。这里按配置里的唤醒词把开头那段剪掉，只留真正的指令。
    """
    text = " ".join(str(text or "").split())
    word = "".join(str(cfg.get("wake_word") or "").split())
    if not text or not word:
        return text
    compact = text.replace(" ", "")
    for cand in (word, word[:-1] if len(word) > 2 else "", word[:2]):
        if cand and compact.startswith(cand):
            return compact[len(cand):].lstrip("，,。.、 ")
    return text


def has_meaning(text):
    """识别结果里有没有实义字符（字母/数字/汉字）。

    SenseVoice 碰到只有环境噪声的片段会回一个「。」或「.」。以前这也算识别
    成功，接着去解析指令、解析不出就丢给 AI 助手：白跑一次大模型，屏幕上
    只闪一个句号，用户看到的就是「唤醒了但说什么都没反应」。纯标点/空白
    一律当没听清。
    """
    for ch in str(text or ""):
        try:
            if unicodedata.category(ch)[0] in ("L", "N"):
                return True
        except TypeError:
            continue
    return False


def run_record(cfg):
    global _STOP
    _STOP = False
    if not cfg.get("enabled", True):
        return fail("disabled", "语音输入已在面板关闭")
    try:
        rec = Recorder(cfg).open()
    except Exception as exc:
        return fail("no_mic", str(exc))
    try:
        emit({"event": "ready"})
        pcm, had_speech = rec.record()
    finally:
        rec.close()
    if not had_speech:
        if rec.last_error:
            return fail("no_mic", "麦克风打不开：%s" % rec.last_error)
        return fail("no_speech", "没有听到说话，请靠近麦克风再说一次")
    emit({"event": "recognizing"})
    path = rec.write_wav(pcm)
    try:
        text, engine = transcribe(path, cfg)
    except AsrError as exc:
        return fail(exc.code, str(exc))
    except Exception as exc:
        return fail("asr_failed", str(exc))
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    text = strip_wake_word(text, cfg)
    if not text or not has_meaning(text):
        return fail("empty_text", "识别结果为空，请再说一次")
    emit({"event": "text", "text": text, "engine": engine})
    return 0


def run_wav(path, cfg):
    try:
        pcm = _read_wav_pcm(path)
    except Exception as exc:
        return fail("bad_wav", str(exc))
    emit({"event": "ready"})
    pcm, had_speech = capture_from_pcm(pcm, cfg)
    if not had_speech:
        return fail("no_speech", "WAV 里没有检测到语音")
    emit({"event": "recognizing"})
    fd, tmp = tempfile.mkstemp(prefix="fnos-voice-", suffix=".wav")
    os.close(fd)
    os.chmod(tmp, 0o600)
    try:
        with wave.open(tmp, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)
        text, engine = transcribe(tmp, cfg)
    except AsrError as exc:
        return fail(exc.code, str(exc))
    except Exception as exc:
        return fail("asr_failed", str(exc))
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    text = strip_wake_word(text, cfg)
    if not text or not has_meaning(text):
        return fail("empty_text", "识别结果为空")
    emit({"event": "text", "text": text, "engine": engine})
    return 0


def list_devices():
    try:
        out = subprocess.run(["pactl", "list", "short", "sources"],
                             capture_output=True, text=True, timeout=3).stdout
    except Exception:
        out = ""
    sources = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            sources.append(parts[1])
    emit({"event": "devices", "sources": sources})


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="")
    ap.add_argument("--engine", default="")
    ap.add_argument("--mock-text", default="")
    ap.add_argument("--wav", default="")
    ap.add_argument("--threshold-db", type=float, default=None)
    ap.add_argument("--silence-ms", type=int, default=None)
    ap.add_argument("--max-seconds", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args(argv)
    cfg = load_config(args.config or None)
    for key, val in (("engine", args.engine), ("mock_text", args.mock_text)):
        if val:
            cfg[key] = val
    if args.threshold_db is not None:
        cfg["threshold_db"] = args.threshold_db
    if args.silence_ms is not None:
        cfg["silence_ms"] = args.silence_ms
    if args.max_seconds is not None:
        cfg["max_seconds"] = args.max_seconds
    if args.list_devices:
        list_devices()
        return 0
    if args.wav:
        return run_wav(args.wav, cfg)
    return run_record(cfg)


if __name__ == "__main__":
    def _sigint(_sig, _frame):
        # 启动器按 OK 结束录音：不直接退出，让录音循环收尾并识别已听内容
        global _STOP
        _STOP = True
    signal.signal(signal.SIGINT, _sigint)
    sys.exit(main())
