"""语音模型：Vosk 随包兜底，SenseVoice 面板按需下载（2.4.11 起）。

前身是「语音只留 Vosk」的瘦身测试。改成按需下载后，约束换成：

1. 仓库里仍然不打包 SenseVoice 的模型与推理库（下载才有，fpk 不膨胀）；
2. Vosk 与它的传递依赖不能被删（vosk/__init__.py import 了 srt/tqdm，
   删了连 import 都失败——这是第一次砍的时候踩到的坑）；
3. 引擎分支必须两个都在，且 SenseVoice 缺失/加载失败时能落到 Vosk、
   命令或 mock，老配置 engine=sensevoice 的机器升级后语音键不能失灵；
4. 升级清理名单不能删用户下载的资产（sense-voice、sherpa_onnx），
   那会让人每次更新重下 250MB；
5. 下载项必须带 sha256 与体积，校验是硬门槛，不是「下完就算」。
"""
import importlib.util
import os
import panel_source
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "app", "server", "voice-assets")


def _read(rel):
    if rel.endswith("panel.py"):
        return panel_source.read_all()
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_sensevoice_assets_are_not_bundled():
    assert not os.path.exists(os.path.join(ASSETS, "sense-voice"))
    vpy = os.path.join(ASSETS, "voice-py")
    for name in ("sherpa_onnx", "sherpa_onnx.libs"):
        assert not os.path.exists(os.path.join(vpy, name)), name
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


def test_both_engines_exist_in_code():
    asr = _read("app/server/voice_asr_server.py")
    vi = _read("app/server/voice_input.py")
    for src in (asr, vi):
        assert "sensevoice" in src
        assert "sherpa_onnx" in src
        assert "vosk" in src
    # 常驻服务的协议版本要和启动器一致，不然升级后旧服务不会被换掉
    launcher = _read("app/server/fnos-tv-launcher.py")
    m_asr = re.search(r"PROTOCOL = (\d+)", asr)
    m_launch = re.search(r"ASR_PROTOCOL = (\d+)", launcher)
    assert m_asr and m_launch and m_asr.group(1) == m_launch.group(1)


def test_sensevoice_failure_falls_back_to_mock():
    """老配置 engine=sensevoice、机器上没模型时，语音键不能变成「未知引擎」。"""
    vi = _load("voice_input_under_test", "app/server/voice_input.py")
    vi.DEFAULT_VOSK_MODEL = type(vi.DEFAULT_VOSK_MODEL)("/no/such/model")
    cfg = dict(vi.DEFAULTS, engine="sensevoice", asr_daemon=False,
               mock_text="打开相册")
    text, engine = vi.transcribe("/tmp/none.wav", cfg)
    assert text == "打开相册" and engine == "mock"


def test_panel_accepts_sensevoice_and_ships_only_vosk():
    src = _read("app/server/panel.py")
    patch_src = src.split("def voice_patch")[1].split("\ndef ", 1)[0]
    assert '"sensevoice"' in patch_src
    assert "sense_model" in patch_src
    ship = [m for m in re.finditer(r'for name in \(([^)]*)\):', src)
            if "vosk" in m.group(1)]
    assert len(ship) == 1, "找不到语音资源部署清单"
    names = ship[0].group(1)
    assert "sense-voice" not in names, "安装清单不该再发 sense-voice"
    assert "vosk-model-small-cn-0.22" in names


def test_upgrade_keeps_downloaded_assets():
    src = _read("app/server/panel.py")
    body = src.split("LEGACY_VOICE_DIRS", 1)[1].split("def keep_voice_assets", 1)[0]
    # 用户自己下载的资产不能被升级清理
    assert "sense-voice" not in body
    assert "sherpa_onnx" not in body
    assert "voice-py/srt.py" not in body
    assert '"voice-py/tqdm"' not in body


def test_download_items_are_pinned():
    panel = _load("panel_voice_models_under_test", "app/server/panel.py")
    total = 0
    for item in panel.VOICE_SENSE_FILES:
        assert re.fullmatch(r"[0-9a-f]{64}", item["sha256"]), item["name"]
        assert int(item["size"]) > 0
        assert item["urls"] and all(u.startswith("https://") for u in item["urls"])
        total += int(item["size"])
    assert total == panel.VOICE_SENSE_TOTAL
    # 模型体积写错会导致进度条和中途校验都失真：模型必须正好是 239MB 那份
    model = [i for i in panel.VOICE_SENSE_FILES if i["name"] == "model.int8.onnx"][0]
    assert model["size"] == 239233841


def test_voice_assets_are_lean():
    total = 0
    for root, _dirs, files in os.walk(ASSETS):
        for name in files:
            total += os.path.getsize(os.path.join(root, name))
    mb = total / 1024.0 / 1024.0
    assert mb < 130, "语音资源还剩 %.0fMB，随包目标是不超过 130MB" % mb
