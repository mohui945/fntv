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
    vi.DEFAULT_VOSK_MODELS = (type(vi.VOICE_STORE_DIR)("/no/such/model"),)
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


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_auto_download_after_install_and_on_panel_start():
    src = _read("app/server/panel_install.py")
    assert "def start_vosk_ensure_async" in src
    assert "def cmd_voice_vosk_ensure" in src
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
    # 2.7.307 起随包提供纯 Python edge-tts 播音腔运行时，单独限定其体积；
    # 其余语音资源（不含模型）仍沿用不超过 12MB 的目标。
    edge_tts = os.path.join(ASSETS, "edge-tts")
    other = 0
    edge = 0
    for root, _dirs, files in os.walk(ASSETS):
        for name in files:
            size = os.path.getsize(os.path.join(root, name))
            if os.path.commonpath([root, edge_tts]) == edge_tts:
                edge += size
            else:
                other += size
    other_mb = other / 1024.0 / 1024.0
    edge_mb = edge / 1024.0 / 1024.0
    assert other_mb < 12, "语音资源（不含 edge-tts 运行时）还剩 %.1fMB，随包目标是不超过 12MB" % other_mb
    assert edge_mb < 16, "随包 edge-tts 运行时 %.1fMB，超过 16MB 预算" % edge_mb


def test_auto_without_sensevoice_never_falls_back_to_vosk(tmp_path):
    """Vosk 在 J3455 上单句 7 秒，auto 模式不许再拿它兜指令。"""
    vi = _load("voice_input_no_vosk_fallback", "app/server/voice_input.py")
    vi.DEFAULT_SENSE_MODEL = type(vi.DEFAULT_SENSE_MODEL)("/no/such/sense")
    vi.DEFAULT_VOSK_MODELS = (type(vi.VOICE_STORE_DIR)(str(tmp_path)),)
    cfg = dict(vi.DEFAULTS, engine="auto", asr_daemon=False,
               sense_model="/no/such/sense", vosk_model=str(tmp_path))
    with pytest.raises(vi.AsrError) as caught:
        vi.transcribe("/tmp/none.wav", cfg)
    assert caught.value.code == "sensevoice_missing"
    assert "Vosk" in str(caught.value)


def test_asr_server_rejects_auto_without_sensevoice():
    """常驻服务也必须快速拒绝，而不是解码 7 秒后才报错。"""
    asr = _load("voice_asr_server_under_test", "app/server/voice_asr_server.py")
    srv = asr.AsrServer("/tmp/fntv-test-asr.sock")
    old_sense = asr.SENSE_MODEL
    try:
        asr.SENSE_MODEL = type(old_sense)("/no/such/sense")
        asr.sense_ready = lambda _path: False
        with pytest.raises(asr.AsrRequestError) as caught:
            srv.resolve_request("auto", "")
        assert caught.value.code == "sensevoice_missing"
        with pytest.raises(asr.AsrRequestError) as caught:
            srv.resolve_request("sensevoice", "/no/such/sense")
        assert caught.value.code == "sensevoice_missing"
    finally:
        asr.SENSE_MODEL = old_sense


def test_asr_server_warmup_skips_vosk_when_sensevoice_missing():
    """没下 SenseVoice 时不要预热 Vosk：省 150MB，也避免让用户误以为能兜底。"""
    asr = _load("voice_asr_server_warmup_under_test", "app/server/voice_asr_server.py")
    srv = asr.AsrServer("/tmp/fntv-test-asr.sock")
    loaded = []
    old_sense, old_load, old_conf = asr.SENSE_MODEL, asr.sense_ready, asr.read_voice_conf
    try:
        asr.SENSE_MODEL = type(old_sense)("/no/such/sense")
        asr.sense_ready = lambda _path: False
        asr.read_voice_conf = lambda: {"engine": "auto", "http_url": ""}
        srv._load = lambda kind, target: loaded.append((kind, target))
        srv.warm_up()
        assert loaded == []
    finally:
        asr.SENSE_MODEL, asr.sense_ready, asr.read_voice_conf = old_sense, old_load, old_conf


def test_session_starts_launcher_before_waiting_for_compositor():
    """首帧不能被 picom 的 0.8+0.6 秒兜底 sleep 挡住。"""
    src = _read("app/server/panel.py")
    body = src[src.index("TV_SESSION_BODY = "):]
    body = body[:body.index("\n", body.index("TV_SESSION_BODY"))]
    assert body.index("/usr/local/bin/fnos-tv-launcher") < body.index(
        "setsid picom --config")
    assert "不在主流程里等合成器" in body


