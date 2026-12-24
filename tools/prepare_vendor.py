#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""把桌面运行依赖收进 app/vendor，供 run-as=package 的 FPK 离线使用。

不在目标机 apt 安装任何东西：cage/Xwayland、Qt6 + PyQt6 + WebEngine、
mpv/ffmpeg、PulseAudio、输入/显示小工具、X11 Python 依赖（PyQt6 自带）以及
它们不在 fnOS 基础系统保证内的共享库，全部放进应用自己的 vendor 目录。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

SKIP_LIBS = {
    "libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1",
    "libresolv.so.2", "libutil.so.1", "libnsl.so.1", "libanl.so.1",
    "ld-linux-x86-64.so.2", "linux-vdso.so.1",
}
BINARIES = [
    "cage", "mpv", "ffmpeg", "ffprobe", "xdotool", "xrandr", "xset",
    "xprop", "xwininfo", "xdpyinfo", "amixer", "aplay", "arecord",
    "unclutter", "espeak-ng", "bwrap", "pactl",
]
PULSE_WRAPPER = r'''#!/bin/sh
V="${FNOS_TV_VENDOR:-$(cd "$(dirname "$0")/.." && pwd)}"
export LD_LIBRARY_PATH="$V/lib:${LD_LIBRARY_PATH:-}"
exec "$V/libexec/pulseaudio" --dl-search-path="$V/pulse/modules" -n -F "$V/pulse/default.pa" "$@"
'''


def log(msg):
    print("   [vendor] " + msg)


def _run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True)
    return p.returncode, p.stdout


def _copy_file(src, dst, mode=None):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        try:
            os.unlink(dst)
        except OSError:
            pass
    shutil.copy2(src, dst)
    if mode is not None:
        os.chmod(dst, mode)


def _copy_tree(src, dst, ignore_pycache=True):
    if not os.path.isdir(src):
        return
    if os.path.exists(dst):
        shutil.rmtree(dst)

    def _ignore(_d, names):
        out = []
        if ignore_pycache and "__pycache__" in names:
            out.append("__pycache__")
        return out

    shutil.copytree(src, dst, symlinks=False, ignore=_ignore, ignore_dangling_symlinks=True)


def _find_xwayland(tmp):
    for cand in ("/usr/bin/Xwayland", "/tmp/xw-extract/usr/bin/Xwayland"):
        if os.path.isfile(cand):
            return cand
    log("系统无 Xwayland，尝试离线包提取 ...")
    rc, out = _run(["apt-get", "download", "xwayland"])
    if rc != 0:
        raise RuntimeError("无法获取 Xwayland 二进制：%s" % out[-300:])
    deb = ""
    for name in os.listdir("."):
        if name.startswith("xwayland") and name.endswith(".deb"):
            deb = os.path.abspath(name)
            break
    if not deb:
        raise RuntimeError("apt-get download xwayland 未产出 deb")
    rc, out = _run(["dpkg-deb", "-x", deb, tmp])
    if rc != 0:
        raise RuntimeError("解包 Xwayland deb 失败：%s" % out[-300:])
    path = os.path.join(tmp, "usr", "bin", "Xwayland")
    if not os.path.isfile(path):
        raise RuntimeError("Xwayland deb 解包后找不到 usr/bin/Xwayland")
    return path


