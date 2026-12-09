"""语音识别只留 Vosk 一套引擎，别的都砍干净（第 5 项）。

砍的理由：随包 372MB 里 273MB 是 SenseVoice（228MB 模型 + 44MB sherpa 推理库），
换来的只是 J3455 上一句话快 1 秒多。精简版开源要能塞进 GitHub，也只留必要依赖。

锁四件事：
1. 仓库里不再有 SenseVoice 的模型与推理库；
2. 代码里不再有 sensevoice 引擎分支，老配置里的这个值不会把语音键弄挂；
3. Vosk 的传递依赖不能被误删（vosk/__init__.py 里 import 了 srt、tqdm、
   requests，删了连 import 都失败——这是第一次砍的时候踩到的坑）；
4. 升级安装要把旧版留下的 273MB 清掉，且不碰上面那些必需的。
"""
import importlib.util
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "app", "server", "voice-assets")


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_sensevoice_assets_are_gone():
    assert not os.path.exists(os.path.join(ASSETS, "sense-voice"))
    vpy = os.path.join(ASSETS, "voice-py")
    for name in ("sherpa_onnx", "sherpa_onnx.libs"):
        assert not os.path.exists(os.path.join(vpy, name)), name
    # 仓库里不该再出现 sherpa 的二进制或 wheel 元数据
    hits = [p for p in os.listdir(vpy) if "sherpa" in p]
    assert not hits, hits


def test_vosk_and_its_real_deps_stay():
    vpy = os.path.join(ASSETS, "voice-py")
    for name in ("vosk", "cffi", "pycparser", "srt.py", "tqdm"):
        assert os.path.exists(os.path.join(vpy, name)), name
    assert os.path.isdir(os.path.join(ASSETS, "vosk-model-small-cn-0.22"))
    # 真的能导入：只检查文件在不在不够，vosk 的 __init__ 会连带 import
    code = ("import sys; sys.path.insert(0, %r); import vosk; "
            "from vosk import Model, KaldiRecognizer; print('ok')" % vpy)
    out = subprocess.run([sys.executable, "-c", code],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-400:]


def test_no_sensevoice_engine_in_code():
    for rel in ("app/server/voice_input.py", "app/server/voice_asr_server.py"):
        src = _read(rel)
        # 允许出现「为什么去掉」的注释，但不允许还有引擎分支/模型路径
        assert "DEFAULT_SENSE_MODEL" not in src, rel
        assert "sherpa_onnx" not in src, rel
        assert 'engine == "sensevoice"' not in src, rel


def test_legacy_engine_value_does_not_break():
    """"老配置里 engine=sensevoice 的机器升级后，语音键不能变成「未知引擎」。"""
    vi = _load("voice_input_under_test", "app/server/voice_input.py")
    vi.DEFAULT_VOSK_MODEL = type(vi.DEFAULT_VOSK_MODEL)("/no/such/model")
    cfg = dict(vi.DEFAULTS, engine="sensevoice", asr_daemon=False,
               mock_text="打开相册")
    # 没有可用模型时按 auto 一路走到 mock，而不是抛未知引擎
    text, engine = vi.transcribe("/tmp/none.wav", cfg)
    assert text == "打开相册" and engine == "mock"


def test_panel_rejects_sensevoice_and_cleans_old_assets():
    src = _read("app/server/panel.py")
    assert '"sensevoice"' not in src.split("def voice_patch")[1].split("def ", 1)[0]
    ship = [m for m in re.finditer(r'for name in \(([^)]*)\):', src)
            if "vosk" in m.group(1)]
    assert len(ship) == 1, "找不到语音资源部署清单"
    names = ship[0].group(1)
    assert "sense-voice" not in names, "安装清单不该再发 sense-voice"
    assert "vosk-model-small-cn-0.22" in names
    # 清理名单里必须包含 228MB 的模型目录，但不能包含 vosk 必需的 srt/tqdm 模块
    body = src.split("LEGACY_VOICE_DIRS", 1)[1].split("def keep_voice_assets", 1)[0]
    assert "sense-voice" in body
    assert "voice-py/srt.py" not in body
    assert '"voice-py/tqdm"' not in body


def test_voice_assets_are_lean():
    total = 0
    for root, _dirs, files in os.walk(ASSETS):
        for name in files:
            total += os.path.getsize(os.path.join(root, name))
    mb = total / 1024.0 / 1024.0
    assert mb < 130, "语音资源还剩 %.0fMB，精简目标是不超过 130MB" % mb
