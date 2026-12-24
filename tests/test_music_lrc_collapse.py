"""parse_lrc 密集重复行合并（卡拉OK式多时间戳坏数据）回归测试。

复现：阿桑《寂寞在唱歌》的服务器 LRC，每句挂 6~10 个逐字时间戳，
展开后同句连排 7~10 行，当前行每 0.3 秒跳一次导致歌词不停闪。
"""
import importlib.util
from pathlib import Path

# 按文件路径加载，避免把 music-tv 的顶层 ui 包写进 sys.modules 与 media-tv 冲突。
_LRC_PATH = Path(__file__).resolve().parents[1] / "app" / "native" / "music-tv" / "ui" / "lrc.py"
_spec = importlib.util.spec_from_file_location("music_tv_lrc_under_test", _LRC_PATH)
_lrc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_lrc)
current_index = _lrc.current_index
parse_lrc = _lrc.parse_lrc

KARAOKE_LRC = """
[ti:测试]
[00:20.22][01:07.00][02:11.00]
[00:51.01][00:51.28][00:51.57][00:52.16][00:52.85][00:53.17][00:53.67]你听寂寞在唱歌
[00:54.45][00:54.69][00:54.95][00:55.88][00:56.16][00:56.53]轻轻的 狠狠的
[00:57.62][00:57.94][00:58.22][00:58.92][00:59.54][00:59.90][01:00.38]歌声是这么残忍
[01:01.18][01:01.40][01:01.66][01:01.91][01:02.21][01:02.48][01:02.75][01:03.03][01:03.34][01:05.68]让人忍不住泪流成河
"""


def test_collapse_karaoke_bursts():
    lines = parse_lrc(KARAOKE_LRC)
    texts = [t for _, t in lines]
    # 每句只保留一行；♪ 空行（无正文）被丢弃
    assert texts == ["你听寂寞在唱歌", "轻轻的 狠狠的", "歌声是这么残忍", "让人忍不住泪流成河"]
    assert [t for t, _ in lines] == [51.01, 54.45, 57.62, 61.18]


def test_keeps_true_chorus_repeats():
    # 间隔超过阈值的复唱必须保留
    lrc = "[00:10.00]副歌句\n[01:30.00]副歌句\n[03:05.00]副歌句\n"
    lines = parse_lrc(lrc)
    assert [t for t, _ in lines] == [10.0, 90.0, 185.0]
    assert all(t == "副歌句" for _, t in lines)


def test_current_index_on_collapsed():
    lines = parse_lrc(KARAOKE_LRC)
    # 1:02 时应落在「让人忍不住泪流成河」（61.18s 起），而不是在重复行间跳动
    assert current_index(lines, 62.0) == 3


def test_normal_lrc_untouched():
    lrc = "[00:01.00]第一句\n[00:30.00]第二句\n[00:05.00][02:00.00]复唱句\n"
    lines = parse_lrc(lrc)
    assert [(round(t, 2), txt) for t, txt in lines] == [
        (1.0, "第一句"), (5.0, "复唱句"), (30.0, "第二句"), (120.0, "复唱句"),
    ]


if __name__ == "__main__":
    test_collapse_karaoke_bursts()
    test_keeps_true_chorus_repeats()
    test_current_index_on_collapsed()
    test_normal_lrc_untouched()
    print("all lrc tests passed")