class LibCollector:
    def __init__(self, libdir):
        self.libdir = libdir
        os.makedirs(libdir, exist_ok=True)
        self.seen_real = set()
        self.seen_names = set()

    def add_binary(self, path):
        rc, out = _run(["ldd", path])
        if rc != 0 and "not a dynamic executable" not in out:
            log("ldd 警告 %s: %s" % (path, out.strip()[:160]))
        self._parse(out)

    def _parse(self, out):
        for line in out.splitlines():
            line = line.strip()
            if "=>" in line:
                left, right = line.split("=>", 1)
                name = left.strip()
                right = right.strip()
                if right.startswith("not found"):
                    log("缺库：%s" % name)
                    continue
                src = right.split(" (", 1)[0].strip()
            else:
                name = line.split(" (", 1)[0].strip()
                if not name.startswith("/"):
                    continue
                src = name
                name = os.path.basename(src)
            if not src or not os.path.exists(src):
                continue
            base = os.path.basename(src)
            if base in SKIP_LIBS or name in SKIP_LIBS:
                continue
            real = os.path.realpath(src)
            real_base = os.path.basename(real)
            dst_real = os.path.join(self.libdir, real_base)
            if real_base not in self.seen_real:
                _copy_file(real, dst_real)
                self.seen_real.add(real_base)
            # 需要的 soname（例如 libQt6Core.so.6）指向实文件
            for link_name in (base, name):
                if not link_name or link_name in SKIP_LIBS:
                    continue
                link_name = os.path.basename(link_name)
                if link_name == real_base or link_name in self.seen_names:
                    continue
                link_path = os.path.join(self.libdir, link_name)
                try:
                    if os.path.lexists(link_path):
                        os.unlink(link_path)
                    os.symlink(real_base, link_path)
                    self.seen_names.add(link_name)
                except OSError:
                    pass

    def pin(self, src):
        """强制某个 soname 指向指定实文件（覆盖先扫到的旧版本）。

        典型场景：mpv 链系统 libva.so.2（2.17），ffmpeg 经 RUNPATH 链飞牛
        mediasrv 的 libva.so.2（2.25），两者 soname 相同、实文件版本不同。
        目标机系统驱动 iHD 导出 __vaDriverInit_1_20，旧 libva 1.17 只找
        1_17 及以下入口点，必然报 “no function __vaDriverInit_1_0”，硬解
        不可用；必须让 vendor 里的 soname 统一指向 mediasrv 那份新 libva。
        """
        if not src or not os.path.exists(src):
            return False
        real = os.path.realpath(src)
        real_base = os.path.basename(real)
        if real_base not in self.seen_real:
            _copy_file(real, os.path.join(self.libdir, real_base))
            self.seen_real.add(real_base)
        link_name = os.path.basename(src)
        link_path = os.path.join(self.libdir, link_name)
        try:
            if os.path.lexists(link_path):
                os.unlink(link_path)
            os.symlink(real_base, link_path)
            self.seen_names.add(link_name)
        except OSError:
            return False
        return True


