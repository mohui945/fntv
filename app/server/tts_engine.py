"""回答语音：优先用克隆声线，没装成退回合成的机械音。

为什么单独一层
--------------
2.5.14 的教训：朗读、字幕、浮层三件事都塞在启动器里，启动器又跑在
/usr/local/bin，`import wake_word` 直接 ModuleNotFoundError，AI 回答一个字都
没念出来（真机日志「朗读模块不可用」）。现在把发声单独成模块，启动器只调
`speak()`，内部自己决定用哪套引擎、失败怎么退。

克隆声线由 install_voice_clone.sh 装到 /usr/local/share/fnos-tv/voice-clone：
  ref.wav        参考音频（16k 单声道，5~15 秒）
  say.py         合成脚本（跑在 voice-clone/venv 里的 python）
  ready.json     装好了的标记（含引擎名、参考音频时长）
没这个标记就说明没装克隆，直接走 espeak-ng + pypinyin 的机械音。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

VOICE_DIR = Path("/usr/local/share/fnos-tv/voice-clone")
READY = VOICE_DIR / "ready.json"
SAY = VOICE_DIR / "say.py"
VENV_PY = VOICE_DIR / "venv" / "bin" / "python"
LOG_PATH = Path("/tmp/fnos-tv-wake.log")

# 播音腔：edge-tts（微软神经语音，免费无 key）。运行时放在升级不会清空的
# fnos-tv-voice 目录；需要换位置时可用 FNTV_EDGE_TTS_DIR 指定，代码里不写死
# 某个数据卷或开发机路径。目录里要有带 edge_tts 包的 venv（bin/python）。
EDGE_DIRS = (Path("/usr/local/share/fnos-tv-voice/edge-tts"),)
_EDGE_ENV = (os.environ.get("FNTV_EDGE_TTS_DIR") or "").strip()
if _EDGE_ENV:
    EDGE_DIRS = (Path(_EDGE_ENV),) + EDGE_DIRS
EDGE_SAY_NAME = "edge_say.py"
EDGE_VOICE_DEFAULT = "zh-CN-XiaoxiaoNeural"

# 合成超过这个秒数就当失败（电视上等一句话等到这里是不可接受的）
DEFAULT_TIMEOUT = 45
EDGE_TIMEOUT = 20


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write("[tts %s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


def _load_sibling(name):
    """按绝对路径加载 server 目录里的模块（启动器跑在 /usr/local/bin）。"""
    import importlib.util
    import sys
    bases = [os.path.dirname(os.path.abspath(__file__))]
    _appdest = (os.environ.get("TRIM_APPDEST") or "").strip()
    if _appdest:
        bases.append(os.path.join(_appdest, "server"))
    bases += [
        "/var/apps/fnos-desktop/target/server",
        "/var/apps/fnos-desktop/server",
        "/usr/local/apps/@appcenter/fnos-desktop/server",
        "/usr/local/bin",
    ]
    for base in bases:
        path = os.path.join(base, name + ".py")
        if not os.path.isfile(path):
            continue
        key = "fnos_tv_" + name
        if key in sys.modules:
            return sys.modules[key]
        spec = importlib.util.spec_from_file_location(key, path)
        if spec is None or spec.loader is None:
            continue
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
        return mod
    return None


def cloned_ready():
    """克隆引擎装好了没有。"""
    if not (READY.is_file() and SAY.is_file() and VENV_PY.is_file()):
        return False
    try:
        with open(READY, encoding="utf-8") as fh:
            info = json.load(fh)
    except (OSError, ValueError):
        return False
    return bool(info.get("engine"))


def clone_info():
    try:
        with open(READY, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def synthesize_clone(text, out_path, timeout=DEFAULT_TIMEOUT):
    """用克隆模型合成到 out_path（wav）。成功返回 True。"""
    if not cloned_ready():
        return False
    started = time.time()
    try:
        proc = subprocess.run([str(VENV_PY), str(SAY), "--text", text,
                               "--out", str(out_path)],
                              capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log("克隆合成失败：%r" % (exc,))
        return False
    cost = time.time() - started
    if proc.returncode != 0 or not os.path.isfile(out_path):
        tail = (proc.stderr or b"").decode("utf-8", "ignore")[-300:]
        log("克隆合成 rc=%s 用时 %.1fs %s" % (proc.returncode, cost, tail.strip()))
        return False
    try:
        size = os.path.getsize(out_path)
    except OSError:
        return False
    if size < 2000:
        log("克隆合成产物太小（%d 字节）" % size)
        return False
    log("克隆合成 %d 字ok，用时 %.1fs（%.2fx 实时）"
        % (len(text), cost, cost / max(0.5, len(text) / 5.0)))
    return True


def _edge_paths():
    """找到可用的 edge-tts 运行时，返回 (say.py 路径, python 路径) 或 None。"""
    here = os.path.dirname(os.path.abspath(__file__))
    for base in EDGE_DIRS:
        say = base / EDGE_SAY_NAME
        py = base / "bin" / "python"
        if say.is_file() and py.is_file():
            return say, py
    # 包内自带的脚本（随 fpk 装到 server 目录），python 仍来自上面两个目录
    for base in EDGE_DIRS:
        py = base / "bin" / "python"
        if py.is_file() and os.path.isfile(os.path.join(here, EDGE_SAY_NAME)):
            return Path(os.path.join(here, EDGE_SAY_NAME)), py
    return None


def edge_ready():
    return _edge_paths() is not None


def _conf_voice():
    """面板里选的音色（desktop.conf 的 tts_voice）。读不到就当没配。"""
    path = os.path.join(os.environ.get("TRIM_PKGETC",
                                       "/var/apps/fnos-desktop/etc"),
                        "desktop.conf")
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("tts_voice="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def set_runtime_voice(voice):
    """把音色写到桌面进程读得到的地方。

    为什么不能只写 desktop.conf：那份配置是 0600 root:root（里面有面板密码），
    桌面进程是普通用户，读不到；面板改完音色、电视还用旧声音就是这么来的
    （2.5.17 真机复现）。所以同时写一份 0644 的 voice.txt 给运行时用。
    """
    voice = str(voice or "").strip()
    if not voice:
        return False
    for base in EDGE_DIRS:
        if not base.is_dir():
            continue
        path = base / "voice.txt"
        try:
            tmp = str(path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(voice + "\n")
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
            os.chmod(base, 0o755)
        except OSError as exc:
            log("写运行时音色失败：%r" % (exc,))
            continue
        return True
    return False


def edge_voice():
    """音色优先级：面板配置 > edge-tts 目录里的 voice.txt > 默认标准女声。"""
    voice = _conf_voice()
    if voice:
        return voice
    for base in EDGE_DIRS:
        path = base / "voice.txt"
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text
    return EDGE_VOICE_DEFAULT


def trim_wav_silence(wav_path, head=0.06, tail=0.08, floor=250):
    """裁掉 wav 头尾的静音，只留一点点余量。

    为什么必须裁：edge-tts 每条都带 0.18 秒前导 + 0.85 秒尾巴（实测三段
    各 8.96/6.44/6.26 秒，末尾静音都在 0.85 上下）。一段一段播时，这点
    静音在接缝处叠成 1 秒多的空白，长回答听起来就是「说一句停一下」。
    裁到 0.06/0.08 秒，句号处仍有自然停顿，接缝不再拖。
    """
    try:
        import array
        import wave
        with wave.open(str(wav_path), "rb") as fh:
            channels = fh.getnchannels()
            width = fh.getsampwidth()
            rate = fh.getframerate()
            frames = fh.readframes(fh.getnframes())
        if channels != 1 or width != 2 or not frames:
            return False
        samples = array.array("h")
        samples.frombytes(frames)
        if samples.itemsize != 2:                # 平台大端就放弃，别裁坏
            return False
        step = max(1, int(rate / 50))            # 20 毫秒一格
        count = len(samples) // step
        if count < 6:
            return False
        voiced = []
        for k in range(count):
            chunk = samples[k * step:(k + 1) * step]
            rms = 0.0
            for s in chunk[::4]:                 # 抽 1/4 采样够判断了
                rms += float(s) * s
            voiced.append((rms / max(1, len(chunk[::4]))) ** 0.5)
        active = [k for k, v in enumerate(voiced) if v > floor]
        if not active:
            return False
        first, last = active[0], active[-1]
        start = max(0, first * step - int(head * rate))
        end = min(len(samples), (last + 1) * step + int(tail * rate))
        if end - start >= len(samples) - int(0.02 * rate):
            return False                           # 本来就没什么可裁的
        body = samples[start:end].tobytes()
        tmp = str(wav_path) + ".trim"
        with wave.open(tmp, "wb") as fh:
            fh.setnchannels(1)
            fh.setsampwidth(2)
            fh.setframerate(rate)
            fh.writeframes(body)
        os.replace(tmp, str(wav_path))
        return True
    except Exception as exc:                        # noqa: BLE001
        log("裁静音失败（保持原样）：%r" % (exc,))
        return False


def synthesize_edge(text, wav_path, timeout=EDGE_TIMEOUT):
    """用播音腔合成到 wav_path（成功返回 True）。内部先出 mp3 再转 wav。"""
    found = _edge_paths()
    if found is None:
        return False
    say, py = found
    mp3 = str(wav_path) + ".mp3"
    started = time.time()
    try:
        proc = subprocess.run([str(py), str(say), "--text", text,
                               "--voice", edge_voice(), "--out", mp3],
                              capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log("播音腔合成失败：%r" % (exc,))
        return False
    if proc.returncode != 0 or not os.path.isfile(mp3):
        tail = (proc.stderr or b"").decode("utf-8", "ignore")[-300:]
        log("播音腔合成 rc=%s %s" % (proc.returncode, tail.strip()))
        return False
    conv = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp3,
                           "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le",
                           wav_path],
                          capture_output=True, timeout=30)
    try:
        os.unlink(mp3)
    except OSError:
        pass
    if conv.returncode != 0 or not os.path.isfile(wav_path):
        log("播音腔转码失败 rc=%s" % conv.returncode)
        return False
    cost = time.time() - started
    log("播音腔合成 %d 字ok，用时 %.1fs（%s）"
        % (len(text), cost, edge_voice()))
    return True


def _play(wav_path, app_name):
    try:
        subprocess.run(["paplay",
                        "--property=application.name=" + str(app_name),
                        "--property=media.role=notification",
                        wav_path],
                       stderr=subprocess.DEVNULL, timeout=120)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log("播放失败：%r" % (exc,))
        return False


def synthesize_piece(text, out_path):
    """把一句合成成 wav（**不播放**），返回用到的引擎名；失败返回 None。

    拆出这一步是为了流水线：播第 N 段的时候，后台已经在合成第 N+1 段，
    段与段之间就不会各停一段合成时间。机械音（espeak）是边合成边出声，
    拆不出文件，这里返 None，调用方自己退回 speak()。
    """
    text = " ".join(str(text or "").split())
    if not text:
        return None
    if edge_ready() and synthesize_edge(text, out_path):
        trim_wav_silence(out_path)
        return "edge-tts"
    if cloned_ready() and synthesize_clone(text, out_path):
        trim_wav_silence(out_path)
        return "clone"
    return None


def play_piece(wav_path, app_name="fnos-tv-ai-answer"):
    return _play(wav_path, app_name)


def speak(text, app_name="fnos-tv-ai-answer"):
    """念一句。优先播音腔，其次克隆声线，都不行退回机械音。"""
    text = " ".join(str(text or "").split())
    if not text:
        return False
    engine = "播音腔" if edge_ready() else ("克隆声线" if cloned_ready() else "机械音")
    log("要念 %d 字（%s）" % (len(text), engine))
    tmp = tempfile.NamedTemporaryFile(prefix="fnos-tts-", suffix=".wav",
                                      delete=False)
    tmp.close()
    try:
        used = synthesize_piece(text, tmp.name)
        if used:
            return _play(tmp.name, app_name)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
    log("克隆声线没出声，这一句退回机械音")
    wake = _load_sibling("wake_word")
    if wake is None:
        log("wake_word 模块也没找到，没法出声")
        return False
    return wake.speak(text, app_name=app_name)


def status():
    """给面板/排查用的一行状态。"""
    if edge_ready():
        return {"engine": "edge-tts", "cloned": cloned_ready(),
                "voice": edge_voice()}
    if cloned_ready():
        info = clone_info()
        return {"engine": info.get("engine"), "cloned": True,
                "ref_seconds": info.get("ref_seconds"),
                "installed_at": info.get("installed_at")}
    return {"engine": "espeak-ng", "cloned": False}
