"""布局比例：卡片/图标占屏宽的比例必须与分辨率无关（用户长期要求）。

历史 bug：行内固定 60px 边距 + max() 下限 + 列表页 200/44 固定上下限，
让 5 张卡在 2560 以下直接超出屏宽被裁，看起来“大小一直在变”。
"""
import pytest

RES = [(1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (1920, 1200)]


def test_home_ratios_are_resolution_independent(tvmod):
    # 首页是 5×4 等分网格：同一宽高比下，格子/间距占屏比必须一致。
    RES_169 = [(1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)]
    base = None
    for w, h in RES_169:
        m = tvmod.home_metrics(w, h)
        ratios = (m['tile_w'] / w, m['tile_h'] / w, m['unit'] / w, m['gap'] / w)
        if base is None:
            base = ratios
        for got, want in zip(ratios, base):
            assert abs(got - want) < 1e-9, (w, h, ratios, base)

def test_home_row_never_overflows(tvmod):
    for w, h in RES:
        m = tvmod.home_metrics(w, h)
        assert m['row_w'] <= w + 1e-6, (w, h, m['row_w'])


def test_home_row_top_is_grid_margin(tvmod):
    """首页 5×4 网格：第一排从纵向留白开始，行宽吃满左右留白后的可用宽。"""
    for w, h in RES:
        m = tvmod.home_metrics(w, h)
        assert abs(m['row_top'] - h * tvmod.HOME_GRID_MY) < 1e-6
        assert abs(m['row_w'] - (w - 2 * m['mx'])) < 1e-6
        assert m['cell_w'] == m['tile_w'] and m['cell_h'] == m['tile_h']

def test_list_ratios_are_resolution_independent(tvmod):
    base = None
    for w, h in RES:
        lm = tvmod.list_metrics(w, h, 8)
        ratios = (lm['unit'] / w, lm['tile_w'] / w, lm['tile_h'] / w)
        if base is None:
            base = ratios
        for got, want in zip(ratios, base):
            assert abs(got - want) < 1e-9, (w, h, ratios, base)


def test_list_grid_fits_screen(tvmod):
    for w, h in RES:
        lm = tvmod.list_metrics(w, h, 8)
        total_w = lm['cols'] * lm['tile_w'] + (lm['cols'] - 1) * lm['gap']
        total_h = lm['rows'] * lm['tile_h'] + (lm['rows'] - 1) * lm['gap']
        assert total_w <= w, (w, h, total_w)
        assert total_h <= h, (w, h, total_h)

def test_list_size_does_not_depend_on_app_count(tvmod):
    """加/删应用不能改变图标大小（旧实现按数量自适应列数与尺寸）。"""
    for w, h in RES:
        a = tvmod.list_metrics(w, h, 6)
        b = tvmod.list_metrics(w, h, 200)
        assert abs(a['unit'] - b['unit']) < 1e-9, (w, h, a['unit'], b['unit'])
        assert a['per_page'] * 2 < 200          # 20+ 应用一定要分页

def test_list_icon_is_resolution_independent(tvmod):
    """全部应用页沿用独立比例（w / HOME_UNIT_DIV），占屏比不随分辨率变化。"""
    for aspect in ((16, 9), (16, 10)):
        w0 = 1920
        h0 = round(w0 * aspect[1] / aspect[0])
        base = tvmod.list_metrics(w0, h0, 7)
        for num, den in ((2, 3), (4, 3)):
            w1 = w0 * num // den
            h1 = h0 * num // den
            lm = tvmod.list_metrics(w1, h1, 7)
            assert abs(lm['tile_w'] / w1 - base['tile_w'] / w0) < 1e-9

def test_icon_scaled_to_requested_size(tvmod, qapp):
    """图标必须被画到目标像素：QIcon 只会缩小不会放大，4K 下曾因此只画 198px。"""
    from PyQt6.QtGui import QColor, QIcon, QPixmap
    pm = QPixmap(198, 198)
    pm.fill(QColor('#2b7de9'))
    ic = QIcon(pm)
    for px in (138, 206, 413):
        scaled = tvmod.icon_for_size(ic, px)
        actual = scaled.actualSize(tvmod.QSize(px, px))
        got = scaled.pixmap(tvmod.QSize(px, px))
        assert actual.width() == px, (px, actual.width())
        assert got.width() == px, (px, got.width())
