"""宠物插件（kind=pet）与 PetLayer 的规则。

这几条是真机上会直接翻车的点，先钉住：
1. 宠物不许有磁贴：它不占首页格子，混进 apps 清单会变成一个点开没反应的卡；
2. 帧是用户能改的字节：坏 base64 / 不是图片 / 超大帧只能丢那一帧，不能抛；
3. 移动是「宿主插值」：插件给目标点，走完自己会切回 idle（不然原地踩空气）。
"""
import base64
import importlib.util
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "server")
sys.path.insert(0, SRC)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SRC, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


P = _load("fnos_tv_plugin", "fnos_tv_plugin.py")
PET = _load("fnos_tv_pet", "fnos_tv_pet.py")

PET_SRC = '''
PLUGIN = {
    "id": "pet_demo", "name": "宠物", "version": "1.0.0", "kind": "pet",
    "pet": {"size": 200, "fps": 8, "speed": 200},
}
from fntv_plugin import Plugin
p = Plugin("pet_demo")
p.run()
'''


def _png_b64(w=8, h=8):
    from PyQt6.QtGui import QImage, QColor
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#f0a358"))
    from PyQt6.QtCore import QBuffer, QByteArray
    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return base64.b64encode(bytes(buf.data())).decode("ascii")


# ---------------------------------------------------------------- 清单

def test_pet_manifest_without_tile():
    man, errs = P.manifest_from_source(PET_SRC)
    assert errs == []
    assert man["kind"] == "pet"
    assert man["pet"] == {"size": 200, "fps": 8, "speed": 200,
                         "say": "subtitle"}
    # 没有 tile 也要给一份默认的，宿主读 man["tile"] 的老代码不能炸
    assert man["tile"]["size"] == [1, 1]


def test_pet_say_is_exclusive_choice():
    """AI 回答只能有一处：bubble（宠物气泡）或 subtitle（桌面底部字幕）。

    桌面按这一项定死，插件不能两边都要，也写不错名字（写错了落回字幕）。
    """
    bubble = PET_SRC.replace('"pet": {"size": 200, "fps": 8, "speed": 200},',
                             '"pet": {"size": 200, "fps": 8, "speed": 200, "say": "bubble"},')
    man, errs = P.manifest_from_source(bubble)
    assert errs == []
    assert man["pet"]["say"] == "bubble"

    weird = PET_SRC.replace('"pet": {"size": 200, "fps": 8, "speed": 200},',
                            '"pet": {"size": 200, "fps": 8, "speed": 200, "say": "both"},')
    man2, errs2 = P.manifest_from_source(weird)
    assert any("pet.say" in e for e in errs2)
    assert man2["pet"]["say"] == "subtitle"          # 不规范就退回桌面字幕


def test_pet_must_not_declare_tile():
    src = PET_SRC.replace('"kind": "pet",', '"kind": "pet", "tile": {"size": [1, 2]},')
    man, errs = P.manifest_from_source(src)
    assert any("不能声明 tile" in e for e in errs)


def test_pet_limits_are_clamped():
    src = PET_SRC.replace('"size": 200, "fps": 8, "speed": 200',
                          '"size": 4000, "fps": 90, "speed": 5')
    man, errs = P.manifest_from_source(src)
    assert errs
    assert 48 <= man["pet"]["size"] <= P.MAX_PET_SIDE
    assert 2 <= man["pet"]["fps"] <= P.MAX_PET_FPS
    assert 40 <= man["pet"]["speed"] <= P.MAX_PET_SPEED


def test_tile_plugin_still_default_kind():
    src = '''
PLUGIN = {"id": "dash", "name": "仪表盘", "version": "1.0.0",
          "tile": {"size": [1, 2], "canvas": [5, 15]}}
'''
    man, errs = P.manifest_from_source(src)
    assert errs == []
    assert man["kind"] == "tile"
    assert man["pet"] is None


# ---------------------------------------------------------------- 注册表

def _registry(tmp_path):
    path = str(tmp_path / "plugins.json")
    reg = {"v": 1, "plugins": {
        "pet_demo": {"id": "pet_demo", "enabled": True, "dir": "/tmp/x",
                     "manifest": {"id": "pet_demo", "kind": "pet",
                                  "name": "宠物", "version": "1.0.0",
                                  "tile": {"size": [1, 1]},
                                  "pet": {"size": 200, "fps": 8, "speed": 200}}},
        "dash": {"id": "dash", "enabled": True, "dir": "/tmp/y",
                 "manifest": {"id": "dash", "name": "仪表盘", "version": "1.0.0",
                              "tile": {"size": [1, 2]}}},
    }}
    P.save_registry(reg, path)
    return path


def test_pet_not_in_apps_but_in_pet_entries(tmp_path):
    path = _registry(tmp_path)
    ids = [r["plugin"] for r in P.app_records(registry_path=path)]
    assert ids == ["dash"]                       # 宠物不进应用清单
    assert [e["id"] for e in P.pet_entries(path)] == ["pet_demo"]


# ---------------------------------------------------------------- 帧解码

