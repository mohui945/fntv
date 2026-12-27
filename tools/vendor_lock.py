#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""随包 vendor 的供应链基线 / 许可证 / SBOM 工具。

职责：
- load_baseline / verify_and_lock：构建期基线校验与文件哈希锁定；
- sync：开发者有意升级随包依赖后，重新生成
  tools/vendor_baseline.json、app/vendor-licenses/ 与根目录
  THIRD_PARTY_NOTICES.md；
- build_sbom：用锁定基线与本次实际文件清单生成 CycloneDX 1.5 SBOM；
- verify_vendor_tree：打包后的独立复核（哈希 / 许可证 / SBOM 一致性）。

基线（tools/vendor_baseline.json）固定：
- 宿主系统基线（Debian 12 bookworm x86_64 / glibc 2.36 / CPython 3.11）；
- 随包 Debian 组件的精确版本、源码包、许可证与版权文本哈希；
- 两个离线 .deb 来源（Xwayland / FFmpeg Debian 包）的版本与 sha256；
- 项目自建组件（cage）的源码位置与版本；
- 每个随包文件的 sha256（symlink 记 ->target），构建时不一致即失败。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
BASELINE_REL = "tools/vendor_baseline.json"
LICENSE_DIR_REL = "app/vendor-licenses"
NOTICE_REL = "THIRD_PARTY_NOTICES.md"
APP_VERSION_RE = re.compile(r"^version\s*=\s*(.+?)\s*$")

# Debian copyright 里常见的短名 -> SPDX 表达式。遇到未收录的短名时 sync 会
# 报错并要求人工确认后补表，避免把未知许可证静默写成 "NOASSERTION"。
DEB_LICENSE_TO_SPDX = {
    "Expat": "MIT",
    "MIT": "MIT",
    "MIT-0": "MIT-0",
    "GPL-2": "GPL-2.0-only",
    "GPL-2+": "GPL-2.0-or-later",
    "GPL-3": "GPL-3.0-only",
    "GPL-3+": "GPL-3.0-or-later",
    "LGPL-2": "LGPL-2.0-only",
    "LGPL-2+": "LGPL-2.0-or-later",
    "LGPL-2.1": "LGPL-2.1-only",
    "LGPL-2.1+": "LGPL-2.1-or-later",
    "LGPL-3": "LGPL-3.0-only",
    "LGPL-3+": "LGPL-3.0-or-later",
    "BSD-2-clause": "BSD-2-Clause",
    "BSD-2-Clause": "BSD-2-Clause",
    "BSD-3-clause": "BSD-3-Clause",
    "BSD-3-Clause": "BSD-3-Clause",
    "BSD-4-clause": "BSD-4-Clause",
    "Apache-2.0": "Apache-2.0",
    "Apache-2": "Apache-2.0",
    "MPL-2.0": "MPL-2.0",
    "MPL-1.1": "MPL-1.1",
    "ISC": "ISC",
    "Zlib": "Zlib",
    "BSL-1.0": "BSL-1.0",
    "Unlicense": "Unlicense",
    "CC0-1.0": "CC0-1.0",
    "CC-BY-3.0": "CC-BY-3.0",
    "CC-BY-SA-3.0": "CC-BY-SA-3.0",
    "Public-Domain": "LicenseRef-Public-Domain",
    "PD": "LicenseRef-Public-Domain",
    "OFL-1.1": "OFL-1.1",
    "PSF-2": "PSF-2.0",
    "Python-2.0": "Python-2.0",
    "curl": "curl",
    "OpenSSL": "OpenSSL",
    "Artistic": "Artistic-1.0",
    "Artistic-2.0": "Artistic-2.0",
    "WTFPL": "WTFPL",
    "BSDL": "BSD-3-Clause",
    "X11": "X11",
    "Vim": "Vim",
    "NCSA": "NCSA",
    "Libpng": "Libpng",
    "IJG": "IJG",
    "HPND": "HPND",
    "SGI-B-2.0": "SGI-B-2.0",
    "Sleepycat": "Sleepycat",
    "CDDL": "CDDL-1.0",
    "CDDL-1.0": "CDDL-1.0",
    "eCos-2.0": "eCos-2.0",
    "GFDL-1.3": "GFDL-1.3-only",
    "GFDL-1.3+": "GFDL-1.3-or-later",
    "GFDL-1.2": "GFDL-1.2-only",
    "GFDL-1.2+": "GFDL-1.2-or-later",
    "LGPL-2.1-only": "LGPL-2.1-only",
    "GPL-2.0-only": "GPL-2.0-only",
    "GPL-2.0-or-later": "GPL-2.0-or-later",
    "LPGL-2.1+": "LGPL-2.1-or-later",
    "CC0": "CC0-1.0",
    "public-domain": "LicenseRef-Public-Domain",
    "libpng": "Libpng",
    "zlib": "Zlib",
    "MIT-1": "MIT",
    "MIT/X11": "MIT",
    "MIT/X Consortium License": "MIT",
    "GPL-3.0+": "GPL-3.0-or-later",
    "GPL-2.0+": "GPL-2.0-or-later",
    "FTL": "FTL",
    "BSD-2": "BSD-2-Clause",
    "BSD-3": "BSD-3-Clause",
    "BSD-3-google": "BSD-3-Clause",
    "BSD-3-clause-Google": "BSD-3-Clause",
    "BSD-3-clause-Cambridge": "LicenseRef-BSD-3-clause-Cambridge",
    "zlib/libpng": "Zlib",
    "Apache-2.0-with-GPL2-LGPL2-Exception": "Apache-2.0",
    "TCP-wrappers": "LicenseRef-TCP-wrappers",
    "SIP": "LicenseRef-SIP",
    "GPL-2-or-3": "GPL-2.0-only OR GPL-3.0-only",
    "LGPL-2.1+~OpenSSL": "LGPL-2.1-or-later",
    "AFL-2.1": "AFL-2.1",
    "TU-Berlin-2.0": "TU-Berlin-2.0",
    "WTFPL-2": "WTFPL",
}

