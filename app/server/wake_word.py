#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻唤醒词监听：等一句「你好飞牛」，然后当作用户按了遥控器语音键。

为什么单独一个常驻进程：
  遥控器语音键是「按了才录」，唤醒要先听。监听必须一直在跑，又不能占住
  启动器的 Qt 主线程（Vosk 解码会周期性卡几十毫秒），所以独立进程。它只做
  三件事——听、判断有没有那句唤醒词、通过本地 socket 把请求丢给启动器；
  录音/识别/执行全部复用按语音键那套，不在这里另起一条链路。

几个刻意的取舍：
  * 麦克风走 tv_audio_sources.pick_input_source(aec=True)：默认带 PulseAudio
    回声消除，否则电视机自己放的台词会被当成说话，把唤醒词按错词识别出来。
  * 识别器带语法白名单（只允许唤醒词的几个词 + [unk]），既省 CPU 又几乎
    不会把电视对白听成唤醒词。
  * 录音不设固定时长：靠 VAD。唤醒后交给语音键那套（默认 3 秒无人声收尾）。
  * 唤醒词、回应语、开关都在 shared/voice.json（/var/lib/fnos-tv/shared）里，
    本进程每 15 秒重读一次，面板改完不用重开桌面；旧家目录配置只作回退。

日志：/tmp/fnos-tv-wake.log（同时写 stderr，启动器收进自己的日志）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CONF = Path.home() / ".config" / "fnos-desktop" / "voice.json"
SHARED = Path("/var/lib/fnos-tv/shared/voice.json")
MIRROR = Path("/usr/local/share/fnos-tv/voice.json")
# 语音运行时与模型有两处落点，必须都算候选：2.7.93 起面板把下载来的东西
# （vosk 包、Vosk 模型、SenseVoice）统一放进 /usr/local/share/fnos-tv-voice，
# 而 /usr/local/share/fnos-tv 仍是每次安装重铺的那一层，里面只剩随包的依赖
# （cffi / srt / tqdm）。只认老路径的话，唤醒会在「模型没下载」上一直打转，
# 实际上模型早就在新目录里下好了。
VOICE_PY_DIR = Path("/usr/local/share/fnos-tv/voice-py")
VOICE_STORE_DIR = Path("/usr/local/share/fnos-tv-voice")
VOICE_PY_DIRS = (VOICE_STORE_DIR / "voice-py", VOICE_PY_DIR)
DEFAULT_VOSK_MODELS = (VOICE_STORE_DIR / "vosk-model-small-cn-0.22",
                       VOICE_PY_DIR.parent / "vosk-model-small-cn-0.22")
TTS_DIR = Path("/usr/local/share/fnos-tv/tts")
LOG_PATH = Path("/tmp/fnos-tv-wake.log")

DEFAULTS = {
    "wake_enabled": True,
    "wake_word": "你好飞牛",
    "wake_reply": "主人我在",
    "aec": True,
    "device": "",
    "threshold_db": -38,
    "vosk_model": "",
}

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2

_STOP = False
LOG_MAX = 512 * 1024
DEBUG = False


def log(msg):
    line = "[wake %s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, file=sys.stderr, flush=True)
    # 文件日志只是方便事后查：路径拿不到权限就算了，不能连 stderr 一起断。
    # 注意 stat() 本身在文件不存在时抛 FileNotFoundError，先判 exists。
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX:
            LOG_PATH.write_text("", encoding="utf-8")
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_config(path=None):
    cfg = dict(DEFAULTS)
    for p in ([Path(path)] if path else [SHARED, CONF, MIRROR]):
        try:
            data = json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
            break
    return cfg


# ---- 唤醒词匹配 -----------------------------------------------------------
# Vosk 中文模型是按词解码的，唤醒词整体（如「你好飞牛」）通常不在词表里，
# 所以语法里把整词和可能的切分一起交上去，模型会自己丢掉不认识的那些。
_KEEP = set("abcdefghijklmnopqrstuvwxyz0123456789")


def clean_text(text):
    out = []
    for ch in str(text or "").lower():
        if ch in _KEEP or "一" <= ch <= "鿿":
            out.append(ch)
    return "".join(out)


def grammar_words(phrase):
    p = clean_text(phrase)
    if not p:
        return ["[unk]"]
    words = [p]
    if len(p) >= 3:
        # 常见切分：前两字 + 后两字（「你好|飞牛」），再退到单字
        words.append(p[:2])
        words.append(p[2:])
        words.append(p[-2:])
    words.extend(list(p))
    words.append("[unk]")
    return sorted(set(w for w in words if w))


def phrase_hit(text, phrase):
    """唤醒词判定：先找整串，再放宽到「错一个字」的近似命中。"""
    t = clean_text(text)
    p = clean_text(phrase)
    if not t or not p:
        return False
    if p in t:
        return True
    if len(p) < 4:
        return False
    # 4 个字的唤醒词不给容错：带语法的识别器只会吐这几个字，多容一个字
    # 反而让「你好」「飞」这类半句误触发。长词才留一个字的余地。
    slack = 1 if len(p) >= 5 else 0
    for i in range(0, len(t) - len(p) + 2):
        win = t[i:i + len(p)]
        if len(win) < len(p) - slack:
            continue
        same = sum(1 for a, b in zip(win, p) if a == b)
        if same >= len(p) - slack and same >= 2:
            return True
    return False


