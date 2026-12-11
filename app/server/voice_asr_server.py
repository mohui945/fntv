#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻语音识别服务：把模型在桌面会话里只加载一次。

为什么要有这个进程：语音键每按一次，启动器都会新起一个
fnos-tv-voice-input.py 子进程。Python 启动 + import 推理库约 0.35 秒，
Vosk 中文小模型加载 66MB 约 0.8 秒（SenseVoice int8 239MB 要 4~5 秒），
短句识别里一半以上的等待都花在重新加载模型上。这里把模型放在一个常驻
进程里，语音输入只发 wav 路径，拿回文字，省掉每次那一秒多。

两种引擎：
    vosk        中文小模型 66MB，随包装好，永远可用的兜底
    sensevoice  SenseVoice int8（sherpa-onnx，中英日韩粤、带标点），
                由面板「语音模型」按需下载，默认路径
                /usr/local/share/fnos-tv-voice/sense-voice

没有下载 SenseVoice、或加载失败时，warm_up 和请求都会落到 Vosk，不会
出现「按了语音键没反应」。

协议：UNIX socket 上一次请求一行 JSON，回一行 JSON。
    {"t":"ping"}                                -> {"ok":true,"version":4,"models":[...]}
    {"wav":"/tmp/x.wav","engine":"sensevoice","model":"..."} -> {"text":"..."}
    {"t":"quit"}                                -> {"ok":true} 然后退出
失败一律回 {"ok":false,"error":"..."}，调用方据此回退到本地加载。

进程由启动器（桌面会话，普通用户）拉起，桌面退出时收掉；也可手工运行
调试（--socket /tmp/fnos-tv-asr-$UID.sock）。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import signal
import socket
import sys
import threading
import time
import wave
from pathlib import Path

# 推理库有两个来源：随包的 vosk 在 fnos-tv/voice-py；SenseVoice 的
# sherpa-onnx 在面板下载目录 fnos-tv-voice/voice-py（升级不会清）。
VOICE_PY_DIRS = (Path("/usr/local/share/fnos-tv/voice-py"),
                 Path("/usr/local/share/fnos-tv-voice/voice-py"))
VOICE_PY_DIR = VOICE_PY_DIRS[0]
DEFAULT_MODEL = Path("/usr/local/share/fnos-tv/vosk-model-small-cn-0.22")
SENSE_MODEL = Path("/usr/local/share/fnos-tv-voice/sense-voice")
CONF = Path.home() / ".config" / "fnos-desktop" / "voice.json"
SAMPLE_RATE = 16000
CHUNK = 1600                      # 100ms 一帧，和识别器的内部帧长对齐
PROTOCOL = 4                      # 和启动器的 ping/pong 握手版本，改协议就 +1
LOG_PATH = "/tmp/fnos-tv-asr-%d.log" % os.getuid()
for _p in VOICE_PY_DIRS:
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def log(msg):
    """自己写文件，不依赖启动器的 QProcess 重定向。

    QProcess.setStandardOutputFile 在真机上没把文件建出来（实测 1.11.137
    桌面会话里 /tmp/fnos-tv-asr-1000.log 根本不存在），输出全进了没有人读的
    管道——量小的时候看着没事，攒满 64KB 就会把服务卡死。这里自己 append，
    启动器那边把管道直接丢 /dev/null。

    FNTV-12：服务是常驻的，日志不能只 append 不轮转，超过 2MB 滚一份。
    """
    line = "[asr] %s\n" % msg
    try:
        if os.path.getsize(LOG_PATH) > 2 * 1024 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".1")
    except OSError:
        pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass
    try:
        sys.stderr.write(line)
        sys.stderr.flush()
    except OSError:
        pass


def sense_ready(path) -> bool:
    """模型文件 + 推理库都在才算可用（只查 onnx 会漏掉 .so 没解压的情况）。"""
    d = str(path or "")
    if not d:
        return False
    if not (os.path.isfile(os.path.join(d, "model.int8.onnx"))
            and os.path.isfile(os.path.join(d, "tokens.txt"))):
        return False
    for base in VOICE_PY_DIRS:
        pkg = base / "sherpa_onnx"
        if (pkg / "__init__.py").is_file() and glob.glob(str(pkg / "lib" / "_sherpa_onnx*.so")):
            return True
    return False