# 许可证短名无法从 Debian copyright 自动判定（旧式自由文本 / 复合表达式 /
# 自定义例外）的组件，由人工核对 debian/copyright 后显式登记。
# 键为二进制包名，值为 SPDX 表达式；copyright 原文仍随包提供。
LICENSE_OVERRIDES = {
    "espeak-ng": "GPL-3.0-or-later",
    "espeak-ng-data": "GPL-3.0-or-later",
    "libasound2": "LGPL-2.1-or-later",
    "libavahi-client3": "LGPL-2.1-or-later",
    "libavahi-common3": "LGPL-2.1-or-later",
    "libb2-1": "CC0-1.0",
    "libbz2-1.0": "bzip2-1.0.6",
    "libcaca0": "WTFPL",
    "libcairo-gobject2": "LGPL-2.1-only OR MPL-1.1",
    "libcairo2": "LGPL-2.1-only OR MPL-1.1",
    "libcdio-cdda2": "GPL-2.0-or-later",
    "libcdio-paranoia2": "GPL-2.0-or-later",
    "libcups2": "Apache-2.0",
    "libdbus-1-3": "GPL-2.0-or-later OR AFL-2.1",
    "libdc1394-25": "LGPL-2.0-or-later",
    "libespeak-ng1": "GPL-3.0-or-later",
    "libflite1": "GPL-2.0-or-later",
    "libfontconfig1": "MIT",
    "libfontenc1": "MIT",
    "libfreetype6": "FTL",
    "libgcc-s1": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libgcrypt20": "LGPL-2.1-or-later",
    "libgfortran5": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libglib2.0-0": "LGPL-2.1-or-later",
    "libgnutls30": "LGPL-2.1-or-later",
    "libgomp1": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libgsm1": "TU-Berlin-2.0",
    "libgssapi-krb5-2": "MIT",
    "libgstreamer-plugins-base1.0-0": "LGPL-2.0-or-later",
    "libgstreamer1.0-0": "LGPL-2.0-or-later",
    "libice6": "MIT",
    "libiec61883-0": "LGPL-2.1-or-later",
    "libjpeg62-turbo": "LicenseRef-BSD-BY-LC-NE",
    "libjxl0.7": "BSD-3-Clause",
    "libk5crypto3": "MIT",
    "libkrb5-3": "MIT",
    "libkrb5support0": "MIT",
    "libminizip1": "Zlib",
    "libncursesw6": "MIT",
    "libnsl2": "LGPL-2.1-or-later",
    "libnuma1": "LGPL-2.1-or-later",
    "libopenjp2-7": "BSD-2-Clause",
    "liborc-0.4-0": "BSD-2-Clause",
    "libpcre2-16-0": "LicenseRef-BSD-3-clause-Cambridge",
    "libpcre2-8-0": "LicenseRef-BSD-3-clause-Cambridge",
    "libpixman-1-0": "MIT",
    "libpng16-16": "Libpng",
    "libpocketsphinx3": "BSD-2-Clause",
    "libproxy1v5": "LGPL-2.1-or-later",
    "libpython3.11": "PSF-2.0",
    "libqt6webchannel6": "LGPL-3.0-only OR GPL-2.0-only",
    "libquadmath0": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libraw1394-11": "LGPL-2.1-or-later",
    "libre2-9": "BSD-3-Clause",
    "libsdl2-2.0-0": "Zlib",
    "libselinux1": "LicenseRef-Public-Domain",
    "libsm6": "MIT",
    "libsonic0": "Apache-2.0",
    "libsqlite3-0": "LicenseRef-Public-Domain",
    "libssh-gcrypt-4": "LGPL-2.1-or-later",
    "libsvtav1enc1": "BSD-3-Clause-Clear",
    "libtasn1-6": "LGPL-2.1-or-later",
    "libtdb1": "GPL-3.0-or-later",
    "libtinfo6": "MIT",
    "libusb-1.0-0": "LGPL-2.1-or-later",
    "libvidstab1.1": "GPL-2.0-or-later",
    "libwebp7": "BSD-3-Clause",
    "libwebpdemux2": "BSD-3-Clause",
    "libwebpmux3": "BSD-3-Clause",
    "libwrap0": "LicenseRef-TCP-wrappers",
    "libx11-6": "MIT",
    "libx11-xcb1": "MIT",
    "libxau6": "MIT",
    "libxcb-composite0": "MIT",
    "libxcb-dri3-0": "MIT",
    "libxcb-glx0": "MIT",
    "libxcb-icccm4": "MIT",
    "libxcb-image0": "MIT",
    "libxcb-keysyms1": "MIT",
    "libxcb-present0": "MIT",
    "libxcb-randr0": "MIT",
    "libxcb-render-util0": "MIT",
    "libxcb-render0": "MIT",
    "libxcb-res0": "MIT",
    "libxcb-shape0": "MIT",
    "libxcb-shm0": "MIT",
    "libxcb-sync1": "MIT",
    "libxcb-xfixes0": "MIT",
    "libxcb-xinput0": "MIT",
    "libxcb-xkb1": "MIT",
    "libxcb1": "MIT",
    "libxcomposite1": "MIT",
    "libxcursor1": "MIT",
    "libxdamage1": "MIT",
    "libxdmcp6": "MIT",
    "libxext6": "MIT",
    "libxfixes3": "MIT",
    "libxfont2": "MIT",
    "libxi6": "MIT",
    "libxinerama1": "MIT",
    "libxkbcommon-x11-0": "MIT",
    "libxkbcommon0": "MIT",
    "libxkbfile1": "MIT",
    "libxml2": "MIT",
    "libxmuu1": "MIT",
    "libxpresent1": "MIT",
    "libxrandr2": "MIT",
    "libxrender1": "MIT",
    "libxshmfence1": "MIT",
    "libxslt1.1": "MIT",
    "libxss1": "MIT",
    "libxtst6": "MIT",
    "libxv1": "MIT",
    "libxxf86dga1": "MIT",
    "libxxf86vm1": "MIT",
    "libzimg2": "WTFPL",
    "python3-pyqt6.sip": "LicenseRef-SIP OR GPL-2.0-only OR GPL-3.0-only",
    "x11-utils": "MIT",
    "x11-xserver-utils": "MIT",
    "xwayland": "MIT",
    "ffmpeg": "GPL-2.0-or-later",
    "libstdc++6": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libzmq5": "LGPL-3.0-or-later WITH LicenseRef-ZMQ-exception",
    "libwayland-client0": "MIT",
    "libwayland-cursor0": "MIT",
    "libwayland-egl1": "MIT",
    "libwayland-server0": "MIT",
}


