#!/usr/bin/env python3
"""桌面豆芽：骨骼版宠物插件（kind=pet，只发状态，不发帧）。

和 pet_cat 的区别：猫是「一套烘焙好的整帧」，豆芽是「三件贴图 + 一套骨架」，
动画由桌面端按 60fps 实时算（见 app/server/pet_rig.py）。所以这个插件里
既没有 base64 帧，也不需要有 —— 它只负责「豆芽现在想干嘛」：

    pet.engine = "rig"        桌面用骨骼引擎画，不用帧
    pet.assets = "pet_douya"  贴图在 /usr/local/share/fnos-tv/pet/pet_douya/

贴图不能塞进插件目录（宠物插件必须单文件），所以走随包部署那条路。
"""

import random
import time

PLUGIN = {
    "id": "pet_douya",
    "name": "桌面豆芽",
    "version": "1.0.4",
    "kind": "pet",
    "desc": "Q 版女孩「豆芽」：有点懒、话不多，被问才认真答；骨骼动画，60fps",
    "author": "laomi",
    "pet": {
        "engine": "rig",
        "assets": "pet_douya",
        "size": 360,
        "fps": 60,
        "speed": 260,
        "say": "bubble",
    },
    "permissions": [],
}

from fntv_plugin import Plugin  # noqa: E402

p = Plugin("pet_douya")

_rnd = random.Random()
_started = False
_mood = "idle"
_next = 0.0
_last = (0.82, 0.940)   # 开机就站在地板上，别从半空开始


def _pick():
    """挑一个落点：横向往中间偏（边上会被裁掉半个人），纵向钉在地板上。

    纵向别学猫那样随便给：桌宠没有地面，y 一散开就变成"站在半空中"——
    真机上她停在屏幕中间、脚底下什么都没有。首页底下那条地板带大约在
    屏幕高度的 88%~94%，只在这个带子里走。
    """
    x = min(0.90, max(0.10, _rnd.gauss(0.55, 0.20)))
    y = min(0.948, max(0.932, _rnd.gauss(0.940, 0.005)))
    if abs(x - _last[0]) < 0.12 and abs(y - _last[1]) < 0.12:
        x = 1.0 - x if x < 0.5 else 0.24
    return (round(x, 2), round(y, 2))


def think(ctx):
    """一秒一拍。豆芽懒，走动比猫少，站着的比例高。"""
    global _started, _mood, _next, _last
    if not _started:
        p.pet_state("sit", to=_last)
        _started = True
        _next = time.time() + 10
        return

    now = time.time()
    if now < _next:
        return

    hour = time.localtime().tm_hour
    night = hour < 6 or hour >= 23

    if night:
        if _mood != "sleep" or _rnd.random() < 0.2:
            _last = _pick()
            p.pet_state("sleep", to=_last)
            _mood = "sleep"
        _next = now + _rnd.uniform(120, 240)
        return

    roll = _rnd.random()
    if roll < 0.35:
        _last = _pick()
        p.pet_state("walk", to=_last)
        _mood = "walk"
        _next = now + _rnd.uniform(6, 12)
    elif roll < 0.80:
        p.pet_state("sit")
        _mood = "sit"
        _next = now + _rnd.uniform(12, 26)
    else:
        p.pet_state("sleep")
        _mood = "sleep"
        _next = now + _rnd.uniform(30, 60)


p.every(1.0, think)
p.run()
