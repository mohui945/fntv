#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻语音识别服务：把模型在桌面会话里只加载一次。

为什么要有这个进程：语音键每按一次，启动器都会新起一个
fnos-tv-voice-input.py 子进程。Python 启动 + import 推理库约 0.35 秒，
Vosk 中文小模型加载 66MB 约 0.8 秒（SenseVoice int8 239MB 要 4~5 秒），
短句识别里一半以上的等待都花在重新加载模型上。这里把模型放在一个常驻
进程里，语音输入只发 wav 路径，拿回文字，省掉每次那一秒多。

两种引擎：
    sensevoice  SenseVoice int8（sherpa-onnx，中英日韩粤、带标点），
                由面板「语音模型」按需下载，默认路径
                /usr/local/share/fnos-tv-voice/sense-voice；语音指令默认引擎
    vosk        中文小模型 66MB，只用于唤醒词监听/显式排障，不再做指令兜底

J3455 实测 Vosk 小模型单句要 7.2~7.3 秒（1.95s 音频、单核 99%），当语音
指令兜底等于「按了没反应」。所以 auto 模式下 SenseVoice 没装时直接回
sensevoice_missing，让启动器提示去面板下载；显式 engine=vosk 仍允许（排障/
低速设备），但界面会标明慢。唤醒词走 wake_word.py，不依赖这个服务。

协议：UNIX socket 上一次请求一行 JSON，回一行 JSON。
    {"t":"ping"}                                -> {"ok":true,"version":6,"models":[...]}
    {"wav":"/tmp/x.wav","engine":"sensevoice","model":"..."} -> {"text":"..."}
    {"t":"unload"}                              -> {"ok":true} 释放内存中的识别模型
    {"t":"warm"}                                -> {"ok":true} 显式预热（录音开始/面板切常驻）
    {"t":"quit"}                                -> {"ok":true} 然后退出
失败一律回 {"ok":false,"code":"...","error":"..."}；code 让调用方能区分
「模型没下载」（不要再回退 Vosk）和普通识别失败。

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
# Vosk 模型同样有两处落点：面板下到 fnos-tv-voice，老路径留给早前随包的机器。
DEFAULT_MODELS = (Path("/usr/local/share/fnos-tv-voice/vosk-model-small-cn-0.22"),
                  Path("/usr/local/share/fnos-tv/vosk-model-small-cn-0.22"))


def default_model_dir():
    """第一个真实存在的默认模型目录，都没有就返回空串。"""
    for m in DEFAULT_MODELS:
        if m.is_dir():
            return str(m)
    return ""
SENSE_MODEL = Path("/usr/local/share/fnos-tv-voice/sense-voice")
CONF = Path.home() / ".config" / "fnos-desktop" / "voice.json"
SHARED = Path("/var/lib/fnos-tv/shared/voice.json")
MIRROR = Path("/usr/local/share/fnos-tv/voice.json")
SAMPLE_RATE = 16000
CHUNK = 1600                      # 100ms 一帧，和识别器的内部帧长对齐
PROTOCOL = 6                      # 和启动器的 ping/pong 握手版本，改协议就 +1
COLD_IDLE_SECONDS = 60            # 冷启动默认：开机不加载，用后空闲 60 秒释放
LOG_PATH = "/tmp/fnos-tv-asr-%d.log" % os.getuid()
for _p in VOICE_PY_DIRS:
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