def log(msg):
    print("   [lock] " + msg, flush=True)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_baseline(repo_root=None):
    root = repo_root or REPO
    path = os.path.join(root, BASELINE_REL)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dump_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def app_version(repo_root=None):
    root = repo_root or REPO
    with open(os.path.join(root, "manifest"), encoding="utf-8") as fh:
        for line in fh:
            m = APP_VERSION_RE.match(line.strip())
            if m:
                return m.group(1).strip("\"'")
    return "0"


def host_fingerprint():
    """当前构建宿主指纹，与基线 host 字段做逐项比对。"""
    os_id = os_ver = codename = ""
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            kv = dict(line.rstrip("\n").split("=", 1) for line in fh if "=" in line)
        os_id = kv.get("ID", "").strip('"')
        os_ver = kv.get("VERSION_ID", "").strip('"')
        codename = kv.get("VERSION_CODENAME", "").strip('"')
    except OSError:
        pass
    machine = os.uname().machine
    arch = {"x86_64": "amd64"}.get(machine, machine)
    libc = ""
    try:
        import platform
        libc = platform.libc_ver()[1]
    except Exception:
        pass
    py = "%d.%d" % (sys.version_info[0], sys.version_info[1])
    return {"os": os_id, "release": os_ver, "codename": codename,
            "arch": arch, "libc": libc, "python": py}


def _run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True)
    return p.returncode, p.stdout


def dpkg_meta(pkg):
    fmt = ("${Package}\t${Version}\t${Architecture}\t"
           "${source:Package}\t${source:Version}\t${Homepage}\n")
    rc, out = _run(["dpkg-query", "-W", "-f=" + fmt, pkg])
    if rc != 0 or not out.strip():
        raise RuntimeError("dpkg-query 找不到软件包 %s: %s" % (pkg, out.strip()))
    parts = out.splitlines()[0].split("\t")
    return {
        "name": parts[0], "version": parts[1], "arch": parts[2],
        "source": parts[3] or parts[0],
        "source_version": parts[4] or parts[1],
        "homepage": parts[5] if len(parts) > 5 else "",
    }


def _find_copyright(pkg):
    for cand in ("/usr/share/doc/%s/copyright" % pkg,
                 "/usr/share/doc/%s/copyright" % pkg.split(":")[0]):
        if os.path.isfile(cand):
            return cand
    # 多架构包名或文档目录改名
    base = pkg.split(":")[0]
    rc, out = _run(["dpkg", "-L", pkg])
    if rc == 0:
        for line in out.splitlines():
            if line.endswith("/copyright") and "/usr/share/doc/" in line:
                if os.path.isfile(line):
                    return line
    return ""


def parse_dep5_license(text):
    """从 Debian copyright（DEP-5）提取主 license 短名并映射 SPDX。

    规则：优先 Files: * 段落的 License 字段首行；没有通配段落时（如 Qt 系
    按文件逐一列举），取所有 Files 段落中出现次数最多的 License 短名。
    旧式自由文本 copyright 不猜，必须由 LICENSE_OVERRIDES 人工登记。
    """
    nt = text.replace("\r\n", "\n")
    if "Format:" not in nt[:400]:
        raise RuntimeError("旧式自由文本 copyright，需 LICENSE_OVERRIDES 人工登记")
    paragraphs = re.split(r"\n\s*\n", nt)
    candidates = []
    for para in paragraphs:
        lm = re.search(r"^License:\s*([^\n]+)$", para, re.M)
        if not lm:
            continue
        lic = lm.group(1).strip()
        if re.search(r"^Files:\s*\*\s*$", para, re.M):
            return _map_license(lic), lic
        if re.search(r"^Files:\s*\S", para, re.M):
            candidates.append(lic)
    if candidates:
        from collections import Counter
        counts = Counter(candidates)
        top = counts.most_common()
        if len(top) > 1 and top[0][1] == top[1][1]:
            raise RuntimeError("DEP5 多个 License 并列，需人工确认: %s" % top[:3])
        lic = top[0][0]
        return _map_license(lic), lic
    raise RuntimeError("copyright 中找不到主 License 字段")


def _map_license(raw):
    # 去掉行尾说明/注释，仅取首行短名
    name = raw.strip().splitlines()[0].strip()
    if name in DEB_LICENSE_TO_SPDX:
        return DEB_LICENSE_TO_SPDX[name]
    # 组合表达式：逐 token 映射（and/or/with），未知 token 则报错
    toks = re.split(r"\s+(and|or|with)\s+", name)
    out = []
    for i, tok in enumerate(toks):
        if i % 2 == 1:
            out.append(tok.upper())
        else:
            t = tok.strip()
            if t not in DEB_LICENSE_TO_SPDX:
                raise RuntimeError("未收录的 Debian license 短名: %r（原始: %r）" % (t, name))
            out.append(DEB_LICENSE_TO_SPDX[t])
    return " ".join(out)


