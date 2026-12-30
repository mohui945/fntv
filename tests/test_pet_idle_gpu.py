"""豆芽 GPU 占用优化：静止停表 + 小区域重绘 + 眨眼按墙钟唤醒。

真机（momo / 4K / UHD630）实测 2.7.284 豆芽坐着呼吸时
launcher 30fps 不停重绘整块舞台，Render/3D 约 19%~70%；
关掉豆芽 GPU 只有 0.2%。这里锁住三件事，防止以后改回常驻 30fps：
1. 坐下/睡着后连续定时器停掉，只留一个到下一眨眼/表情到期的单次唤醒；
2. 走动/说话才跑连续节拍，走完说完马上停表；
3. 静止和走动都只重画角色外框，不整块刷 1368² 舞台。
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QColor, QPixmap          # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
ASSETS = os.path.join(SRC, "pet-assets", "pet_douya")
sys.path.insert(0, SRC)

import fnos_tv_pet_rig as RIG                    # noqa: E402

_app = QApplication.instance() or QApplication([])


def _pet(width=3840, height=2160, size=720, fps=60):
    home = QWidget()
    home.resize(width, height)
    home._bg = QPixmap(width, height)
    home._bg.fill(QColor(20, 30, 40))
    home.show()
    pet = RIG.RigPetLayer(ASSETS, home)
    pet.configure(size=size, fps=fps, speed=260, height_ref=height)
    pet.attach(home)
    pet.show()
    pet._restore_safe()
    pet.apply_state({"state": "sit"})
    _app.processEvents()
    return home, pet


def test_idle_stops_continuous_timer_and_keeps_single_wake():
    home, pet = _pet()
    assert pet._busy() is False
    assert pet._timer.isActive() is False          # 不常驻 30/60fps
    assert pet._wake_timer.isActive() is True      # 只等下一眨眼
    assert pet._wake_timer.interval() > 500
    home.close()


def test_idle_pauses_pose_time_until_real_event():
    home, pet = _pet()
    pet._anim_t = 3.25
    pet._blink_at = time.time() + 60.0             # 暂时不眨眼
    pet._kick()
    before = pet._anim_t
    time.sleep(0.12)
    pet._on_wake()                                 # 唤醒只画一帧，不推进姿态时间
    assert pet._anim_t == before
    assert pet._timer.isActive() is False
    home.close()


def test_blink_uses_two_single_frames_and_rearms():
    home, pet = _pet()
    pet._blink_at = time.time() - 0.01
    pet._blink_until = 0.0
    pet._blink_closed = False
    pet._on_wake()
    assert pet._blink_closed is True
    assert pet._timer.isActive() is False
    assert 20 <= pet._wake_timer.interval() <= 400  # 等这次眨眼结束
    pet._blink_until = time.time() - 0.01
    pet._on_wake()
    assert pet._blink_closed is False
    assert pet._wake_timer.interval() > 500
    home.close()


def test_sleep_stops_all_timers():
    home, pet = _pet()
    pet.apply_state({"state": "sleep"})
    assert pet._timer.isActive() is False
    assert pet._wake_timer.isActive() is False     # 闭眼睡觉不需要眨眼帧
    home.close()


def test_walk_starts_timer_and_stops_after_arrival():
    home, pet = _pet()
    pet.apply_state({"state": "walk", "to": [0.20, 0.94]})
    assert pet._walking is True                    # 坐姿后收到 walk 要真能站起来走
    assert pet._timer.isActive() is True
    assert pet._timer.interval() == 16             # fps=60
    assert pet._wake_timer.isActive() is False
    pet._ax, pet._ay = pet._tx, pet._ty
    pet._walking = False
    pet._on_tick()                                 # 到点收尾
    assert pet._timer.isActive() is False
    assert pet._wake_timer.isActive() is True
    home.close()


def test_fps_config_controls_active_interval():
    home, pet = _pet(fps=30)
    pet.apply_state({"state": "walk", "to": [0.20, 0.94]})
    assert pet._timer.interval() == 33
    home.close()


def test_dirty_rect_is_sprite_box_not_full_stage():
    home, pet = _pet()
    full = pet._stage * pet._stage
    pet._need_full = False
    pet._last_bbox = RIG.QRect()
    d = pet._dirty_now()
    assert d.isValid() and d.width() < pet._stage
    assert d.width() * d.height() < full // 2
    assert d.contains(pet.pet_rect().translated(-pet.x(), -pet.y()))


def test_dirty_rect_unions_old_and_new_position():
    home, pet = _pet()
    pet._need_full = False
    pet._last_bbox = RIG.QRect()
    pet._dirty_now()
    pet._ax += 40
    pet._ay -= 10
    d = pet._dirty_now()
    assert d.width() >= pet._sprite_rect().width() + 40
    assert d.height() >= pet._sprite_rect().height() + 10
    assert d.width() < pet._stage


def test_full_repaint_after_resize_or_move():
    home, pet = _pet()
    pet._need_full = True
    d = pet._dirty_now()
    assert d.width() == pet._stage and d.height() == pet._stage
    assert pet._need_full is False
    pet._last_bbox = RIG.QRect()
    pet._dirty_now()
    old = pet.geometry()
    pet._ax -= 900
    assert pet._place_widget(recenter=True) is True
    assert pet.geometry() != old
    assert pet._need_full is True                   # 舞台挪位必须整块重贴底
    home.close()