def test_panel_install_exports_vosk_ensure_async():
    """panel_install 通过 _P 调它，panel.py 只转发 __all__，漏了就是安装后不下载。"""
    src = _read("app/server/panel_install.py")
    exports = src.split("__all__ =", 1)[1].split("]", 1)[0]
    assert "start_vosk_ensure_async" in exports
    # 后台 systemd 任务执行的是 panel.py 的 voice-vosk-ensure 子命令；
    # 它最终调 cmd_voice_vosk_ensure，同样必须从 panel_install 转发到 panel。
    assert "cmd_voice_vosk_ensure" in exports
    panel = _read("app/server/panel.py")
    assert 'sub.add_parser("voice-vosk-ensure")' in panel
    assert "cmd_voice_vosk_ensure(a)" in panel


@pytest.mark.skip(reason='历史测试：指向 2.7.144 包用户改造前的 privd / systemd / LightDM / 旧安装脚本，相关模块已移除，待按新架构重写')
def test_install_task_survives_appcenter_cgroup():
    """安装回调由应用中心执行，直接 Popen 会被应用中心的 cgroup 一起收走。"""
    src = _read("app/server/panel_install.py")
    start = src.split("def start_install_async():", 1)[1].split("\ndef ", 1)[0]
    assert '"systemctl", "start", "--no-block"' in start
    assert '"fntv-install.service"' in start
    unit = _read("app/packaging/fntv-install.service")
    assert "Environment=TRIM_PKGETC=@@ETC@@" in unit
    assert "Environment=TRIM_PKGVAR=@@VAR@@" in unit
    assert "Environment=TRIM_APPDEST=@@DEST@@" in unit


def test_vosk_download_uses_transient_unit_even_as_root():
    """安装队列是 oneshot 单元，root 下也不能直接 Popen 下载，否则会被收走。"""
    src = _read("app/server/panel_install.py")
    fn = src.split("def start_vosk_ensure_async():", 1)[1].split("\ndef ", 1)[0]
    assert 'cmd = [_P.HELPER, "voice-vosk"]' in fn
    assert "_python_exe(), panel_py, \"voice-vosk-ensure\"" not in fn


def test_vosk_model_also_looked_up_in_download_store():
    """面板把 Vosk 模型下到 fnos-tv-voice，唤醒/识别必须也去那儿找。

    2.7.93 起模型不再随包，下载目录是 /usr/local/share/fnos-tv-voice，而
    wake_word 只认老的 /usr/local/share/fnos-tv —— 于是模型明明下好了、唤醒
    每 3 秒抛一次「没有可用的 Vosk 中文模型」，插拔麦克风也没用。
    """
    for rel, attr in (("app/server/wake_word.py", "DEFAULT_VOSK_MODELS"),
                      ("app/server/voice_input.py", "DEFAULT_VOSK_MODELS"),
                      ("app/server/voice_asr_server.py", "DEFAULT_MODELS")):
        mod = _load("mod_" + os.path.basename(rel).replace("-", "_").replace(".", "_"), rel)
        models = getattr(mod, attr)
        assert any("/fnos-tv-voice/" in str(m) for m in models), \
            "%s 的候选里没有面板下载目录：%r" % (rel, models)
        assert any("/fnos-tv/" in str(m) and "/fnos-tv-voice/" not in str(m)
                   for m in models), \
            "%s 丢了老路径兜底（早前随包的机器还在用）" % rel


def test_wake_word_imports_vosk_from_both_runtime_dirs():
    """vosk 包在新目录、cffi/srt/tqdm 只在老目录，两条 sys.path 都得挂上。"""
    mod = _load("wake_word_runtime_paths", "app/server/wake_word.py")
    dirs = [str(p) for p in mod.VOICE_PY_DIRS]
    assert any("/fnos-tv-voice/voice-py" in d for d in dirs), dirs
    assert any(d.endswith("/fnos-tv/voice-py") for d in dirs), dirs
    src = _read("app/server/wake_word.py")
    fn = src.split("def load_model(self):", 1)[1].split("def new_recognizer", 1)[0]
    assert "for _p in VOICE_PY_DIRS" in fn, "load_model 只挂了一条 sys.path"