def _copy_common_licenses(repo_root):
    src = "/usr/share/common-licenses"
    dst_root = os.path.join(repo_root, LICENSE_DIR_REL, "common")
    if os.path.isdir(dst_root):
        shutil.rmtree(dst_root)
    os.makedirs(dst_root, exist_ok=True)
    out = {}
    if not os.path.isdir(src):
        return out
    for name in sorted(os.listdir(src)):
        sp = os.path.join(src, name)
        if not os.path.isfile(sp):
            continue
        dp = os.path.join(dst_root, name)
        shutil.copy2(sp, dp)
        out[os.path.relpath(dp, repo_root)] = sha256_file(dp)
    return out


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _deb_meta(deb):
    rc, out = _run(["dpkg-deb", "-f", deb, "Package", "Version", "Architecture",
                    "Source", "Homepage"])
    if rc != 0:
        raise RuntimeError("读取 deb 元数据失败 %s: %s" % (deb, out))
    data = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip()] = v.strip()
    src = data.get("Source", data.get("Package", ""))
    src_ver = data.get("Version", "")
    if " " in src:
        src, src_ver = src.split(" ", 1)
    return {"name": data.get("Package", ""), "version": data.get("Version", ""),
            "arch": data.get("Architecture", ""), "source": src,
            "source_version": src_ver, "homepage": data.get("Homepage", "")}