def prepare(dest):
    if os.path.exists(dest):
        shutil.rmtree(dest)
    for sub in ("bin", "lib", "libexec", "python", "qt6/plugins", "qt6/libexec",
                "qt6/resources", "qt6/locales", "pulse/modules",
                "pulse/share", "share"):
        os.makedirs(os.path.join(dest, sub), exist_ok=True)
    collector = LibCollector(os.path.join(dest, "lib"))

    # 1) PyQt6（纯 Python + pyuic；含 WebEngine 绑定）
    py_src = "/usr/lib/python3/dist-packages/PyQt6"
    if not os.path.isdir(py_src):
        raise RuntimeError("未安装 python3-pyqt6：找不到 " + py_src)
    _copy_tree(py_src, os.path.join(dest, "python", "PyQt6"))
    # websockets：fnos_login/cdp_cookies 登录 NAS（wss 加密信封）必需。
    # fnOS 基础镜像里没有 python3-websockets（只有 cryptography），不随包会
    # 导致面板/相册/启动器静默登录失败（2.7.163 真机踩到）。10.4 是纯
    # Python 包（可选 .so 加速不存在于 Debian 包），直接拷贝源码目录即可。
    ws_src = "/usr/lib/python3/dist-packages/websockets"
    if not os.path.isdir(ws_src):
        raise RuntimeError("未安装 python3-websockets：找不到 " + ws_src)
    _copy_tree(ws_src, os.path.join(dest, "python", "websockets"))
    log("PyQt6 / websockets 已打包")
    for root, _dirs, files in os.walk(os.path.join(dest, "python")):
        for f in files:
            if f.endswith(".so"):
                collector.add_binary(os.path.join(root, f))

    # 2) Qt6 插件 / WebEngine 进程 / 资源 / locale
    plugins_src = "/usr/lib/x86_64-linux-gnu/qt6/plugins"
    _copy_tree(plugins_src, os.path.join(dest, "qt6", "plugins"))
    for root, _dirs, files in os.walk(os.path.join(dest, "qt6", "plugins")):
        for f in files:
            if f.endswith(".so"):
                collector.add_binary(os.path.join(root, f))
    qwp = "/usr/lib/qt6/libexec/QtWebEngineProcess"
    if os.path.isfile(qwp):
        _copy_file(qwp, os.path.join(dest, "qt6", "libexec", "QtWebEngineProcess"),
                   mode=0o755)
        collector.add_binary(qwp)
    resources = "/usr/share/qt6/resources"
    if os.path.isdir(resources):
        for name in os.listdir(resources):
            src = os.path.join(resources, name)
            if os.path.isfile(src):
                _copy_file(src, os.path.join(dest, "qt6", "resources", name))
    locale_src = "/usr/share/qt6/translations/qtwebengine_locales"
    if os.path.isdir(locale_src):
        _copy_tree(locale_src,
                   os.path.join(dest, "qt6", "locales", "qtwebengine_locales"))
    log("Qt6 插件 / WebEngine 资源已打包")

    # 3) 可执行文件
    available = set()
    custom_cage = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cage", "cage")
    for name in BINARIES:
        src = shutil.which(name) or ("/usr/bin/" + name if os.path.isfile("/usr/bin/" + name) else "")
        if name == "cage" and os.path.isfile(custom_cage):
            src = custom_cage
            log("cage 使用随包自建版本（带 FPK 息屏控制 socket）：%s" % src)
        if not src or not os.path.isfile(src):
            log("跳过不存在的 %s" % name)
            continue
        _copy_file(src, os.path.join(dest, "bin", name), mode=0o755)
        collector.add_binary(src)
        available.add(name)
    xw = _find_xwayland(os.path.join(dest, "_tmp_xw"))
    _copy_file(xw, os.path.join(dest, "bin", "Xwayland"), mode=0o755)
    collector.add_binary(xw)
    available.add("Xwayland")
    shutil.rmtree(os.path.join(dest, "_tmp_xw"), ignore_errors=True)

    # PulseAudio：二进制放 libexec，用 wrapper 把模块搜索路径指到 vendor
    pulse_src = "/usr/bin/pulseaudio"
    if os.path.isfile(pulse_src):
        _copy_file(pulse_src, os.path.join(dest, "libexec", "pulseaudio"),
                   mode=0o755)
        collector.add_binary(pulse_src)
        wrap = os.path.join(dest, "bin", "pulseaudio")
        with open(wrap, "w", encoding="utf-8") as fh:
            fh.write(PULSE_WRAPPER)
        os.chmod(wrap, 0o755)
        available.add("pulseaudio")
        for src, rel in (("/etc/pulse", "pulse"),
                         ("/usr/share/pulseaudio/alsa-mixer",
                          "pulse/share/alsa-mixer")):
            if os.path.isdir(src):
                _copy_tree(src, os.path.join(dest, rel))
        # 去掉对宿主 /etc/pulse/*.d 的 include，避免干净机器上目录不存在时报错
        dpa = os.path.join(dest, "pulse", "default.pa")
        if os.path.isfile(dpa):
            lines = []
            for line in open(dpa, encoding="utf-8", errors="replace"):
                if ".include /etc/pulse/" in line:
                    continue
                lines.append(line)
            with open(dpa, "w", encoding="utf-8") as fh:
                fh.writelines(lines)
        for mod_dir in ("/usr/lib/x86_64-linux-gnu/pulseaudio",
                        "/usr/lib/pulse-16.1+dfsg1/modules"):
            if not os.path.isdir(mod_dir):
                continue
            for f in os.listdir(mod_dir):
                src = os.path.join(mod_dir, f)
                if not os.path.isfile(src):
                    continue
                if f.endswith(".so"):
                    _copy_file(src, os.path.join(dest, "pulse", "modules", f),
                               mode=0o755)
                    collector.add_binary(src)
                else:
                    _copy_file(src, os.path.join(dest, "pulse", "modules", f))
    else:
        log("跳过不存在的 pulseaudio")

    # espeak 数据（离线 TTS 兜底）
    for src, rel in (("/usr/lib/x86_64-linux-gnu/espeak-ng-data", "share/espeak-ng-data"),
                     ("/usr/share/espeak-ng-data", "share/espeak-ng-data")):
        if os.path.isdir(src):
            _copy_tree(src, os.path.join(dest, rel))
            break

    # libva：系统与飞牛 mediasrv 各带一份同名 soname，必须优先 mediasrv 的
    # 2.25（与系统/mediasrv 的 iHD/i965 驱动入口点 1_20/1_25 配套）。仅当
    # 编译机存在这份库时才固定；否则维持常规收集结果。
    mediasrv_lib = "/usr/trim/lib/mediasrv/lib"
    for name in ("libva.so.2", "libva-drm.so.2"):
        src = os.path.join(mediasrv_lib, name)
        if os.path.exists(src) and collector.pin(src):
            log("固定 %s -> %s" % (name, os.path.basename(os.path.realpath(src))))

    # 记清单，方便打包后核对与排障
    manifest = os.path.join(dest, "VENDOR_MANIFEST.txt")
    with open(manifest, "w", encoding="utf-8") as fh:
        fh.write("bins: " + ",".join(sorted(available)) + "\n")
        fh.write("libs: %d\n" % len(collector.seen_real))
    total = sum(os.path.getsize(os.path.join(dp, f))
                for dp, _d, fs in os.walk(dest) for f in fs
                if os.path.isfile(os.path.join(dp, f)) and not os.path.islink(os.path.join(dp, f)))
    log("完成：%s（约 %.1f MB，%d 个共享库）"
        % (dest, total / 1048576.0, len(collector.seen_real)))
    return 0


def main(argv):
    dest = argv[1] if len(argv) > 1 else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "vendor")
    return prepare(os.path.abspath(dest))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
