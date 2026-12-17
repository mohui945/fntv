"""音效均衡器：预置几套 10 段 EQ + 一套自定义曲线，翻译成 mpv 的 af 滤镜串。

只负责「预设 -> 滤镜字符串」的映射，不碰 mpv 实例和 UI；播放控制器拿到字符串后
通过 set_property af 下发（换歌、暂停都不会丢，关掉应用后由配置记忆恢复）。
"""
from __future__ import annotations

# 10 段 ISO 中心频率，和 PRESETS 里 gains 的顺序一一对应
BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
# 界面上显示的短标签（kHz 用 k）
BAND_LABELS = ("31", "62", "125", "250", "500", "1k", "2k", "4k", "8k", "16k")

# gains: 各段增益（dB），None 表示关闭均衡
PRESETS = (
    {"key": "off", "label": "关闭（原声）", "gains": None},
    {"key": "pop", "label": "流行", "gains": (-1, 0, 1, 2, 3, 2, 1, 2, 3, 2)},
    {"key": "rock", "label": "摇滚", "gains": (4, 3, 1, -1, -2, 0, 2, 3, 4, 4)},
    {"key": "jazz", "label": "爵士", "gains": (2, 1, 0, 1, 2, 2, 0, 1, 2, 3)},
    {"key": "classical", "label": "古典", "gains": (0, 0, 0, 0, 0, 0, 1, 2, 3, 3)},
    {"key": "vocal", "label": "人声", "gains": (-2, -1, 0, 2, 4, 4, 2, 1, 0, -1)},
    {"key": "bass", "label": "低音增强", "gains": (7, 6, 5, 3, 0, 0, 0, 0, 0, 0)},
    {"key": "treble", "label": "高音增强", "gains": (0, 0, 0, 0, 0, 1, 2, 4, 5, 6)},
)

DEFAULT_KEY = "off"

# 自定义曲线：逐段可调，增益范围 ±12dB（电视自带喇叭小，给足余量）
CUSTOM_KEY = "custom"
CUSTOM_LABEL = "自定义"
GAIN_LIMIT = 12.0
DEFAULT_CUSTOM = (0.0,) * len(BANDS)


def preset(key: str | None) -> dict:
    """按 key 取预设，未知 key 一律退回「关闭」。"""
    for p in PRESETS:
        if p["key"] == key:
            return p
    return PRESETS[0]


def label(key: str | None) -> str:
    if key == CUSTOM_KEY:
        return CUSTOM_LABEL
    return preset(key)["label"]


def clamp_gains(gains) -> tuple:
    """把任意输入规整成 10 段、范围 ±GAIN_LIMIT 的浮点增益元组。"""
    out = []
    for i in range(len(BANDS)):
        try:
            g = float(gains[i]) if gains is not None and i < len(gains) else 0.0
        except (TypeError, ValueError):
            g = 0.0
        if g != g:  # NaN
            g = 0.0
        out.append(round(max(-GAIN_LIMIT, min(GAIN_LIMIT, g)), 1))
    return tuple(out)


def gains_of(key: str | None, custom=None):
    """取某个档位的增益曲线；自定义档需要传入 custom。关闭档返回 None。"""
    if key == CUSTOM_KEY:
        return clamp_gains(custom)
    return preset(key)["gains"]


def filter_from_gains(gains) -> str:
    """把一条增益曲线翻译成 mpv af 属性值；全 0（或空曲线）返回空串。"""
    gains = clamp_gains(gains)
    parts = []
    for freq, gain in zip(BANDS, gains):
        if not gain:
            continue
        parts.append("equalizer=f=%d:t=q:w=1:g=%.1f" % (freq, gain))
    if not parts:
        return ""
    # 有增益就可能削顶：挂一个前瞻限幅兜底，level=false 避免它顺手把整体音量拉满
    parts.append("alimiter=limit=0.95:level=false")
    return "lavfi=[" + ",".join(parts) + "]"


def filter_value(key: str | None, custom=None) -> str:
    """返回 mpv af 属性值；关闭时返回空串（调用方负责清空 af）。"""
    gains = gains_of(key, custom)
    if not gains:
        return ""
    return filter_from_gains(gains)
