"""PulseAudio 只有 auto_null 假输出时的自愈判定。

2.7.163 momo 全新机：老 pulseaudio 启动时没挂到随包 alsa-mixer，声卡全没
建出来，只有 auto_null；它又是活进程，ensure_audio 永远不会重启它。
这里锁住两件纯逻辑：auto_null 必须算假输出；有真实声卡（排除 pcsp 蜂鸣器）
才允许触发重启。
"""
import ast
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def _load_helpers():
    with open(LAUNCHER, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    want = {"_is_junk_sink", "_physical_audio_card_ids", "_has_physical_audio_card"}
    # 顶层 def 可能在 if 里吗？这里两个都是模块级函数。
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in want]
    assert {n.name for n in body} == want
    ns = {"glob": glob, "os": os}
    exec(compile(ast.Module(body=body, type_ignores=[]), LAUNCHER, "exec"), ns)
    return ns


def test_auto_null_is_junk_sink():
    ns = _load_helpers()
    junk = ns["_is_junk_sink"]
    assert junk("auto_null")
    assert junk("auto_null.monitor")
    assert junk("alsa_output.platform-pcspkr.mono-fallback")
    assert not junk("alsa_output.pci-0000_00_1f.3.hdmi-stereo")
    assert not junk("alsa_output.pci-0000_00_1f.3.analog-stereo")


def test_physical_card_ids_exclude_pcsp_and_loopback(tmp_path):
    ns = _load_helpers()
    (tmp_path / "card0").mkdir()
    (tmp_path / "card0" / "id").write_text("PCH\n")
    (tmp_path / "card1").mkdir()
    (tmp_path / "card1" / "id").write_text("pcsp\n")
    (tmp_path / "card2").mkdir()
    (tmp_path / "card2" / "id").write_text("Loopback\n")
    assert ns["_physical_audio_card_ids"](str(tmp_path)) == ["PCH"]
    assert ns["_has_physical_audio_card"] is not None