def test_decode_frames_keeps_good_drops_bad():
    frames, errs = PET.decode_frames({
        "idle": [_png_b64(), "不是base64@@", "iVBORw0KGgo="],
        "walk": [_png_b64(), _png_b64()],
        "坏状态": "不是数组",
    })
    assert list(frames) == ["idle", "walk"]
    assert len(frames["idle"]) == 1
    assert len(frames["walk"]) == 2
    assert frames["idle"][0].width() == 8
    assert errs                                   # 坏帧有话说，但不抛


def test_decode_frames_rejects_empty():
    frames, errs = PET.decode_frames({"idle": []})
    assert frames == {}
    assert errs


def test_decode_frames_data_uri_and_limit():
    b64 = _png_b64()
    frames, _ = PET.decode_frames({"idle": ["data:image/png;base64," + b64]})
    assert len(frames["idle"]) == 1
    many = {"s": [b64] * (PET.MAX_FRAMES_PER_STATE + 8)}
    frames2, _ = PET.decode_frames(many)
    assert len(frames2["s"]) == PET.MAX_FRAMES_PER_STATE


# ---------------------------------------------------------------- 移动

def test_petlayer_walks_then_idles():
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])   # noqa: F841
    home = QWidget()
    home.resize(1000, 2160)
    pet = PET.PetLayer()
    pet.configure(size=100, fps=8, speed=100, height_ref=2160)
    assert pet.size_px == 100
    pet.set_frames({"idle": [_png_b64()], "walk": [_png_b64(), _png_b64()]})
    pet.attach(home)
    home.show()
    pet.place(0.10, 0.5)
    pet.apply_state({"state": "walk", "to": [0.60, 0.5]})
    for _ in range(600):                 # 30fps × 20s，足够走完 500px
        pet._on_tick()
    assert pet._walking is False
    assert pet._state == "idle"
    assert abs(pet._x + pet.width() / 2 - 600) < 2
    home.close()


def test_petlayer_follows_parent_resize():
    """首页建好之前挂上去时 home 还是 640x480，几何只能先算个假的。

    真机上第一版就是这样：宠物被摆在 (0,0)，等首页布局到 2560x1440 也不会再动。
    比例坐标是唯一正确的那一份，父容器一变就按比例重新落位。
    """
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])   # noqa: F841
    home = QWidget()
    home.resize(640, 480)                # 挂上去那一刻的默认尺寸
    pet = PET.PetLayer()
    pet.configure(size=100, fps=8, speed=100, height_ref=480)
    pet.set_frames({"idle": [_png_b64()]})
    pet.attach(home)
    home.show()
    assert pet._x == 0 and pet._y == 0   # 此刻什么都没算，就是原点
    pet.place(0.5, 0.8)
    assert pet._parent_size == (640, 480)

    home.resize(2560, 1440)              # 首页布局到位
    pet._on_tick()
    assert pet._parent_size == (2560, 1440)
    cx = pet._x + pet.width() / 2.0
    cy = pet._y + pet.height() / 2.0
    assert abs(cx - 0.5 * 2560) < 2      # 还是那 50% / 80%
    assert abs(cy - 0.8 * 1440) < 2
    home.close()


def test_petlayer_clamps_and_flips():
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])   # noqa: F841
    home = QWidget()
    home.resize(1000, 800)
    pet = PET.PetLayer()
    pet.configure(size=100, fps=8, speed=100, height_ref=800)
    pet.set_frames({"idle": [_png_b64()], "walk": [_png_b64()]})
    pet.attach(home)
    home.show()
    pet.place(0.5, 0.5)
    pet.apply_state({"state": "walk", "to": [0.0, 0.5]})   # 往左走
    pet._on_tick()
    assert pet._flip is True                                # 素材朝右，往左要翻
    pet.apply_state({"state": "walk", "to": [1.0, 1.0]})    # 越界会被夹住
    assert pet._tx <= home.width()
    assert pet._ty <= home.height()
    home.close()


def test_petlayer_pauses_when_screen_blanked():
    """关屏时定时器必须真的停：电视常年关屏不关机，夜里不该还在重绘。"""
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])   # noqa: F841
    home = QWidget()
    home.resize(1000, 2160)
    pet = PET.PetLayer()
    pet.configure(size=100, fps=8, speed=100, height_ref=2160)
    pet.set_frames({"idle": [_png_b64()], "walk": [_png_b64()]})
    pet.attach(home)
    home.show()
    pet.place(0.10, 0.5)
    assert pet._timer.isActive()
    pet.set_awake(False)
    assert not pet._timer.isActive()
    pet.set_awake(True)
    assert pet._timer.isActive()
    home.close()


