"""语音模型：Vosk 与 SenseVoice 都不随包，安装/面板按需下载。

约束：
1. 仓库里不打包 Vosk 66MB 模型、libvosk.so 26MB，也不打包 SenseVoice；
2. 下载项必须带 sha256 与准确体积，校验是硬门槛；
3. 下载落在 fnos-tv-voice（升级不重铺），再软链回 fnos-tv 标准路径；
4. 安装后自动补 Vosk：root 安装任务直接起子进程，面板启动兜底；
5. 升级清理名单不能删用户下载的资产（vosk、sense-voice、sherpa_onnx）。
"""
import importlib.util
import os
import panel_source
import pytest
import re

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
    if not os.path.isdir(vpy):
        pytest.skip("稀疏工作树未检出 voice-assets，交给完整 checkout 的 CI 校验")
    for name in ("sherpa_onnx", "sherpa_onnx.libs"):
        assert not os.path.exists(os.path.join(vpy, name)), name
    hits = [p for p in os.listdir(vpy) if "sherpa" in p]
    assert not hits, hits


def test_vosk_model_and_so_are_not_bundled():
    assert not os.path.exists(os.path.join(ASSETS, "vosk-model-small-cn-0.22"))
    assert not os.path.exists(os.path.join(ASSETS, "voice-py", "vosk"))
    for root, _dirs, files in os.walk(ASSETS):
        for name in files:
            assert name != "libvosk.so", os.path.join(root, name)


def test_vosk_python_deps_stay():
    """srt/tqdm 等纯 Python 依赖很小，留着；下载的 wheel 直接复用。"""
    vpy = os.path.join(ASSETS, "voice-py")
    if not os.path.isdir(vpy):
        pytest.skip("稀疏工作树未检出 voice-assets")
    for name in ("cffi", "pycparser", "srt.py", "tqdm"):
        assert os.path.exists(os.path.join(vpy, name)), name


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


def test_panel_accepts_both_engines():
    src = _read("app/server/panel.py")
    patch_src = src.split("def voice_patch")[1].split("\ndef ", 1)[0]
    assert '"sensevoice"' in patch_src
    assert '"vosk"' in patch_src
    assert "sense_model" in patch_src


def test_install_no_longer_copies_model():
    src = _read("app/server/panel.py")
    ship = [m for m in re.finditer(r'for name in \(([^)]*)\):', src)
            if '"voice-py"' in m.group(1)]
    assert len(ship) == 1, "找不到语音资源部署清单"
    names = ship[0].group(1)
    assert "sense-voice" not in names, "安装清单不该发 sense-voice"
    assert "vosk-model-small-cn-0.22" not in names, "Vosk 模型不再随包拷贝"


def test_auto_download_after_install_and_on_panel_start():
    src = _read("app/server/panel_install.py")
    assert "def start_vosk_ensure_async" in src
    assert "voice-vosk-ensure" in src
    assert "_P.start_vosk_ensure_async()" in src
    routes = _read("app/server/panel_routes.py")
    assert "vosk-bootstrap" in routes
    assert "_P.start_vosk_ensure_async()" in routes
    helper = _read("app/privileged/fntv")
    assert '"voice-vosk"' in helper
    panel = _read("app/server/panel.py")
    assert 'sub.add_parser("voice-vosk-ensure")' in panel


def test_packager_excludes_model_and_so():
    build = _read("tools/build_fpk.sh")
    assert "voice-assets/vosk-model-small-cn-0.22" in build
    assert "voice-assets/voice-py/vosk" in build
    assert "不应随包" in build


def test_upgrade_keeps_downloaded_assets():
    src = _read("app/server/panel.py")
    body = src.split("LEGACY_VOICE_DIRS", 1)[1].split("def keep_voice_assets", 1)[0]
    # 用户自己下载的资产不能被升级清理
    for needle in ("vosk-model-small-cn-0.22", "sense-voice", "sherpa_onnx",
                   "voice-py/srt.py", '"voice-py/tqdm"'):
        assert needle not in body, needle


def _check_items(items, total):
    for item in items:
        assert re.fullmatch(r"[0-9a-f]{64}", item["sha256"]), item["name"]
        assert int(item["size"]) > 0
        assert item["urls"] and all(u.startswith("https://") for u in item["urls"])
    assert sum(int(i["size"]) for i in items) == total


def test_sense_download_items_are_pinned():
    panel = _load("panel_voice_models_under_test", "app/server/panel.py")
    _check_items(panel.VOICE_SENSE_FILES, panel.VOICE_SENSE_TOTAL)
    model = [i for i in panel.VOICE_SENSE_FILES if i["name"] == "model.int8.onnx"][0]
    assert model["size"] == 239233841


def test_vosk_download_items_are_pinned():
    panel = _load("panel_vosk_models_under_test", "app/server/panel.py")
    _check_items(panel.VOICE_VOSK_FILES, panel.VOICE_VOSK_TOTAL)
    names = {i["name"]: i for i in panel.VOICE_VOSK_FILES}
    model = names[panel._VOSK_MODEL_ZIP]
    wheel = names[panel._VOSK_WHEEL]
    assert model["size"] == 43898754
    assert model["sha256"] == (
        "3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba")
    assert wheel["size"] == 7173758
    assert wheel["sha256"] == (
        "25e025093c4399d7278f543568ed8cc5460ac3a4bf48c23673ace1e25d26619f")


def test_voice_assets_are_lean():
    total = 0
    for root, _dirs, files in os.walk(ASSETS):
        for name in files:
            total += os.path.getsize(os.path.join(root, name))
    mb = total / 1024.0 / 1024.0
    assert mb < 12, "语音资源还剩 %.0fMB，随包目标是不超过 12MB" % mb
