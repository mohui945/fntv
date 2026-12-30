"""全系统字号契约：1920×1080 设计稿，按屏高统一缩放。

以前每个应用各写一套 `height / 1080`、最小/最大钳制和字号数字，
结果直播侧栏 13px、影视/音乐正文 24px、启动器浮层 34px，换分辨率后更分叉。
这里只定义公共的字号阶梯和缩放公式（纯数据，不依赖 Qt/浏览器）；
各应用仍自己决定画什么，但字号必须从本契约取。
"""

from __future__ import annotations

BASE_WIDTH = 1920
BASE_HEIGHT = 1080
MIN_SCALE = 0.6
MAX_SCALE = 4.0

# 1080p 设计稿下的角色字号（px）。新增角色必须先改这里，测试会卡住漏改。
ROLES = {
    "caption": 16,    # 辅助说明、角标、次级信息
    "label": 18,      # 紧凑列表项、按钮、控件标签
    "body": 22,       # 常规正文
    "subtitle": 26,   # 次级标题、卡片标题
    "title": 30,      # 页面/浮层/主标题
    "heading": 40,    # 页面大标题、空状态大标题
    "display": 46,    # 歌词当前行、大数字等展示文字
}

# CSS 自定义属性名；相册/文件网页与注入脚本共用同一组变量。
_CSS_ROLE_NAMES = {
    "caption": "--fn-caption",
    "label": "--fn-label",
    "body": "--fn-body",
    "subtitle": "--fn-subtitle",
    "title": "--fn-title",
    "heading": "--fn-heading",
    "display": "--fn-display",
}


def clamp_scale(value):
    """把任何缩放值钳制到契约范围；非法/非正数回退 1.0。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 1.0
    if v <= 0:
        return 1.0
    return max(MIN_SCALE, min(MAX_SCALE, v))


def scale_for_height(screen_height):
    """唯一的全系统缩放公式：1080p=1.0，4K=2.0，按 0.6~4.0 钳制。"""
    try:
        height = float(screen_height)
    except (TypeError, ValueError):
        return 1.0
    if height <= 0:
        return 1.0
    return clamp_scale(height / BASE_HEIGHT)


def role_size(role):
    """返回 1080p 设计稿下的角色字号；未知角色直接报错，避免悄悄写错名字。"""
    try:
        return ROLES[role]
    except KeyError:
        raise KeyError("未知字号角色：%s（可用：%s）" % (role, ", ".join(ROLES)))


def px(design_px, scale=1.0, minimum=1):
    """把设计稿像素按统一缩放换算成整数像素。"""
    try:
        value = int(round(float(design_px) * float(scale)))
    except (TypeError, ValueError):
        value = int(round(float(design_px)))
    return max(int(minimum), value)


def role_px(role, scale=1.0, minimum=1):
    """直接取角色字号并缩放，例如 role_px('body', 2.0) == 44。"""
    return px(role_size(role), scale, minimum)


def css_variables(scale=1.0):
    """给网页/注入页用的 CSS 变量文本（值已按 scale 换算）。"""
    lines = [":root {"]
    for role, name in _CSS_ROLE_NAMES.items():
        lines.append("  %s: %dpx;" % (name, role_px(role, scale)))
    lines.append("}")
    return "\n".join(lines)


def payload():
    """启动器传给注入脚本的 JSON 友好结构。"""
    return {
        "baseWidth": BASE_WIDTH,
        "baseHeight": BASE_HEIGHT,
        "minScale": MIN_SCALE,
        "maxScale": MAX_SCALE,
        "roles": dict(ROLES),
    }


__all__ = [
    "BASE_WIDTH", "BASE_HEIGHT", "MIN_SCALE", "MAX_SCALE", "ROLES",
    "clamp_scale", "scale_for_height", "role_size", "px", "role_px",
    "css_variables", "payload",
]