def _deb_copyright(deb, pkg):
    """直接从 .deb 读 /usr/share/doc/<pkg>/copyright。"""
    import io
    p = subprocess.run(["dpkg-deb", "--fsys-tarfile", deb],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("dpkg-deb --fsys-tarfile 失败 %s" % deb)
    with tarfile.open(fileobj=io.BytesIO(p.stdout), mode="r:") as tf:
        for m in tf:
            n = m.name.lstrip("./")
            if n == "usr/share/doc/%s/copyright" % pkg:
                f = tf.extractfile(m)
                if f is not None:
                    return f.read().decode("utf-8", "replace")
    raise RuntimeError(".deb 内找不到 %s 的 copyright" % pkg)


def _deb_file_bytes(deb, member):
    with tempfile.TemporaryDirectory(prefix="fntv-deb-") as td:
        rc, out = _run(["dpkg-deb", "-x", deb, td])
        if rc != 0:
            raise RuntimeError("解包 deb 失败 %s: %s" % (deb, out[:200]))
        p = os.path.join(td, member)
        if not os.path.isfile(p):
            raise RuntimeError("deb 中缺少 %s" % member)
        with open(p, "rb") as fh:
            return fh.read()


def sync_baseline(repo_root=None, vendor_dir=None):
    """根据刚生成的 VENDOR_MANIFEST.json 刷新基线、版权文本与声明文档。

    只有在开发者有意升级 / 增删随包依赖后运行；构建流水线只用校验路径。
    """
    root = repo_root or REPO
    vendor = vendor_dir or os.path.join(root, "app", "vendor")
    baseline_path = os.path.join(root, BASELINE_REL)
    with open(os.path.join(vendor, "VENDOR_MANIFEST.json"), encoding="utf-8") as fh:
        manifest = json.load(fh)
    baseline = load_baseline(root)
    old_components = baseline.get("components") or {}
    baseline["packages"] = {}
    baseline["components"] = {}
    baseline.setdefault("deb_blobs", {})
    baseline["license_files"] = {}

    lic_root = os.path.join(root, LICENSE_DIR_REL)
    os.makedirs(os.path.join(lic_root, "debian"), exist_ok=True)
    os.makedirs(os.path.join(lic_root, "custom"), exist_ok=True)
    license_files = _copy_common_licenses(root)

    comp_meta = {}
    for comp in manifest.get("components", []):
        cid = comp["id"]
        kind = comp.get("kind", "")
        if kind == "custom":
            meta = dict(old_components.get(cid) or {})
            if not meta.get("license"):
                raise RuntimeError("自定义组件缺少基线元数据: " + cid)
            # cage：仓内源码许可证全文
            if cid == "fnos-tv-cage":
                src = os.path.join(root, "tools", "cage-src", "cage-0.1.4", "LICENSE")
                if not os.path.isfile(src):
                    raise RuntimeError("缺少 cage LICENSE: " + src)
                dst = os.path.join(lic_root, "custom", "fnos-tv-cage-LICENSE.txt")
                shutil.copy2(src, dst)
                meta["license_file"] = os.path.relpath(dst, root)
                meta["license_raw"] = "MIT (Expat)"
                meta.pop("license_override_text", None)
            elif cid == "fnos-tv-va-shim":
                src = os.path.join(root, "tools", "vendor-prebuilt", "LICENSE")
                if not os.path.isfile(src):
                    raise RuntimeError("缺少 VA 显示垫片 LICENSE: " + src)
                dst = os.path.join(lic_root, "custom", "fnos-tv-va-shim-LICENSE.txt")
                shutil.copy2(src, dst)
                meta["license_file"] = os.path.relpath(dst, root)
                meta["license_raw"] = "MIT"
                meta["license"] = "MIT"
            else:
                raise RuntimeError("未知自定义组件: " + cid)
            baseline["components"][cid] = meta
            license_files[meta["license_file"]] = sha256_file(os.path.join(root, meta["license_file"]))
            comp_meta[cid] = meta
            continue

        if kind == "deb-blob":
            cid = comp["id"]
            blob = baseline["deb_blobs"].get(cid)
            if not blob:
                raise RuntimeError("manifest 使用了未登记的 deb blob: " + cid)
            deb = _locate_deb(blob, root)
            meta = _deb_meta(deb)
            text = _deb_copyright(deb, meta["name"])
            rel = os.path.join("app", "vendor-licenses", "debian", cid + ".txt")
            dst = os.path.join(root, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            _write_text(dst, text)
            if cid in LICENSE_OVERRIDES:
                spdx, raw = LICENSE_OVERRIDES[cid], "人工核对 debian/copyright"
            else:
                spdx, raw = parse_dep5_license(text)
            meta.update({"license": spdx, "license_raw": raw,
                         "license_file": rel,
                         "copyright_sha256": sha256_file(dst),
                         "note": blob.get("note", ""),
                         "upstream": meta.get("homepage") or ("https://ffmpeg.org" if cid == "ffmpeg" else "https://www.x.org"),
                         "source_url": "https://sources.debian.org/src/%s/%s/" % (meta["source"], meta["source_version"] if meta.get("source_version") else meta["version"]),
                         "role": comp.get("role", "")})
            baseline["packages"][cid] = meta
            license_files[rel] = sha256_file(dst)
            comp_meta[cid] = meta
            continue

        # 普通 Debian 二进制包
        meta = dpkg_meta(cid)
        src_cp = _find_copyright(cid)
        if not src_cp:
            raise RuntimeError("软件包缺少 copyright 文件: " + cid)
        with open(src_cp, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        rel = os.path.join("app", "vendor-licenses", "debian", cid + ".txt")
        dst = os.path.join(root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        _write_text(dst, text)
        if cid in LICENSE_OVERRIDES:
            spdx, raw = LICENSE_OVERRIDES[cid], "人工核对 debian/copyright"
        else:
            try:
                spdx, raw = parse_dep5_license(text)
            except Exception as exc:
                raise RuntimeError("%s: %s" % (cid, exc))
        meta.update({"license": spdx, "license_raw": raw,
                     "license_file": rel,
                     "copyright_sha256": sha256_file(dst),
                     "upstream": meta.get("homepage") or "",
                     "source_url": "https://sources.debian.org/src/%s/%s/" % (meta["source"], meta["source_version"]),
                     "role": comp.get("role", "")})
        baseline["packages"][cid] = meta
        license_files[rel] = sha256_file(dst)
        comp_meta[cid] = meta

    baseline["license_files"] = dict(sorted(license_files.items()))
    baseline["files"] = {f["path"]: (("link:" + f["target"]) if f["type"] == "symlink"
                                      else f["sha256"]) for f in manifest["files"]}
    baseline["host_verified"] = manifest.get("host") or host_fingerprint()
    baseline["generated_at"] = manifest.get("generated_at", "")
    baseline["lock_version"] = int(baseline.get("lock_version") or 0) + 1
    dump_json(baseline_path, baseline)
    _write_notice(root, baseline, manifest)
    baseline["notices_sha256"] = sha256_file(os.path.join(root, NOTICE_REL))
    dump_json(baseline_path, baseline)
    log("基线已更新：%d 个组件，%d 个文件，%d 个许可证文件"
        % (len(comp_meta), len(baseline["files"]), len(license_files)))
    return 0


def _locate_deb(blob, root):
    env_dir = (os.environ.get("FNTV_VENDOR_DEB_DIR") or "").strip()
    dirs = []
    if env_dir:
        dirs.append(env_dir)
    dirs += [os.path.join(root, "tools", "vendor-debs"),
             "/var/cache/apt/archives", "/tmp"]
    pkg = blob["package"]
    arch = blob.get("arch", "amd64")
    want = blob["sha256"]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        fn = blob.get("filename")
        cands = []
        if fn:
            cands.append(os.path.join(d, fn))
        try:
            for n in os.listdir(d):
                if n.startswith(pkg + "_") and n.endswith("_%s.deb" % arch):
                    p = os.path.join(d, n)
                    if os.path.isfile(p):
                        cands.append(p)
        except OSError:
            pass
        for p in cands:
            try:
                if sha256_file(p) == want:
                    return p
            except OSError:
                pass
    # 不在本地缓存里：按精确版本下载并校验固定哈希
    with tempfile.TemporaryDirectory(prefix="fntv-deb-dl-") as td:
        rc, out = _run(["apt-get", "download", "%s=%s" % (pkg, blob["version"])], cwd=td)
        if rc == 0:
            for n in os.listdir(td):
                p = os.path.join(td, n)
                if os.path.isfile(p) and sha256_file(p) == want:
                    keep = os.path.join(root, "tools", "vendor-debs")
                    os.makedirs(keep, exist_ok=True)
                    shutil.copy2(p, os.path.join(keep, n))
                    return os.path.join(keep, n)
        raise RuntimeError(
            "找不到固定版本的离线包 %s=%s（sha256 %s）。请准备到 "
            "tools/vendor-debs/ 或 /var/cache/apt/archives/。apt 输出：%s"
            % (pkg, blob["version"], want, out[-200:]))


def component_bundle_digest(comp_id, files):
    h = hashlib.sha256()
    for f in sorted((x for x in files if x["component"] == comp_id), key=lambda x: x["path"]):
        h.update(f["path"].encode("utf-8"))
        h.update(b"\0")
        if f["type"] == "symlink":
            h.update(("link:" + f["target"]).encode("utf-8"))
        else:
            h.update(f["sha256"].encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def build_sbom(manifest, baseline, app_ver):
    """CycloneDX 1.5 JSON（确定性输出：serialNumber 由内容派生）。"""
    manifest_for_hash = dict(manifest)
    manifest_for_hash.pop("manifest_sha256", None)
    content_sha = sha256_bytes(json.dumps(manifest_for_hash, sort_keys=True,
                                          ensure_ascii=False).encode("utf-8"))
    serial = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "fntv-vendor:" + content_sha))
    components = []
    files = manifest["files"]
    for comp in sorted(manifest.get("components", []), key=lambda c: c["id"]):
        cid = comp["id"]
        meta = baseline.get("packages", {}).get(cid) or baseline.get("components", {}).get(cid) or {}
        lic = meta.get("license") or comp.get("license") or "NOASSERTION"
        purl = comp.get("purl") or ("pkg:deb/debian/%s@%s?arch=%s&distro=debian-12"
                                    % (cid, meta.get("version", ""), meta.get("arch", "amd64")))
        entry = {
            "type": comp.get("sbom_type", "library"),
            "bom-ref": purl,
            "name": comp.get("name") or cid,
            "version": meta.get("version") or comp.get("version") or "",
            "purl": purl,
            "licenses": [{"expression": lic}],
            "properties": [
                {"name": "fntv:component-kind", "value": comp.get("kind", "")},
                {"name": "fntv:vendor-bundle-sha256", "value": component_bundle_digest(cid, files)},
                {"name": "fntv:vendor-file-count", "value": str(sum(1 for f in files if f["component"] == cid))},
            ],
        }
        if meta.get("source"):
            entry["properties"].append({"name": "fntv:source-package",
                                        "value": "%s %s" % (meta.get("source"), meta.get("source_version", ""))})
        if meta.get("source_url"):
            entry["properties"].append({"name": "fntv:source-url", "value": meta["source_url"]})
        if meta.get("license_file"):
            entry["properties"].append({"name": "fntv:license-text", "value": meta["license_file"]})
        if meta.get("license_raw"):
            entry["properties"].append({"name": "fntv:debian-license-name", "value": meta["license_raw"]})
        if meta.get("source_url"):
            entry["externalReferences"] = [{"type": "distribution", "url": meta["source_url"]}]
        components.append(entry)
    doc = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": serial,
        "version": 1,
        "metadata": {
            "timestamp": manifest.get("generated_at") or "1970-01-01T00:00:00Z",
            "tools": {"components": [{"type": "application", "name": "fntv-vendor-lock",
                                       "version": "1"}]},
            "component": {
                "type": "application",
                "bom-ref": "pkg:generic/fnos-desktop@%s" % app_ver,
                "name": "fnos-desktop",
                "version": app_ver,
                "purl": "pkg:generic/fnos-desktop@%s" % app_ver,
                "licenses": [{"license": {"id": "MIT"}}],
                "properties": [
                    {"name": "fntv:project-license-scope",
                     "value": "MIT 仅覆盖项目原创源码；随包第三方组件按各自许可证分发，见 THIRD_PARTY_NOTICES.md"},
                    {"name": "fntv:vendor-baseline-sha256", "value": manifest.get("baseline_sha256", "")},
                    {"name": "fntv:vendor-manifest-sha256", "value": manifest.get("manifest_sha256", "")},
                    {"name": "fntv:host-baseline",
                     "value": json.dumps(baseline.get("host", {}), sort_keys=True, ensure_ascii=False)},
                ],
            },
        },
        "components": components,
    }
    return doc


def _write_notice(root, baseline, manifest):
    app_ver = manifest.get("app_version") or app_version(root)
    host = baseline.get("host", {})
    pkgs = baseline.get("packages", {})
    comps = baseline.get("components", {})
    lines = []
    lines.append("# 第三方组件声明（Third-Party Notices）")
    lines.append("")
    lines.append("本文件随老米TV桌面（`fnos-desktop`）安装包一起分发，列出包内随附的第三方")
    lines.append("二进制、库、数据与脚本组件，以及各自版本、许可证、源码来源和许可证全文位置。")
    lines.append("")
    lines.append("## 许可证范围（重要）")
    lines.append("")
    lines.append("- 仓库根目录 `LICENSE` 的 MIT 许可证**只覆盖本项目原创源码与资源**（`app/` 中除")
    lines.append("  `vendor/`、`vendor-licenses/`、`server/voice-assets/` 之外的项目代码、`tools/`、")
    lines.append("  `cmd/`、`plugins/` 等），**不覆盖随包第三方组件**，也不表示整个 FPK 都是 MIT。")
    lines.append("- 随包第三方二进制与数据（Qt6 / QtWebEngine / PyQt6 / Chromium、mpv、FFmpeg、")
    lines.append("  PulseAudio、cage、Xwayland、bubblewrap、ALSA、X11 工具、espeak-ng 等）仍受")
    lines.append("  各自许可证约束（含 LGPL-3.0、GPL-2.0/3.0、BSD、MIT 等），逐一列在下文。")
    lines.append("- 每个 Debian 组件的版权与许可证原文位于 `app/vendor-licenses/debian/<包名>.txt`；")
    lines.append("  Debian 通用许可证全文位于 `app/vendor-licenses/common/`；项目自建组件许可证在")
    lines.append("  `app/vendor-licenses/custom/`。")
    lines.append("- 语音资源（`app/server/voice-assets/`）的许可证声明另见")
    lines.append("  `app/server/voice-assets/THIRD_PARTY_NOTICES.md`，与本文件同时随包。")
    lines.append("")
    lines.append("## 机器可读清单")
    lines.append("")
    lines.append("- 依赖与文件哈希清单：`app/vendor/VENDOR_MANIFEST.json`（每个随包文件的 sha256）")
    lines.append("- SBOM：`app/vendor/SBOM.cdx.json`（CycloneDX 1.5）")
    lines.append("- 固定系统/依赖基线：`tools/vendor_baseline.json`（源码仓，构建时强校验；")
    lines.append("  包内副本 `vendor-baseline.json`，内容与源码仓版本 sha256 一致）")
    lines.append("")
    lines.append("## 固定构建基线")
    lines.append("")
    lines.append("- 宿主系统：%s %s（%s）%s，glibc %s，CPython %s" % (
        host.get("os", ""), host.get("release", ""), host.get("codename", ""),
        "/" + host.get("arch", ""), host.get("libc", ""), host.get("python", "")))
    lines.append("- 随包 Debian 组件共 %d 个二进制包，版本与版权文本 sha256 全部锁定在基线中；" % len(pkgs))
    lines.append("  构建时任一版本、文件哈希或许可证文本不一致即失败。")
    lines.append("- 离线 .deb 来源（不取宿主同名二进制）：")
    for cid, blob in sorted(baseline.get("deb_blobs", {}).items()):
        lines.append("  - `%s` %s（%s），sha256 `%s`" % (
            cid, blob.get("version", ""), blob.get("arch", ""), blob.get("sha256", "")))
    lines.append("")
    lines.append("## 重点随包组件")
    lines.append("")
    lines.append("| 组件 | 版本 | 许可证 | 源码 / 上游 | 说明 |")
    lines.append("|---|---|---|---|---|")
    noted = [
        ("qt6base", "Qt 6 基础库（qt6-base）", ["libqt6core6", "libqt6gui6", "libqt6widgets6",
                                               "libqt6network6", "libqt6dbus6", "libqt6opengl6",
                                               "libqt6sql6", "libqt6printsupport6", "libqt6test6",
                                               "libqt6xml6", "libqt6openglwidgets6"]),
        ("qt6webengine", "QtWebEngine（Chromium）", ["libqt6webenginecore6", "libqt6webenginewidgets6",
                                                     "libqt6webenginequick6", "libqt6webengine6-data"]),
        ("qt6decl", "Qt 6 QML / Quick", ["libqt6qml6", "libqt6quick6", "libqt6quickwidgets6",
                                         "libqt6webchannel6", "libqt6qmlmodels6", "libqt6positioning6"]),
        ("pyqt6", "PyQt6 / PyQt6-WebEngine", ["python3-pyqt6", "python3-pyqt6.qtwebengine",
                                              "python3-pyqt6.qtqml"]),
        ("mpv", "mpv 播放器", ["mpv"]),
        ("ffmpeg", "FFmpeg（Debian 包内二进制）", ["ffmpeg"]),
        ("pulse", "PulseAudio", ["pulseaudio", "libpulse0"]),
        ("cage", "cage（项目自建，带息屏控制 socket）", ["fnos-tv-cage"]),
        ("xwayland", "Xwayland", ["xwayland"]),
        ("bwrap", "bubblewrap", ["bubblewrap"]),
        ("alsa", "ALSA 工具与库", ["alsa-utils", "libasound2"]),
        ("espeak", "espeak-ng（语音兜底）", ["espeak-ng", "espeak-ng-data", "libespeak-ng1"]),
        ("va-shim", "VAAPI 显示入口垫片（项目自建）", ["fnos-tv-va-shim"]),
    ]
    for _key, label, ids in noted:
        for cid in ids:
            m = pkgs.get(cid) or comps.get(cid)
            if not m:
                continue
            src = m.get("source_url") or m.get("source") or ""
            lines.append("| %s | %s | %s | %s | %s |" % (
                label if cid == ids[0] else cid,
                m.get("version", ""), m.get("license", ""), src, m.get("note", "")))
    lines.append("")
    lines.append("## 全部随包 Debian 组件")
    lines.append("")
    lines.append("| 二进制包 | 版本 | 源码包 | 许可证（SPDX） | 许可证原文 |")
    lines.append("|---|---|---|---|---|")
    for cid in sorted(pkgs):
        m = pkgs[cid]
        lines.append("| `%s` | %s | %s %s | %s | `%s` |" % (
            cid, m.get("version", ""), m.get("source", ""), m.get("source_version", ""),
            m.get("license", ""), m.get("license_file", "")))
    lines.append("")
    lines.append("## 项目自建组件")
    lines.append("")
    for cid in sorted(comps):
        m = comps[cid]
        lines.append("- **%s**：版本 %s；许可证 %s；源码：%s；说明：%s；许可证原文 `%s`" % (
            m.get("name", cid), m.get("version", ""), m.get("license", ""),
            m.get("source", ""), m.get("note", ""), m.get("license_file", "")))
        if m.get("binary_provenance"):
            lines.append("  - 二进制来源：%s" % m["binary_provenance"])
    lines.append("")
    lines.append("## 源码获取")
    lines.append("")
    lines.append("- Debian 12 bookworm 组件的精确源码版本见上表及 `tools/vendor_baseline.json`，")
    lines.append("  可从 `https://sources.debian.org/` 或 Debian 源码镜像获取；许可证全文见各包的")
    lines.append("  `app/vendor-licenses/debian/<包名>.txt`。")
    lines.append("- cage 对应的修改版源码随仓库提供：`tools/cage-src/cage-0.1.4/`（MIT），")
    lines.append("  构建脚本 `tools/build_cage.sh`。")
    lines.append("- FFmpeg 与 Xwayland 使用 Debian 12 官方包内的二进制（哈希见基线 `deb_blobs`），")
    lines.append("  不使用 fnOS `trim` 包的 mediasrv 版本（其构建启用了 `--enable-nonfree`，")
    lines.append("  不适合随本 MIT 项目再分发）。")
    lines.append("")
    lines.append("## 说明")
    lines.append("")
    lines.append("- 上述 Debian 二进制均未修改（按原样复制）；许可证文本取自各包随附的")
    lines.append("  `/usr/share/doc/<包名>/copyright` 与 `/usr/share/common-licenses/`。")
    lines.append("- 随包 Python 文件（PyQt6 / websockets）同样来自对应 Debian 包，未修改。")
    lines.append("- 本应用自身以 MIT 发布，不改变第三方组件各自的许可证。")
    lines.append("")
    _write_text(os.path.join(root, NOTICE_REL), "\n".join(lines))


def verify_vendor_tree(app_dir, repo_root=None):
    """独立复核 app/ 目录中的 vendor 清单、哈希、许可证与 SBOM。"""
    root = repo_root or REPO
    vendor = os.path.join(app_dir, "vendor")
    mpath = os.path.join(vendor, "VENDOR_MANIFEST.json")
    if not os.path.isfile(mpath):
        raise RuntimeError("缺少 vendor/VENDOR_MANIFEST.json")
    with open(mpath, encoding="utf-8") as fh:
        manifest = json.load(fh)
    baseline = load_baseline(root)
    baseline_path = os.path.join(root, BASELINE_REL)
    # 0) 清单完整性 / 基线绑定
    mbody = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    if sha256_bytes(json.dumps(mbody, sort_keys=True, ensure_ascii=False).encode("utf-8")) != manifest.get("manifest_sha256"):
        raise RuntimeError("VENDOR_MANIFEST.json 自身摘要不符（manifest_sha256）")
    if manifest.get("baseline_sha256") != sha256_file(baseline_path):
        raise RuntimeError("VENDOR_MANIFEST.json 的 baseline_sha256 与当前基线不一致（需重新 prepare_vendor）")
    if manifest.get("host") != baseline.get("host"):
        raise RuntimeError("构建宿主指纹与固定基线不一致：%r" % (manifest.get("host"),))
    # 1) 文件清单与哈希
    listed = {f["path"]: f for f in manifest["files"]}
    actual = {}
    for dp, _ds, fs in os.walk(vendor):
        for n in fs:
            p = os.path.join(dp, n)
            rel = os.path.relpath(p, vendor)
            if rel in ("VENDOR_MANIFEST.json", "VENDOR_MANIFEST.txt", "SBOM.cdx.json"):
                continue
            if os.path.islink(p):
                actual[rel] = "link:" + os.readlink(p)
            else:
                actual[rel] = sha256_file(p)
    if set(actual) != set(listed):
        missing = sorted(set(listed) - set(actual))[:5]
        extra = sorted(set(actual) - set(listed))[:5]
        raise RuntimeError("vendor 文件与清单不一致：缺 %s 多 %s" % (missing, extra))
    for rel, digest in actual.items():
        rec = listed[rel]
        want = ("link:" + rec["target"]) if rec["type"] == "symlink" else rec["sha256"]
        if digest != want:
            raise RuntimeError("vendor 文件哈希不符: " + rel)
        lockval = (baseline.get("files") or {}).get(rel)
        if lockval != digest:
            raise RuntimeError("vendor 文件与锁定基线不符: " + rel)
    if set((baseline.get("files") or {}).keys()) != set(listed):
        raise RuntimeError("锁定基线的文件集合与 vendor 清单不一致")
    # 2) 组件与许可证
    want_pkgs = set((baseline.get("packages") or {}).keys())
    want_custom = set((baseline.get("components") or {}).keys())
    got_ids = {c["id"] for c in manifest.get("components", [])}
    if want_pkgs | want_custom != got_ids:
        raise RuntimeError("基线组件集合与清单不一致")
    for c in manifest.get("components", []):
        cid = c["id"]
        meta = (baseline.get("packages") or {}).get(cid) or (baseline.get("components") or {}).get(cid) or {}
        if not meta.get("license"):
            raise RuntimeError("组件缺少许可证元数据: " + cid)
        if c.get("license") != meta.get("license"):
            raise RuntimeError("组件许可证与基线不一致: " + cid)
        if meta.get("version") and c.get("version") != meta.get("version"):
            raise RuntimeError("组件版本与基线不一致: " + cid)
    for rel, digest in (baseline.get("license_files") or {}).items():
        p = os.path.join(root, rel)
        if not os.path.isfile(p):
            raise RuntimeError("缺少许可证文本: " + rel)
        if sha256_file(p) != digest:
            raise RuntimeError("许可证文本被改动: " + rel)
    for cid, meta in (baseline.get("packages") or {}).items():
        lf = meta.get("license_file")
        if lf not in (baseline.get("license_files") or {}):
            raise RuntimeError("组件许可证文本未登记: %s" % cid)
        if meta.get("copyright_sha256") != sha256_file(os.path.join(root, lf)):
            raise RuntimeError("组件许可证文本哈希不一致: %s" % cid)
    # 3) SBOM
    spath = os.path.join(vendor, "SBOM.cdx.json")
    if not os.path.isfile(spath):
        raise RuntimeError("缺少 vendor/SBOM.cdx.json")
    with open(spath, encoding="utf-8") as fh:
        sbom = json.load(fh)
    if sbom.get("bomFormat") != "CycloneDX" or sbom.get("specVersion") != "1.5":
        raise RuntimeError("SBOM 格式不是 CycloneDX 1.5")
    sbom_comps = sbom.get("components") or []
    if len(sbom_comps) != len(got_ids):
        raise RuntimeError("SBOM 组件数与清单不一致")
    by_purl = {c.get("purl"): c for c in sbom_comps}
    for c in manifest.get("components", []):
        sc = by_purl.get(c.get("purl"))
        if not sc:
            raise RuntimeError("SBOM 缺少组件: %s" % c.get("id"))
        lic = ((sc.get("licenses") or [{}])[0]).get("expression", "")
        if lic != c.get("license"):
            raise RuntimeError("SBOM 许可证与清单不一致: %s" % c.get("id"))
        if sc.get("version") != c.get("version"):
            raise RuntimeError("SBOM 版本与清单不一致: %s" % c.get("id"))
    # 4) 根声明文件
    notices = os.path.join(root, NOTICE_REL)
    if not os.path.isfile(notices):
        raise RuntimeError("缺少根目录 THIRD_PARTY_NOTICES.md")
    if (baseline.get("notices_sha256") or "") != sha256_file(notices):
        raise RuntimeError("THIRD_PARTY_NOTICES.md 与基线登记不一致（请重新 sync）")
    return True

def main(argv=None):
    ap = argparse.ArgumentParser(description="vendor 供应链基线工具")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="根据最新 vendor 清单刷新基线与许可证")
    s.add_argument("--vendor", default=None)
    v = sub.add_parser("verify", help="复核 app/ 下 vendor 清单 / 许可证 / SBOM")
    v.add_argument("app_dir", nargs="?", default=os.path.join(REPO, "app"))
    args = ap.parse_args(argv)
    try:
        if args.cmd == "sync":
            return sync_baseline(REPO, args.vendor)
        if args.cmd == "verify":
            verify_vendor_tree(os.path.abspath(args.app_dir), REPO)
            log("vendor 清单 / 哈希 / 许可证 / SBOM 复核通过")
            return 0
    except Exception as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