class AsrRequestError(RuntimeError):
    """带机器可读 code 的请求错误，调用方据此决定要不要提示下载。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = str(code or "asr_failed")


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
    """读 shared/voice.json（兼容旧家目录与旧镜像），读不到就当空配置。"""
    for path in (SHARED, CONF, MIRROR):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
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

    def _release_models(self, reason=""):
        """释放内存中的模型；下一次识别会用冷启动方式重新加载。"""
        with self.lock:
            if not self.models:
                return False
            log("释放已加载模型 %s%s" % (
                ", ".join("%s:%s" % k for k in sorted(self.models)),
                ("（%s）" % reason) if reason else ""))
            self.models.clear()
        # sherpa/onnxruntime 释放对象后 glibc 仍可能把大块堆留在进程里，
        # 主动 gc + malloc_trim 才能把 RSS 真正还给系统。
        import gc
        gc.collect()
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:           # noqa: BLE001 — 非 glibc 环境忽略
            pass
        return True

    def _cold_start(self):
        if self.model_dir:
            return False
        return not bool(read_voice_conf().get("asr_keep_warm", False))

    def warm_up(self, force=False):
        """预热本地识别模型；冷启动默认下开机不加载，录音前由启动器显式 force 预热。

        规则：
          - `--model` 显式给了目录 = 排障用的 Vosk，照旧加载；
          - `engine=vosk` 显式选择 = 加载 Vosk（面板会警告慢）；
          - `engine=auto|sensevoice` 且 SenseVoice 装全 = 预热 SenseVoice；
          - 其余情况（没下载 SenseVoice / 用 HTTP/命令/mock）不加载任何本地
            模型。尤其不再偷偷加载 Vosk：J3455 上它单句 7 秒，既不能兜底，
            又白白占 150MB 内存。
        """
        if not force and self._cold_start():
            log("冷启动模式：不预热识别模型")
            return
        if self.model_dir:
            kind, target = "vosk", self.model_dir
        else:
            cfg = read_voice_conf()
            engine = str(cfg.get("engine") or "auto")
            sense_dir = str(cfg.get("sense_model") or "").strip() or str(SENSE_MODEL)
            if engine == "vosk":
                found = default_model_dir()
                if found:
                    kind, target = "vosk", found
                else:
                    log("engine=vosk 但默认 Vosk 模型不在，跳过预热")
                    return
            elif engine in ("auto", "sensevoice"):
                if str(cfg.get("http_url") or "").strip():
                    log("配置了 HTTP 识别接口，跳过本地模型预热")
                    return
                if sense_ready(sense_dir):
                    kind, target = "sensevoice", sense_dir
                else:
                    log("SenseVoice 未下载，跳过预热；语音指令会提示去面板下载"
                        "（Vosk 只留给唤醒词，不再兜底）")
                    return
            else:
                log("engine=%s 不需要本地模型，跳过预热" % engine)
                return
        try:
            self._load(kind, target)
        except Exception as exc:      # noqa: BLE001 — 加载失败不该拖死服务
            log("默认模型预热失败：%r" % (exc,))
            # 刻意不落 Vosk：把 7 秒的兜底从「悄悄发生」变成「明确提示下载」，
            # 否则用户只会觉得语音键坏了。显式 engine=vosk 才走 Vosk。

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

    def resolve_request(self, engine, model_dir):
        """把请求里的 engine/model 归一成 (engine, 实际目录)。

        auto 只认 SenseVoice；没下载就返回 sensevoice_missing，**绝不**偷偷
        落到 Vosk。Vosk 只在 engine=vosk 显式请求时使用。
        """
        engine = str(engine or "").strip().lower()
        if engine == "sense":
            engine = "sensevoice"
        model_dir = str(model_dir or "").strip()
        if engine in ("", "auto"):
            target = model_dir or str(SENSE_MODEL)
            if sense_ready(target):
                return "sensevoice", target
            alt = str(SENSE_MODEL)
            if target != alt and sense_ready(alt):
                return "sensevoice", alt
            raise AsrRequestError(
                "sensevoice_missing",
                "语音指令需要 SenseVoice：请到面板「语音模型」下载（约253MB）。"
                "Vosk 只用于唤醒词，不再兜底语音指令。")
        if engine == "sensevoice":
            target = model_dir or str(SENSE_MODEL)
            if not sense_ready(target):
                raise AsrRequestError(
                    "sensevoice_missing",
                    "SenseVoice 模型或推理库不完整：请到面板「语音模型」"
                    "重新下载/校验")
            return "sensevoice", target
        if engine == "vosk":
            target = model_dir or self.model_dir or default_model_dir()
            if not os.path.isdir(target):
                target = default_model_dir()
            if not target or not os.path.isdir(target):
                raise AsrRequestError(
                    "vosk_missing",
                    "Vosk 模型没下载完：请等面板安装后自动下载，或改用 SenseVoice")
            return "vosk", target
        raise AsrRequestError("bad_engine", "不支持的识别引擎：%s" % engine)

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
            kind = str(req.get("t") or "").strip()
            if kind == "ping":
                self._reply(conn, {"ok": True, "version": PROTOCOL,
                                   "models": [list(k) for k in sorted(self.models)]})
                return
            if kind == "unload":
                self._release_models("面板请求")
                self._reply(conn, {"ok": True,
                                   "models": [list(k) for k in sorted(self.models)]})
                return
            if kind == "warm":
                # 显式预热用于：录音开始时与收音并行加载、面板切常驻内存。
                # 它不受冷启动拦截，否则冷启动默认下录音前预热永远不生效。
                self.last_active = time.monotonic()
                self.warm_up(force=True)
                self._reply(conn, {"ok": True,
                                   "models": [list(k) for k in sorted(self.models)]})
                return
            if kind == "quit":
                self._reply(conn, {"ok": True})
                self.stop = True
                return
            wav = str(req.get("wav") or "").strip()
            if not wav:
                raise ValueError("缺少 wav")
            engine = str(req.get("engine") or "").strip().lower()
            model_dir = str(req.get("model") or "").strip() or self.model_dir
            engine, model_dir = self.resolve_request(engine, model_dir)
            self.last_active = time.monotonic()
            t0 = time.monotonic()
            text = self.transcribe(wav, engine, model_dir)
            log("转写完成 %s %.2fs：%s" % (engine, time.monotonic() - t0,
                                       text[:40] or "(空)"))
            self.last_active = time.monotonic()
            self._reply(conn, {"text": text})
        except AsrRequestError as exc:
            log("请求被拒（%s）：%s" % (exc.code, exc))
            self._reply(conn, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:      # noqa: BLE001 — 单次请求失败只回错误
            log("请求失败：%r" % (exc,))
            self._reply(conn, {"ok": False, "code": "asr_failed",
                               "error": str(exc)})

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
                if (self.models and self._cold_start()
                        and time.monotonic() - self.last_active
                        > COLD_IDLE_SECONDS):
                    self._release_models("空闲 %ds 自动释放" % COLD_IDLE_SECONDS)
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