# ---- 发声（机械男声） -----------------------------------------------------
def _pinyin_text(text):
    """把中文转成带声调数字的拼音。

    为什么必须转：espeak-ng 的 cmn 音色是「latin as English」——汉字进去
    它按英文字母念，实测「主人我在」出的是 `(en)ZV55Tr'i:55…` 这种音素，
    听着根本不像中文。它真正能说中文的音色是 cmn-latn-pinyin，只吃拼音，
    所以这里先把汉字转拼音（pypinyin 随包带，离线可用）。
    """
    pdir = str(Path("/usr/local/share/fnos-tv/pinyin"))
    if pdir not in sys.path:
        sys.path.insert(0, pdir)
    try:
        from pypinyin import lazy_pinyin, Style
    except Exception as exc:      # 没装就当不支持，退回老路
        log("拼音库不可用：%r" % (exc,))
        return ""
    import re
    parts = []
    for chunk in re.split(r"([，。！？、；：,.!?;:\s]+)", str(text)):
        if not chunk:
            continue
        if re.match(r"[，。！？、；：,.!?;:\s]+", chunk):
            parts.append(",")          # 标点换成停顿
            continue
        parts.append(" ".join(lazy_pinyin(chunk, style=Style.TONE3,
                                          neutral_tone_with_five=True)))
    return " ".join(parts).replace(" ,", ",")


def _tts_argv(text):
    """拼一条 espeak-ng 命令。优先用随包带的副本（离线机器上没有 apt 也能出声）。"""
    bundled = TTS_DIR / "espeak-ng"
    if bundled.is_file():
        # 低音高 + 稍慢 = 机械男声；机械感来自 espeak 的合成方式，正合适
        py = _pinyin_text(text)
        return [str(bundled), "-v", "cmn-latn-pinyin" if py else "cmn",
                "-p", "18", "-s", "150", "-a", "150",
                "--stdout", py or text], {
            "ESPEAK_DATA_PATH": str(TTS_DIR / "data"),
            "LD_LIBRARY_PATH": str(TTS_DIR / "lib"),
        }
    py = _pinyin_text(text)
    exe = None
    for cand in ("espeak-ng", "espeak"):
        for p in os.environ.get("PATH", "").split(":"):
            if p and os.path.isfile(os.path.join(p, cand)):
                exe = os.path.join(p, cand)
                break
        if exe:
            break
    if not exe:
        return None, {}
    return [exe, "-v", "cmn-latn-pinyin" if py else "cmn", "-p", "18", "-s", "150",
            "-a", "150", "--stdout", py or text], {}


def split_pieces(text, max_len=36):
    """把一段话切成适合「一句一句读 + 一句一句显示」的小块。

    按句读切，超长的再按逗号/顿号切一刀，还超就硬切。字幕同步靠它：
    每块读完才换下一句，读者跟得上，也方便中途按键叫停。
    """
    text = " ".join(str(text or "").split())
    if not text:
        return []
    out, buf = [], ""
    for ch in text:
        buf += ch
        if ch in "。！？!?；;\n" and len(buf.strip()) >= 2:
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    pieces = []
    for seg in out:
        if len(seg) <= max_len:
            pieces.append(seg)
            continue
        # 长的按逗号再切，实在不行按字数硬切
        part = ""
        for ch in seg:
            part += ch
            if ch in "，、,：: " and len(part) >= max_len // 2:
                pieces.append(part.strip())
                part = ""
            elif len(part) >= max_len:
                pieces.append(part.strip())
                part = ""
        if part.strip():
            pieces.append(part.strip())
    return [x for x in pieces if x]


_TTS_ENGINE = {"mod": None, "tried": False}