def test_petlayer_two_speed_ticks():
    """走动 15fps、静止最多 8fps：节拍要随状态换，不能一直 30fps 烧合成器。"""
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])   # noqa: F841
    home = QWidget()
    home.resize(1000, 2160)
    pet = PET.PetLayer()
    pet.configure(size=100, fps=8, speed=100, height_ref=2160)
    pet.set_frames({"idle": [_png_b64()], "walk": [_png_b64()]})
    pet.attach(home)
    home.show()
    pet.place(0.10, 0.5)
    pet.apply_state({"state": "walk", "to": [0.60, 0.5]})
    pet._on_tick()
    assert pet._timer.interval() == 125          # fps=8 → 走动 8fps
    pet.configure(size=100, fps=24, speed=100, height_ref=2160)
    pet._on_tick()
    assert pet._timer.interval() <= 42           # 1000/24=41.7，上限附近
    pet.apply_state({"state": "idle"})
    pet._on_tick()
    assert pet._timer.interval() == PET.PetLayer.STILL_MIN_MS
    home.close()


# ---------------------------------------------------------------- 宠物 × AI（2.7.36）

_APP = None       # 模块级持有：局部变量出栈就回收 QApplication，控件跟着全废


def _held_pet(width=1000, height=2160, fx=0.82):
    from PyQt6.QtWidgets import QApplication, QWidget
    global _APP
    _APP = QApplication.instance() or QApplication([])
    home = QWidget()
    home.resize(width, height)
    pet = PET.PetLayer()
    pet.configure(size=100, fps=8, speed=100, height_ref=height)
    pet.set_frames({"idle": [_png_b64()], "walk": [_png_b64()],
                    "sit": [_png_b64()]})
    pet.attach(home)
    home.show()
    pet.place(fx, 0.8)
    return home, pet


def test_pet_hold_stops_walking():
    """被叫住：插件的走动指令一律不理，不迈步、坐下、朝屏幕中间。"""
    home, pet = _held_pet()
    pet.apply_state({"state": "walk", "to": [0.10, 0.8]})
    pet._on_tick()
    assert pet._walking is True
    pet.hold()
    assert pet._hold is True
    assert pet._walking is False
    assert pet._state == "sit"            # 有 sit 就坐，没有才回 idle
    pet.apply_state({"state": "walk", "to": [0.05, 0.5]})   # 说话期间插件还在推
    assert pet._walking is False
    x0 = pet._x
    for _ in range(30):
        pet._on_tick()
    assert pet._x == x0                    # 一步都没挪
    # 猫在右半边 → 翻面朝左（屏幕中心在它左边）
    assert pet._flip is True
    home.close()


def test_pet_unhold_lets_plugin_drive_again():
    """说完话放开：下一次插件下发的目标点照常生效，猫自己走回去。"""
    home, pet = _held_pet()
    pet.hold()
    pet.unhold()
    assert pet._hold is False
    pet.apply_state({"state": "walk", "to": [0.10, 0.8]})
    assert pet._walking is True
    home.close()


def test_pet_hold_face_center_from_left():
    """在左半边就该朝右 —— 翻面方向跟着猫此刻站哪边，不是写死一种。"""
    home, pet = _held_pet(fx=0.10)
    pet.hold()
    assert pet._flip is False              # 素材默认朝右
    home.close()


def test_petbubble_streams_and_keeps_last_lines():
    """气泡是首页子控件：贴猫头顶、尾巴指着猫，文字流式追加、只留最后三行。"""
    from PyQt6.QtWidgets import QWidget
    home, pet = _held_pet(width=2560, height=1440, fx=0.82)
    bub = PET.PetBubble(home)
    assert bub.open(pet) is True
    assert bub.isVisible() is False            # 没字的时候不显形，空框难看
    assert bub.feed("成都今天") is True
    assert bub.isVisible()
    g, pg = bub.geometry(), pet.geometry()
    assert g.bottom() <= pg.top() + 2          # 在猫上面（含尾巴那一段重叠）
    assert g.left() >= 0
    assert g.right() <= home.width() - 1
    assert bub._tail_down is True
    assert bub.text() == "成都今天"

    long_text = "下雨概率七成，出门记得带伞，明早转晴，最低六度。" * 6
    for i in range(0, len(long_text), 2):
        bub.feed(long_text[i:i + 2])
    assert len(bub._lines) <= PET.PetBubble.MAX_LINES      # 往上滚，不会越写越高
    assert bub.text().endswith(long_text[-2:])
    h_small = bub.geometry().height()
    assert h_small <= pet.geometry().top()                  # 框比猫到屏幕顶还小，没顶出去

    # 猫贴着屏幕上沿：气泡翻到它下面，尾巴朝上
    pet.place(0.5, 0.02)
    bub.reposition(pet)
    assert bub._tail_down is False
    assert bub.geometry().top() > pet.geometry().bottom() - 2

    bub.close()
    assert bub.isVisible() is False
    assert bub.text() == ""
    home.close()


def test_petbubble_box_is_small():
    """框要小：固定宽（屏宽 34%，2160p 上限 520）、最多三行、字号 26。"""
    home, pet = _held_pet(width=2560, height=1440, fx=0.5)
    bub = PET.PetBubble(home)
    bub.open(pet)
    bub.feed("一" * 120)
    u = home.height() / 1080.0
    assert bub.geometry().width() == int(min(2560 * 0.34, 520 * u))
    assert bub.geometry().height() <= int(26 * u * 1.35) * 3 + 200
    home.close()