def read_voice_conf():
    """读桌面用户的 voice.json，只取预热需要的三项；读不到就当 auto。"""
    try:
        with open(CONF, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        return {}
    return {}


class AsrServer:
    def __init__(self, socket_path, model_dir="", idle_seconds=0, parent_pid=0,
                 threads=0):
        self.socket_path = socket_path
        self.model_dir = str(model_dir or "").strip()
        self.idle_seconds = max(0, int(idle_seconds or 0))
        self.parent_pid = int(parent_pid or 0)
        self.threads = max(0, int(threads or 0))     # 0 = 用配置里的 sense_threads
        self.models = {}
        self.lock = threading.Lock()
        self.last_active = time.monotonic()
        self.stop = False
        self.sock = None

    # ---------------- 模型

    def _load(self, kind, model_dir):
        """按 (引擎, 目录) 缓存模型。加载同一份只发生一次，这是省时间的全部意义。"""
        key = (kind, model_dir)
        with self.lock:
            cached = self.models.get(key)
            if cached is not None:
                return cached
            # 同一时刻只驻留一种引擎：SenseVoice 约 320MB、Vosk 约 160MB，
            # 都留着在小机器上会互相拖慢解码。
            if self.models:
                log("换引擎，卸掉已加载的 %s" %
                    ", ".join("%s:%s" % k for k in self.models))
                self.models.clear()
            for p in VOICE_PY_DIRS:
                if p.is_dir() and str(p) not in sys.path:
                    sys.path.insert(0, str(p))
            t0 = time.monotonic()
            if kind == "sensevoice":
                try:
                    from sherpa_onnx import OfflineRecognizer
                except ImportError as exc:
                    raise RuntimeError("未安装 sherpa-onnx：%r（到面板『语音模型』"
                                       "重新下载）" % (exc,))
                threads = self.threads
                if not threads:
                    threads = int(read_voice_conf().get("sense_threads") or 3)
                rec = OfflineRecognizer.from_sense_voice(
                    model=os.path.join(model_dir, "model.int8.onnx"),
                    tokens=os.path.join(model_dir, "tokens.txt"),
                    num_threads=max(1, min(8, threads)), use_itn=True)
            else:
                try:
                    from vosk import Model, SetLogLevel
                except ImportError as exc:
                    raise RuntimeError("未安装 vosk：%r" % (exc,))
                SetLogLevel(-1)
                rec = Model(model_dir)
            log("模型已加载 %s %s（%.2fs）" % (kind, model_dir,
                                          time.monotonic() - t0))
            self.models[key] = rec
            return rec

    def warm_up(self):
        """启动即加载默认模型，这样第一句也不用等加载。

        只有配置里真的选了 SenseVoice（或 auto）且模型装全了才预热它：
        没下载的人没必要让一个 320MB 的模型常驻内存。预热失败就退回 Vosk。
        """
        if self.model_dir:
            kind, target = "vosk", self.model_dir
        else:
            cfg = read_voice_conf()
            engine = str(cfg.get("engine") or "auto")
            sense_dir = str(cfg.get("sense_model") or "").strip() or str(SENSE_MODEL)
            if engine in ("auto", "sensevoice") and sense_ready(sense_dir):
                kind, target = "sensevoice", sense_dir
            elif DEFAULT_MODEL.is_dir():
                kind, target = "vosk", str(DEFAULT_MODEL)
            else:
                log("没有可用的默认模型目录，等请求里再指定")
                return
        try:
            self._load(kind, target)
        except Exception as exc:      # noqa: BLE001 — 加载失败不该拖死服务
            log("默认模型预热失败：%r" % (exc,))
            if kind == "sensevoice" and DEFAULT_MODEL.is_dir():
                try:
                    self._load("vosk", str(DEFAULT_MODEL))
                    log("SenseVoice 不可用，已回落到 Vosk")
                except Exception as exc2:   # noqa: BLE001
                    log("Vosk 兜底也失败：%r" % (exc2,))

    # ---------------- 识别

    def _transcribe_vosk(self, wav_path, model_dir):
        model = self._load("vosk", model_dir)
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(model, SAMPLE_RATE)
        rec.SetWords(False)
        with wave.open(wav_path, "rb") as wf:
            while True:
                chunk = wf.readframes(CHUNK)
                if not chunk:
                    break
                rec.AcceptWaveform(chunk)
        data = json.loads(rec.FinalResult())
        return str(data.get("text") or "").replace(" ", "").strip()

    def _transcribe_sense(self, wav_path, model_dir):
        rec = self._load("sensevoice", model_dir)
        with wave.open(wav_path, "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                raise RuntimeError("WAV 必须是 16k 单声道 16-bit")
            if wf.getframerate() != SAMPLE_RATE:
                raise RuntimeError("WAV 采样率必须是 16000")
            pcm = wf.readframes(wf.getnframes())
        try:
            import numpy as np
            samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        except Exception:             # noqa: BLE001 — 没 numpy 也能跑，只是慢一点
            import array
            arr = array.array("h")
            arr.frombytes(pcm)
            samples = [v / 32768.0 for v in arr]
        stream = rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        rec.decode_stream(stream)
        return str(stream.result.text or "").strip()

    def transcribe(self, wav_path, kind, model_dir):
        if kind == "sensevoice":
            return self._transcribe_sense(wav_path, model_dir)
        return self._transcribe_vosk(wav_path, model_dir)

    # ---------------- 服务

    def handle(self, conn):
        try:
            conn.settimeout(30)
            line = conn.makefile("rb").readline()
            if not line:
                return
            req = json.loads(line.decode("utf-8", "ignore"))
            if not isinstance(req, dict):
                raise ValueError("请求必须是 JSON 对象")
            self.last_active = time.monotonic()
            kind = str(req.get("t") or "").strip()
            if kind == "ping":
                self._reply(conn, {"ok": True, "version": PROTOCOL,
                                   "models": [list(k) for k in sorted(self.models)]})
                return
            if kind == "quit":
                self._reply(conn, {"ok": True})
                self.stop = True
                return
            wav = str(req.get("wav") or "").strip()
            if not wav:
                raise ValueError("缺少 wav")
            model_dir = str(req.get("model") or "").strip() or self.model_dir
            engine = str(req.get("engine") or "").strip().lower()
            if engine == "sense":
                engine = "sensevoice"
            if engine not in ("vosk", "sensevoice"):
                engine = "sensevoice" if sense_ready(model_dir) else "vosk"
            if not model_dir:
                if engine == "sensevoice" and sense_ready(SENSE_MODEL):
                    model_dir = str(SENSE_MODEL)
                elif DEFAULT_MODEL.is_dir():
                    model_dir, engine = str(DEFAULT_MODEL), "vosk"
            if not model_dir:
                raise RuntimeError("没有可用的默认模型目录")
            t0 = time.monotonic()
            text = self.transcribe(wav, engine, model_dir)
            log("转写完成 %s %.2fs：%s" % (engine, time.monotonic() - t0,
                                       text[:40] or "(空)"))
            self.last_active = time.monotonic()
            self._reply(conn, {"text": text})
        except Exception as exc:      # noqa: BLE001 — 单次请求失败只回错误
            log("请求失败：%r" % (exc,))
            self._reply(conn, {"ok": False, "error": str(exc)})

    @staticmethod
    def _reply(conn, obj):
        try:
            conn.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass

    def _watch_parent(self):
        if not self.parent_pid:
            return
        while not self.stop:
            time.sleep(1)
            try:
                os.kill(self.parent_pid, 0)
            except OSError:
                log("父进程 %d 已退出，服务收尾" % self.parent_pid)
                self.stop = True
                return

    def _probe(self):
        """socket 上已经有可用实例就不要再起一个。"""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.4)
                s.connect(self.socket_path)
                s.sendall(b'{"t":"ping"}\n')
                reply = json.loads(s.makefile("rb").readline() or b"{}")
                return bool(reply.get("ok"))
        except (OSError, ValueError):
            return False

    def serve(self):
        if os.path.exists(self.socket_path):
            if self._probe():
                log("已有常驻服务在 %s，本次不再启动" % self.socket_path)
                return 0
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        sock.listen(16)
        sock.settimeout(1.0)
        self.sock = sock
        log("常驻识别服务就绪 %s（pid=%d）" % (self.socket_path, os.getpid()))
        threading.Thread(target=self.warm_up, daemon=True).start()
        threading.Thread(target=self._watch_parent, daemon=True).start()
        while not self.stop:
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                if self.idle_seconds and (time.monotonic() - self.last_active
                                          > self.idle_seconds):
                    log("空闲 %ds，退出" % self.idle_seconds)
                    break
                continue
            except OSError:
                break
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()
        return 0

    def cleanup(self):
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", default="/tmp/fnos-tv-asr-%d.sock" % os.getuid())
    ap.add_argument("--model", default="",
                    help="Vosk 模型目录（留空按 voice.json 的引擎设置）")
    ap.add_argument("--threads", type=int, default=0,
                    help="SenseVoice 推理线程数（0 = 用配置里的 sense_threads）")
    ap.add_argument("--idle-seconds", type=int, default=0,
                    help="空闲多少秒后退出，0 表示跟随桌面会话常驻")
    ap.add_argument("--parent", type=int, default=0, help="父进程 pid，父退出即收尾")
    args = ap.parse_args(argv)
    server = AsrServer(args.socket, args.model, args.idle_seconds, args.parent,
                       args.threads)

    def _stop(_sig, _frame):
        server.stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        rc = server.serve()
    finally:
        server.cleanup()
    return rc


if __name__ == "__main__":
    sys.exit(main())