def _tts_engine():
    """按绝对路径拿 tts_engine（懒加载，避免和它互相 import 成环）。

    唤醒回应语也要跟回答同一个音色——用户听到的两个声音不该一个播音腔、
    一个机械音。这里只调用「合成到文件 + 播」这两步，不调 tts_engine.speak()：
    那个函数失败时会反过来调本模块的 speak()，就成了递归。
    """
    if _TTS_ENGINE["tried"]:
        return _TTS_ENGINE["mod"]
    _TTS_ENGINE["tried"] = True
    key = "fnos_tv_tts_engine"
    mod = sys.modules.get(key)
    if mod is not None:
        _TTS_ENGINE["mod"] = mod
        return mod
    try:
        import importlib.util
        # 唤醒进程跑的是 /usr/local/bin/fnos-tv-wake-word.py，同目录里没有
        # tts_engine.py（2.5.15 就是栽在「复制过去的脚本 import 不到兄弟模块」），
        # 所以按候选目录逐个找，不能只看 __file__ 旁边。
        appdest = (os.environ.get("TRIM_APPDEST") or "").strip()
        bases = [Path(__file__).resolve().parent]
        if appdest:
            bases.append(Path(appdest) / "server")
        bases += [
            Path("/var/apps/fnos-desktop/target/server"),
            Path("/var/apps/fnos-desktop/server"),
            Path("/usr/local/apps/@appcenter/fnos-desktop/server"),
            Path("/usr/local/bin"),
        ]
        path = None
        for base in bases:
            cand = base / "tts_engine.py"
            if cand.is_file():
                path = cand
                break
        if path is None:
            log("找不到 tts_engine.py，回应语只能用机械音")
            return None
        spec = importlib.util.spec_from_file_location(key, str(path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
        _TTS_ENGINE["mod"] = mod
        return mod
    except Exception as exc:                    # noqa: BLE001
        log("回应语音模块加载失败：%r" % (exc,))
        return None


_CACHE_DIR = Path(tempfile.gettempdir()) / "fnos-tv-tts-cache"
_CACHE_MAX = 8


def _cache_path(text):
    """回应语的缓存文件名。key 里带音色，换了音色自然换文件，播不到旧的。"""
    voice = ""
    engine = _tts_engine()
    if engine is not None:
        try:
            voice = str(engine.edge_voice() or "")
        except Exception:                       # noqa: BLE001
            voice = ""
    raw = (voice + "|" + str(text or "")).encode("utf-8")
    digest = hashlib.sha1(raw).hexdigest()[:16]
    return _CACHE_DIR / ("say-%s.wav" % digest)


def _prune_cache():
    """只留最近几条：回应语就一两句，缓存不该在 /tmp 里越堆越多。"""
    try:
        files = sorted(_CACHE_DIR.glob("say-*.wav"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in files[_CACHE_MAX:]:
        try:
            os.unlink(str(old))
        except OSError:
            pass


def _speak_edge(text, app_name, cache=False, play=True):
    """播音腔念一句；成功返回 True，没有播音腔运行时返回 False。

    cache=True 时把 wav 留在缓存目录里（唤醒回应语这种固定短句），下次直接播，
    省掉每次 1~2 秒的合成；play=False 只合成不播，供改配置后预先热缓存。
    """
    engine = _tts_engine()
    if engine is None:
        return False
    path = None
    if cache:
        try:
            path = _cache_path(text)
        except Exception:                       # noqa: BLE001
            path = None
    if path is not None and path.is_file():
        try:
            if path.stat().st_size > 1000:
                if not play:
                    return True
                return bool(engine.play_piece(str(path), app_name=app_name))
        except OSError:
            pass
    tmp = tempfile.NamedTemporaryFile(prefix="fnos-wake-", suffix=".wav", delete=False)
    tmp.close()
    kept = False
    try:
        used = engine.synthesize_piece(text, tmp.name)
        if not used:
            log("播音腔合成没结果（edge-tts 运行时不可用），这一句退回机械音")
            return False
        if path is not None:
            try:
                _CACHE_DIR.mkdir(parents=True, exist_ok=True)
                os.chmod(str(_CACHE_DIR), 0o755)
                # 先写临时再改名：别让另一半读到只写了一半的 wav
                os.replace(tmp.name, str(path))
                os.chmod(str(path), 0o644)
                kept = True
                _prune_cache()
                if not play:
                    return True
            except OSError as exc:
                log("回应语缓存写入失败：%r" % (exc,))
        return bool(engine.play_piece(str(path if kept else tmp.name),
                                      app_name=app_name))
    except Exception as exc:                    # noqa: BLE001
        log("播音腔念回应语失败：%r" % (exc,))
        return False
    finally:
        if not kept:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass


def warm_reply(text):
    """改动回应语/音色后先把缓存热好，下次唤醒立刻出声。"""
    text = " ".join(str(text or "").split())
    if not text:
        return False
    ok = _speak_edge(text, "fnos-tv-wake-reply-warm", cache=True, play=False)
    log("回应语已预合成：%s" % ("成功" if ok else "失败（下次唤醒现合成）"))
    return ok


def _prewarm_reply(text):
    """后台把回应语合成进缓存，别占着监听线程。"""
    text = " ".join(str(text or "").split())
    if not text:
        return

    def work():
        # 边缘网络偶发抽风（实测同一句 1.5 秒成功、偶尔直接失败）：预热失败
        # 就隔几秒再来，别让下一次唤醒白等一次合成。
        for attempt in range(3):
            try:
                if warm_reply(text):
                    return
            except Exception as exc:            # noqa: BLE001
                log("预热回应语失败：%r" % (exc,))
            if attempt < 2:
                time.sleep(3)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def speak(text, app_name="fnos-tv-wake-reply", cache=False):
    """把回应语播出来。必须走 PulseAudio（paplay），不能直接怼 ALSA：
    AEC 要拿默认 sink 的 monitor 当参考，绕过 PulseAudio 的回声就减不掉。

    cache=True 走缓存（唤醒回应语这种固定短句）：第一次合成后留在盘上，
    之后唤醒零等待；音色或文案一变，key 跟着变，不会播到旧的。
    """
    text = " ".join(str(text or "").split())
    if not text:
        return False
    # 先试播音腔（edge-tts，和 AI 回答同一个音色），不行再退回 espeak 机械音。
    if _speak_edge(text, app_name, cache=cache):
        return True
    argv, extra_env = _tts_argv(text)
    if not argv:
        log("没找到 espeak-ng，回应语跳过（可 apt install espeak-ng）")
        return False
    tmp = tempfile.NamedTemporaryFile(prefix="fnos-wake-", suffix=".wav", delete=False)
    tmp.close()
    env = dict(os.environ)
    env.update(extra_env)
    try:
        with open(tmp.name, "wb") as fh:
            rc = subprocess.run(argv, stdout=fh, stderr=subprocess.DEVNULL,
                                env=env, timeout=10).returncode
        if rc != 0 or os.path.getsize(tmp.name) < 1000:
            log("合成回应语失败 rc=%s" % rc)
            return False
        # 必须给一个独立的应用名：PulseAudio 的 module-stream-restore 会按
        # application.name 记住静音状态，而「静下正在播的内容」正好用同一个
        # paplay 静过音，新起的这条流会被它自动恢复成静音——回应语就哑了。
        subprocess.run(["paplay",
                        "--property=application.name=" + str(app_name),
                        "--property=media.role=event",
                        tmp.name], stderr=subprocess.DEVNULL, timeout=15)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log("播放回应语失败：%r" % (exc,))
        return False
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


# ---- 唤醒后把请求交给启动器 ----------------------------------------------
_MUTE_LOCK = {"ids": [], "apps": [], "sink": False, "at": 0.0}

# 自动静音标记：桌面那边靠它区分「用户自己按的静音」和「唤醒流程临时压的静音」。
# 两件事必须分开：手动静音要常驻角标提示，自动静音这几秒要是也去亮角标，
# 用户会以为电视被静音了。
AUTO_MUTE_MARK = "/tmp/fnos-tv-auto-mute"
# 回复播报期间跨进程互斥：桌面进程在播 TTS 时，唤醒进程的
# restore_after_command() 看到这里有活着的持有者，就先把恢复动作让出来，
# 否则音乐会在 AI 回答念到一半时自己恢复出声。每个持有 token 一个文件，
# 进程异常退出后靠 pid 存活探测清理。
SPEECH_HOLD_DIR = Path(tempfile.gettempdir()) / ("fnos-tv-speech-hold-%d" % os.getuid())
_SPEECH_HOLD_TTL = 1800.0
_SPEECH_APPS = frozenset((
    "fnos-tv-ai-answer",
    "fnos-tv-wake-reply",
    "fnos-tv-wake-reply-warm",
    "fnos-tv-tts-preview",
))
_HOLD_SEQ = 0
_HOLD = {
    "lock": threading.RLock(),
    "generation": 0,
    "tokens": {},          # token -> marker Path / None
    "ids": set(),
    "apps": set(),
    "stop": None,
    "thread": None,
    "unmuted_sink": False,
}


def _pactl(*args):
    try:
        r = subprocess.run(["pactl"] + list(args), capture_output=True, text=True,
                           timeout=5, env=dict(os.environ, LANG="C", LC_ALL="C"))
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _sink_inputs():
    """[(流号, 是否已静音, 应用名)]，跳过回声消除自己那条内部参考流。

    `pactl get-sink-input-mute` 这台机器的 pactl 上不认（回「未指定有效的
    命令」），所以整段 `pactl list sink-inputs` 自己解析。回声消除模块会把
    播放内容当参考信号挂在一条内部流上，静它没有意义，也不该动。
    """
    _rc, out = _pactl("list", "sink-inputs")
    items = []
    for block in out.split("Sink Input #")[1:]:
        sid = block.splitlines()[0].strip()
        muted = False
        internal = False
        app = ""
        for line in block.splitlines():
            st = line.strip()
            if st.startswith("Mute:"):
                # 中文版 pulseaudio 在 LANG=C 下也回「静音：是 / 否」
                muted = ("yes" in st.lower()) or ("是" in st)
            elif st.startswith("Driver:"):
                internal = "echo-cancel" in st
            elif st.startswith("application.name ="):
                app = st.split("=", 1)[1].strip().strip('"')
        if sid.isdigit() and not internal:
            items.append((sid, muted, app))
    return items


_RECOVER = {"apps": [], "until": 0.0}


def _recover_sweep():
    """恢复输出后的几秒内兜底解静音。

    PulseAudio 的 module-stream-restore 按 application.name 记住静音状态，
    播放器在这几秒里重建一条流，新流会自动带回静音；一次性扫一遍抓不到它，
    所以在 8 秒窗口里每帧顺手把同名应用的静音流解掉。
    """
    if speech_hold_active():
        return
    if not _RECOVER["apps"] or time.monotonic() > _RECOVER["until"]:
        return
    for sid, muted, app in _sink_inputs():
        if muted and app in _RECOVER["apps"]:
            _input_mute(sid, False)
            log("补解静音：%s（流 %s 是刚重建的）" % (app, sid))


def _sink_mute_state():
    """整条输出当前是否静音；None = 问不出来。"""
    _rc, out = _pactl("get-sink-mute", "@DEFAULT_SINK@")
    st = out.lower()
    if "yes" in st or "是" in st:
        return True
    if "no" in st or "否" in st:
        return False
    return None


def _sink_mute(on):
    return _pactl("set-sink-mute", "@DEFAULT_SINK@", "1" if on else "0")[0] == 0


def _input_mute(sid, on):
    return _pactl("set-sink-input-mute", sid, "1" if on else "0")[0] == 0


def mute_for_command():
    """把「正在播的内容」静音，让用户说的指令进干净麦克风。

    静的是音频流，不是整条 sink：回应语「主人我在」是唤醒之后才新起的一条
    流，sink 一静它自己也哑了；只静已经在响的那几条，内容停了、回应照播。

    记账时不看这条流当时是不是已经静着——PulseAudio 的 module-stream-restore
    会按 application.name 记住静音，播放器重建流（换首歌、切应用）时新流
    一上来就是静音，这种「上一轮留下的静音」如果当成用户自己按的就不管，
    就会一条歌永远没声音。这里一律记进 restore 名单，唤醒结束时统一解掉。
    """
    _MUTE_LOCK["ids"] = []
    _MUTE_LOCK["apps"] = []
    _MUTE_LOCK["sink"] = False
    items = _sink_inputs()
    ids, apps = [], []
    for sid, muted, app in items:
        if not muted and not _input_mute(sid, True):
            continue
        ids.append(sid)
        if app and app not in apps:
            apps.append(app)
    if ids:
        _MUTE_LOCK["ids"] = ids
        _MUTE_LOCK["apps"] = apps
        log("唤醒命中，先静下正在播的声音（%d 条流），等指令录完再恢复" % len(ids))
    _MUTE_LOCK["at"] = time.monotonic()


def stop_output_for_listen():
    """回应语说完、开始录指令时，把整条输出停掉。

    只静内容流挡不住「系统提示音、别的播放器新起的流、边角音效」这些噪声，
    它们会直接混进正在录的那句指令里。这里整条 sink 静音，录完一起恢复。
    """
    if _sink_mute_state() is True:      # 用户本来就静音着，别记账
        return
    _sink_mute(True)
    _MUTE_LOCK["sink"] = True
    try:
        with open(AUTO_MUTE_MARK, "w") as fh:
            fh.write("%d" % int(time.time()))
    except OSError:
        pass
    log("开始录音，输出已静默")


def restore_after_command(force=False):
    if not force and speech_hold_active():
        return False
    ids, _MUTE_LOCK["ids"] = _MUTE_LOCK["ids"], []
    apps, _MUTE_LOCK["apps"] = _MUTE_LOCK["apps"], []
    sink, _MUTE_LOCK["sink"] = _MUTE_LOCK["sink"], False
    left = 0
    for sid in ids:
        if _input_mute(sid, False):
            left += 1
    # 播放器若在这几秒里重建了流，新流会按 module-stream-restore 的记忆
    # 一起静音，按应用名补一刀，别让用户的音乐停在静音上
    for sid, muted, app in _sink_inputs():
        if muted and app in apps and _input_mute(sid, False):
            left += 1
    if sink:
        _sink_mute(False)
        try:
            os.unlink(AUTO_MUTE_MARK)
        except OSError:
            pass
    if apps:
        _RECOVER["apps"] = apps
        _RECOVER["until"] = time.monotonic() + 8.0
    if ids or sink:
        log("指令录完，恢复输出（%d 条流%s）" % (left, "，输出已解除静默" if sink else ""))
    return True


def _is_speech_app(app):
    name = str(app or "").strip()
    return name in _SPEECH_APPS or name.startswith("fnos-tv-tts-")


def _auto_mute_active(ttl=30.0):
    try:
        return time.time() - os.path.getmtime(AUTO_MUTE_MARK) < ttl
    except OSError:
        return False


def _write_hold_file(token):
    try:
        d = Path(SPEECH_HOLD_DIR)
        d.mkdir(parents=True, exist_ok=True, mode=0o755)
        base = "%d-%s" % (os.getpid(),
                          hashlib.sha1(str(token).encode("utf-8")).hexdigest()[:12])
        path = d / base
        tmp = d / (base + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("%d\n" % os.getpid())
        os.chmod(str(tmp), 0o644)
        os.replace(str(tmp), str(path))
        return path
    except OSError as exc:
        log("写回复静音标记失败：%r" % (exc,))
        return None


def _remove_hold_file(path):
    if path is None:
        return
    try:
        os.unlink(str(path))
    except OSError:
        pass


def speech_hold_active():
    """是否有人正在播报回复（跨进程，靠标记目录里的存活 pid 判断）。"""
    try:
        d = Path(SPEECH_HOLD_DIR)
        if not d.is_dir():
            return False
        now = time.time()
    except OSError:
        return False
    active = False
    for p in d.iterdir():
        try:
            if now - p.stat().st_mtime > _SPEECH_HOLD_TTL:
                os.unlink(str(p))
                continue
            pid = int(p.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            continue
        if pid <= 0:
            continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            _remove_hold_file(p)
            continue
        except PermissionError:
            active = True
            continue
        active = True
    return active


def _hold_sweep_locked():
    """回复播报期间，新出现的其他音频流也一并压住（跳过 TTS 自己）。"""
    st = _HOLD
    added = 0
    for sid, muted, app in _sink_inputs():
        if _is_speech_app(app) or muted:
            continue
        if _input_mute(sid, True):
            st["ids"].add(sid)
            if app:
                st["apps"].add(app)
            added += 1
    if added:
        log("回复播报：补静下新出现的音频流（%d 条）" % added)


def _hold_watch(gen, stop):
    while not stop.wait(0.25):
        with _HOLD["lock"]:
            if _HOLD.get("generation") != gen or not _HOLD["tokens"]:
                return
            try:
                _hold_sweep_locked()
            except Exception as exc:          # noqa: BLE001
                log("回复播报巡检异常：%r" % (exc,))


def _hold_begin_locked(token):
    st = _HOLD
    st["tokens"][token] = _write_hold_file(token)
    if len(st["tokens"]) > 1:
        return
    st["ids"] = set()
    st["apps"] = set()
    st["unmuted_sink"] = False
    auto = _auto_mute_active()
    if auto and _sink_mute_state() is True:
        if _sink_mute(False):
            st["unmuted_sink"] = True
            try:
                os.unlink(AUTO_MUTE_MARK)
            except OSError:
                pass
            log("回复播报：解除聆听期的输出静默")
    ids, apps = [], []
    for sid, muted, app in _sink_inputs():
        if _is_speech_app(app):
            continue
        if auto:
            # 唤醒流程自己静过音的流也要记上账，播报结束后一并还给用户；
            # 此时如果刚好被别处解开，补一刀重新静音。
            if not muted and not _input_mute(sid, True):
                continue
            ids.append(sid)
            if app:
                apps.append(app)
        elif not muted and _input_mute(sid, True):
            ids.append(sid)
            if app:
                apps.append(app)
    st["ids"].update(ids)
    st["apps"].update(apps)
    if ids:
        log("回复播报：先静下其他声音（%d 条流：%s）"
            % (len(ids), "、".join(sorted(set(apps)) or ["未命名"])))
    st["generation"] += 1
    gen = st["generation"]
    stop = threading.Event()
    st["stop"] = stop
    st["thread"] = threading.Thread(target=_hold_watch, args=(gen, stop),
                                    name="speech-audio-hold", daemon=True)
    st["thread"].start()


def hold_other_audio(token=None):
    """豆芽开始回复时调用：静下其他音频流，返回本次持有 token。

    只静音其他流，不静整条输出，否则 TTS 自己也被静掉。多个 token 嵌套时
    按引用计数，最后一个释放才恢复。跨进程标记让唤醒进程不要提前恢复输出。
    """
    global _HOLD_SEQ
    with _HOLD["lock"]:
        if token is None:
            _HOLD_SEQ += 1
            token = "speech-%d-%d" % (os.getpid(), _HOLD_SEQ)
        token = str(token)
        if token in _HOLD["tokens"]:
            return token
        _hold_begin_locked(token)
        return token


def release_other_audio(token=None):
    """回复播报结束：恢复被本次播报压住的其他音频流。"""
    with _HOLD["lock"]:
        st = _HOLD
        if not st["tokens"]:
            return False
        paths = []
        if token is None:
            paths = list(st["tokens"].values())
            st["tokens"].clear()
        else:
            token = str(token)
            if token not in st["tokens"]:
                return False
            paths.append(st["tokens"].pop(token))
        if st["tokens"]:
            for p in paths:
                _remove_hold_file(p)
            return True
        # 最后一个持有者：停巡检、恢复声音，再撤跨进程标记
        st["generation"] += 1
        stop, st["stop"] = st["stop"], None
        if stop is not None:
            stop.set()
        ids = set(st["ids"])
        apps = set(st["apps"])
        st["ids"].clear()
        st["apps"].clear()
        st["unmuted_sink"] = False
        try:
            targets = set(ids)
            for sid, muted, app in _sink_inputs():
                if muted and app in apps and not _is_speech_app(app):
                    targets.add(sid)
            restored = 0
            for sid in sorted(targets, key=lambda x: (not str(x).isdigit(), str(x))):
                if _input_mute(sid, False):
                    restored += 1
            if targets:
                log("回复播报结束，恢复其他声音（%d 条流）" % restored)
        finally:
            for p in paths:
                _remove_hold_file(p)
        return bool(targets)


def trigger_launcher():
    path = "/tmp/fnos-tv-voice-%d" % os.getuid()
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        sock.connect(path)
        sock.sendall(b"start wake")
        sock.close()
        return True
    except OSError as exc:
        log("唤醒请求没人接：%s" % exc)
        return False


_SESSION_CACHE = {"at": 0.0, "val": False}


def voice_session_active(ttl=0.8):
    """语音键那套录音进程还活着的话，别再触发一次，也别和白喂帧抢 CPU。

    每帧都去 pgrep 一次会 fork 一个进程（33 次/秒），实测把常驻 CPU 抬到
    9%；这里按 ttl 缓存结果，常态开销降到每秒一次。
    """
    now = time.monotonic()
    if now - _SESSION_CACHE["at"] < ttl:
        return _SESSION_CACHE["val"]
    _SESSION_CACHE["at"] = now
    try:
        # 必须带上 python3 前缀再匹配：只写文件名时，任何命令行里碰巧出现
        # 这串字样的进程（编辑器、tail 日志、调试 shell）都会被当成「正在录音」，
        # 唤醒就此一直停在 paused，喊多少遍都没反应。
        out = subprocess.run(["pgrep", "-f", r"python3 .*/fnos-tv-voice-input\.py"],
                             capture_output=True, text=True, timeout=2).stdout
        _SESSION_CACHE["val"] = bool(out.strip())
        return _SESSION_CACHE["val"]
    except (OSError, subprocess.SubprocessError):
        return False


class Listener:
    def __init__(self, cfg, cfg_path=None, wav=None):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.model = None
        self.proc = None
        self.source = ""
        self.wav_path = wav or ""
        self.wav_fh = None
        # 设备热插拔（tv_audio_devices 的事件线程置位）：主循环每帧看一眼，
        # 变成立刻复核输入源，不再按时间节流。
        self._dev_dirty = False
        self._dev_event = threading.Event()
        self._watch = None

    # --- 模型
    def load_model(self):
        if self.model is not None:
            return self.model
        model_dir = str(self.cfg.get("vosk_model") or "").strip()
        if model_dir and not os.path.isdir(model_dir):
            log("配置的 Vosk 目录不存在，改用默认目录：%s" % model_dir)
            model_dir = ""
        if not model_dir:
            for _m in DEFAULT_VOSK_MODELS:
                if _m.is_dir():
                    model_dir = str(_m)
                    break
        if not model_dir:
            raise RuntimeError("没有可用的 Vosk 中文模型（%s 都不存在）"
                               % "、".join(str(m) for m in DEFAULT_VOSK_MODELS))
        for _p in VOICE_PY_DIRS:
            if _p.is_dir() and str(_p) not in sys.path:
                sys.path.insert(0, str(_p))
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        t0 = time.monotonic()
        self.model = Model(model_dir)
        log("唤醒模型已加载 %.1fs（%s）" % (time.monotonic() - t0, model_dir))
        return self.model

    def new_recognizer(self):
        from vosk import KaldiRecognizer
        gram = json.dumps(grammar_words(self.cfg.get("wake_word")), ensure_ascii=False)
        return KaldiRecognizer(self.model, SAMPLE_RATE, gram)

    # --- 麦克风
    def open_mic(self, device=None):
        if self.wav_path:
            # 自检模式：不从麦克风读，按 30ms 一帧喂一段 WAV，其余流程完全一样
            import wave
            self.wav_fh = wave.open(self.wav_path, "rb")
            self.source = "自检wav"
            log("自检模式：从 %s 逐帧喂入" % self.wav_path)
            return
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import tv_audio_sources as tas
        device = str(device if device is not None
                     else (self.cfg.get("device") or "")).strip()
        if not device:
            device = tas.pick_input_source(aec=bool(self.cfg.get("aec", True)))
        if not device:
            raise RuntimeError("找不到可用的麦克风")
        self.source = device
        parecord = shutil.which("parecord")
        if not parecord:
            raise RuntimeError("系统缺少 parecord（随包音频组件未部署）")
        argv = [parecord, "--device=%s" % device, "--format=s16le",
                "--rate=%d" % SAMPLE_RATE, "--channels=1", "--raw",
                "--latency-msec=80"]
        self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, bufsize=0)
        log("唤醒监听已开：%s（回声消除%s）" % (
            device, "开" if device == tas.EC_SOURCE else "关"))

    def close_mic(self):
        if self.wav_fh is not None:
            try:
                self.wav_fh.close()
            except Exception:
                pass
            self.wav_fh = None
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
            except OSError:
                pass

    def read_frame(self):
        """读满一帧；进程死了返回 None。"""
        if self.wav_fh is not None:
            data = self.wav_fh.readframes(FRAME_SAMPLES)
            if len(data) < FRAME_BYTES:
                return None
            return data
        if self.proc is None:
            return None
        buf = b""
        while len(buf) < FRAME_BYTES:
            chunk = self.proc.stdout.read(FRAME_BYTES - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def open_mic_wait(self):
        """没有麦克风就等着，不要退出。

        真机（2026-12-15）：USB 麦克风拔着开机、或者用户拔插了一下，
        open_mic() 抛「找不到可用的麦克风」，进程随即退出；systemd 隔几秒
        拉一次，日志刷满，而插回去之后仍要等下一次重启才活过来——用户看到
        的就是「语音唤醒再也叫不醒了」。设备是外部条件，等它回来比死掉好。
        设备回来了由 tv_audio_devices 的事件把状态机带上，这里只管别退出。
        """
        first = True
        while not _STOP:
            try:
                self.open_mic()
                if not first:
                    log("麦克风回来了（%s），继续监听" % self.source)
                return
            except Exception as exc:        # noqa: BLE001
                if first:
                    log("暂时没有可用的麦克风（%s），等设备事件，期间不退出" % exc)
                    first = False
                self._dev_event.wait(1.0)
                self._dev_event.clear()
        raise RuntimeError("已收到停止信号")

    # --- 输入源复核
    def resync_source(self):
        """麦克风/默认输出变了就重开一路，不重启整个进程。

        为什么要跟着默认输出走：回声消除的参考信号挂在默认 sink 上，插上
        3.5mm 音响、默认输出从 HDMI 换成模拟口之后，参考信号还挂在旧 sink
        就减错声音——电视对白漏进拾音，唤醒词和指令都会跟着乱。

        返回 True 表示已经重开过（调用方要重建识别器）。
        """
        if self.wav_path or not self.source:
            return False
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import tv_audio_sources as tas
            want = (str(self.cfg.get("device") or "").strip()
                    or tas.pick_input_source(aec=bool(self.cfg.get("aec", True))))
        except Exception as exc:            # noqa: BLE001
            log("复核输入源失败：%s" % exc)
            return False
        if not want or want == self.source:
            return False
        log("输入源变了（%s -> %s），重开监听" % (self.source, want))
        self.close_mic()
        try:
            self.open_mic(device=want)
        except Exception as exc:            # noqa: BLE001
            self.source = ""
            log("重开麦克风失败：%s（等下一轮重试）" % exc)
        return True

    # --- 主循环
    def run(self):
        try:
            self._run()
        finally:
            # 监听退出/重启时先收掉设备订阅和录音进程：原来每次异常重启都会
            # 泄漏一组 DeviceWatch/pactl subscribe，几十次后把 PulseAudio
            # 客户端连接打满，反过来触发 30 秒一次的重启循环。
            if self._watch is not None:
                try:
                    self._watch.stop()
                except Exception:           # noqa: BLE001
                    pass
                self._watch = None
            self.close_mic()
            # 自检模式（--wav）命中后直接结束，也要把静音还回去，
            # 否则整条输出会一直哑着，用户只能以为电视坏了
            restore_after_command(force=bool(self.wav_path) or not speech_hold_active())
            self.close_mic()

    def _run(self):
        # 先起事件订阅再等麦克风：开机没插 USB 麦克风时也能在插上那一刻
        # 被事件唤醒，而不是靠 sleep 轮询。回调只置标志，不动状态机。
        if not self.wav_path:
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import tv_audio_devices as tad

                def _mark(_kinds):
                    self._dev_dirty = True
                    self._dev_event.set()

                self._watch = tad.DeviceWatch(_mark, log=log)
                self._watch.start()
            except Exception as exc:        # noqa: BLE001
                log("设备监听没起来（不影响唤醒）：%s" % exc)
        self.open_mic_wait()
        # 麦克风就绪后才加载 Vosk：没有麦克风（例如家用 NAS 主机没装
        # parecord）的机器不白占一百多 MB 唤醒模型内存。
        self.load_model()
        rec = self.new_recognizer()
        floor = -70.0
        tail_until = 0.0
        silent_frames = 0
        last_trigger = 0.0
        was_paused = False
        cfg_check = time.monotonic()
        warmed_reply = " ".join(str(self.cfg.get("wake_reply") or "").split())
        _prewarm_reply(warmed_reply)
        while not _STOP:
            # 指令那段录完了（或用户一直没说话、被 3 秒静音收掉）就恢复输出
            # 2 秒宽限：录音进程从收到 socket 到真起来要一会儿，这期间
            # 判定是「没有会话」，不能刚静音就立刻自己恢复。
            _recover_sweep()
            if ((_MUTE_LOCK["ids"] or _MUTE_LOCK["sink"])
                    and time.monotonic() - _MUTE_LOCK["at"] > 2.0
                    and not voice_session_active(0.3)
                    and not speech_hold_active()):
                restore_after_command()
            frame = self.read_frame()
            if frame is None and self.wav_fh is not None:
                log("自检 wav 读完，退出")
                break
            if frame is None:
                log("麦克风流断了，3 秒后重开")
                time.sleep(3)
                self.close_mic()
                self.open_mic()
                rec = self.new_recognizer()
                continue

            # 设备热插拔：事件到达后下一帧立刻复核输入源（不再按 2 秒节流）。
            if self._dev_dirty:
                self._dev_dirty = False
                if self.resync_source():
                    rec = self.new_recognizer()

            # 面板可能刚改过唤醒词：定期重读，改词立即生效
            if time.monotonic() - cfg_check > 15:
                cfg_check = time.monotonic()
                fresh = load_config(self.cfg_path)
                if (fresh.get("wake_word"), fresh.get("wake_enabled"),
                        fresh.get("device"), fresh.get("aec")) != (
                        self.cfg.get("wake_word"), self.cfg.get("wake_enabled"),
                        self.cfg.get("device"), self.cfg.get("aec")):
                    log("唤醒配置变了，重启监听")
                    self.cfg = fresh
                    break
                # 回应语或音色改了：立刻把新的一句热合成好，下次唤醒直接播。
                # key 里带文案和音色，旧缓存不会被拿出来播。
                want_reply = " ".join(str(fresh.get("wake_reply") or "").split())
                if want_reply != warmed_reply:
                    log("回应语改了（%r -> %r），重新预热缓存"
                        % (warmed_reply, want_reply))
                    warmed_reply = want_reply
                    self.cfg = fresh
                    _prewarm_reply(want_reply)
                # 面板换了回答音色：回应语缓存是按「音色+文案」存的，换音色等于
                # 换 key，得先把新音色的那句热好，否则唤醒要等 1~2 秒合成。
                engine = _tts_engine()
                if engine is not None:
                    try:
                        now_voice = str(engine.edge_voice() or "")
                    except Exception:           # noqa: BLE001
                        now_voice = ""
                    if now_voice != getattr(self, "_wake_voice", None):
                        self._wake_voice = now_voice
                        log("回答音色为 %s，预热回应语缓存" % (now_voice or "-"))
                        _prewarm_reply(warmed_reply)
                # 默认输出换了（比如插上 3.5mm 音响）：回声消除的参考信号
                # 还挂旧 sink 就减错声音，这里顺手让选源自我纠正一次，
                # 源变了就重开一路，不重启整个进程。
                if self.resync_source():
                    rec = self.new_recognizer()

            samples = struct.unpack("<%dh" % FRAME_SAMPLES, frame)
            rms = math.sqrt(sum(float(x) * x for x in samples) / FRAME_SAMPLES)
            db = 20.0 * math.log10(max(1.0, rms) / 32768.0)
            if db < floor:
                floor = 0.9 * floor + 0.1 * db
            else:
                floor = 0.995 * floor + 0.005 * db
            # 自适应门限：跟着房间噪声底走（回声消除后噪声底常在 -65 上下，
            # 再拿面板那个按原始麦克风定的 -38 去卡，小声一点的字就喂不进去）。
            # 下限定在 -58：安静房间里噪声尖峰不会自己把识别器叫醒。
            gate = max(floor + 9.0, -58.0)
            speaking = db > gate

            if speaking:
                tail_until = time.monotonic() + 0.7
                silent_frames = 0
            elif time.monotonic() > tail_until:
                silent_frames += 1
                # 静音一小段就重置，避免把上一句的残词拼进下一次唤醒
                if silent_frames == 40:
                    rec = self.new_recognizer()

            # 语音键那次录音正在跑：不当唤醒、也不喂帧（它自己也在录同一路）
            paused = (time.monotonic() - last_trigger < 2.5) or voice_session_active()
            if paused:
                if not was_paused:
                    rec = self.new_recognizer()
                    was_paused = True
                continue
            was_paused = False
            if not speaking and time.monotonic() > tail_until:
                continue

            if rec.AcceptWaveform(frame):
                text = json.loads(rec.Result()).get("text", "")
            else:
                text = json.loads(rec.PartialResult()).get("partial", "")
            if not text:
                continue
            if DEBUG:
                log("识别到 %r" % text)
            word = self.cfg.get("wake_word") or DEFAULTS["wake_word"]
            if not phrase_hit(text, word):
                continue

            last_trigger = time.monotonic()
            log("命中唤醒词 %r（听到 %r）" % (word, text))
            rec = self.new_recognizer()
            reply = str(self.cfg.get("wake_reply") or "")
            # 先压住正在播的内容，再放「主人我在」：回应语是另一条流，不受影响。
            # 回复期间挂跨进程标记，避免其他路径提前恢复声音跟回应语叠在一起。
            mute_for_command()
            reply_token = hold_other_audio("wake-reply")
            try:
                speak(reply, cache=True)
            finally:
                release_other_audio(reply_token)
            # 回应语放完再停整条输出：说话人的指令要在干净环境里录
            stop_output_for_listen()
            _MUTE_LOCK["at"] = time.monotonic()
            if not trigger_launcher():
                restore_after_command()
                continue


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="")
    ap.add_argument("--debug", action="store_true", help="把每句识别结果打进日志")
    ap.add_argument("--wav", default="", help="自检：按帧喂一段 16k 单声道 wav 代替麦克风")
    args = ap.parse_args(argv)
    global DEBUG
    DEBUG = bool(args.debug)
    cfg_path = args.config or None
    while not _STOP:
        cfg = load_config(cfg_path)
        if not cfg.get("wake_enabled", True):
            log("唤醒词已在面板关闭，15 秒后再看")
            for _ in range(15):
                if _STOP:
                    return 0
                time.sleep(1)
            continue
        try:
            Listener(cfg, cfg_path, args.wav).run()
            if args.wav:
                return 0
        except Exception as exc:      # noqa: BLE001 — 常驻进程不能因为一次异常就退
            log("监听异常：%r" % (exc,))
            time.sleep(3)
    return 0


if __name__ == "__main__":
    def _term(_sig, _frame):
        global _STOP
        _STOP = True
    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    sys.exit(main())
