#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""把桌面运行依赖收进 app/vendor，供 run-as=package 的 FPK 离线使用。

不在目标机 apt 安装任何东西：cage/Xwayland、Qt6 + PyQt6 + WebEngine、
mpv/ffmpeg、PulseAudio、输入/显示小工具、X11 Python 依赖（PyQt6 自带）以及
它们不在 fnOS 基础系统保证内的共享库，全部放进应用自己的 vendor 目录。

供应链约束（tools/vendor_baseline.json 锁定，构建时强校验）：
- 宿主固定为 Debian 12 bookworm / amd64 / glibc 2.36 / CPython 3.11；
- 每个随包文件都记录来源路径或固定 .deb / 项目自建组件，并计算 sha256；
- 每个 Debian 组件版本必须与基线一致，文件哈希与基线逐项一致，否则构建失败；
- 产出 VENDOR_MANIFEST.json（全量文件哈希）+ SBOM.cdx.json（CycloneDX 1.5）；
- Xwayland / ffmpeg 不用宿主 /usr/bin 同名文件，而是从锁定 sha256 的 Debian
  官方 .deb 中提取（宿主 ffmpeg 实际是 fnOS trim 的 mediasrv 版本，启用了
  --enable-nonfree，不能随 MIT 项目再分发）。

有意升级依赖时：先 `prepare_vendor.py <dest> --unlocked` 生成清单，再执行
`python3 tools/vendor_lock.py sync --vendor <dest>` 刷新基线与许可证文本，
最后正常构建（不带 --unlocked）确认校验通过。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import vendor_lock as VL  # noqa: E402

# 宿主 GPU 栈：必须由目标机 fnOS 提供，不能从构建机 /usr/lib 随包带走。
# 这些库和内核/显卡/Mesa/驱动版本强绑定；每台机器的 fnOS 版本或 CPU/GPU
# 不同，随包构建机版本就会在目标机缺后端或与驱动 ABI 对不上：
# - libgbm：Mesa 25+ 固定加载 /usr/lib/x86_64-linux-gnu/gbm/dri_gbm.so，
#   新装 fnOS 的 Mesa 22.3.6 没有该文件，导致 EGL/glamor 失败回退 llvmpipe；
# - libdrm*：GPU 用户态接口，跟宿主 libdrm 与内核走；
# - libva*：libva 必须与目标机 fnOS mediasrv 的 libva/libva-drm/驱动同代，
#   由运行时 vaapi_gpu 动态组装（X11/Wayland 入口用无内部 ABI 依赖的垫片）。
# 构建机版本只允许进入 CPU/ABI 稳定的通用库，GPU 栈一律留给宿主。
HOST_GPU_LIBS = {
    "libgbm.so.1",
    "libdrm.so.2", "libdrm_amdgpu.so.1", "libdrm_intel.so.1",
    "libdrm_radeon.so.1", "libdrm_nouveau.so.2",
    "libva.so.2", "libva-drm.so.2", "libva-x11.so.2", "libva-wayland.so.2",
}
SKIP_LIBS = {
    "libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1",
    "libresolv.so.2", "libutil.so.1", "libnsl.so.1", "libanl.so.1",
    "ld-linux-x86-64.so.2", "linux-vdso.so.1",
} | HOST_GPU_LIBS


def _is_host_gpu_lib(name):
    """匹配宿主 GPU 栈 soname（含 libdrm_*.so / libva-*.so 变体）。"""
    return (name in HOST_GPU_LIBS
            or name.startswith(("libdrm.so.", "libdrm_"))
            or name.startswith(("libva.so.", "libva-")))
# 走宿主普通路径收集的可执行文件（ffmpeg/ffprobe 与 Xwayland 单独从锁定 deb 提取）
BINARIES = [
    "cage", "mpv", "xdotool", "xrandr", "xset",
    "xprop", "xwininfo", "xdpyinfo", "amixer", "aplay", "arecord",
    "unclutter", "espeak-ng", "bwrap", "pactl",
]
PULSE_WRAPPER = r'''#!/bin/sh
V="${FNOS_TV_VENDOR:-$(cd "$(dirname "$0")/.." && pwd)}"
export LD_LIBRARY_PATH="$V/lib:${LD_LIBRARY_PATH:-}"
exec "$V/libexec/pulseaudio" --dl-search-path="$V/pulse/modules" -n -F "$V/pulse/default.pa" "$@"
'''

# 这些组件的 .deb 成员由 prepare 从锁定的 deb 中直接提取
DEB_BINARY_MEMBERS = {
    "ffmpeg": (("usr/bin/ffmpeg", "bin/ffmpeg", 0o755),
               ("usr/bin/ffprobe", "bin/ffprobe", 0o755)),
    "xwayland": (("usr/bin/Xwayland", "bin/Xwayland", 0o755),),
}


def log(msg):
    print("   [vendor] " + msg, flush=True)


def _run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True)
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


class Provenance:
    """记录每个随包文件的来源、所属组件，并做基线/哈希校验。"""

    def __init__(self, dest, baseline, unlocked=False):
        self.dest = dest
        self.baseline = baseline
        self.unlocked = unlocked
        self.records = {}
        self.components = {}
        self.package_meta = {}
        self.deb_blobs_used = {}
        self._dpkg_path_index = None
        self._meta_cache = {}
        self._deb_cache = {}

    # ---------- dpkg 元数据
    def _path_index(self):
        if self._dpkg_path_index is not None:
            return self._dpkg_path_index
        idx = {}
        info = "/var/lib/dpkg/info"
        if os.path.isdir(info):
            for fn in os.listdir(info):
                if not fn.endswith(".list"):
                    continue
                pkg = fn[:-5].split(":")[0]
                try:
                    with open(os.path.join(info, fn), encoding="utf-8",
                              errors="replace") as fh:
                        for line in fh:
                            p = line.strip()
                            if p:
                                idx.setdefault(p, set()).add(pkg)
                except OSError:
                    pass
        self._dpkg_path_index = idx
        return idx

    def pkg_for_path(self, src_path):
        idx = self._path_index()
        base = os.path.abspath(src_path)
        real = os.path.realpath(src_path)
        cands = [base, real]
        # fnOS 的 usrmerge 是复制而非 /lib symlink：dpkg 只登记 /lib/... 时
        # 同内容的 /usr/lib/... 查不到归属，这里补上双向等价路径。
        for p in (base, real):
            for a, b in (("/usr/lib/", "/lib/"), ("/lib/", "/usr/lib/"),
                         ("/usr/bin/", "/bin/"), ("/bin/", "/usr/bin/"),
                         ("/usr/sbin/", "/sbin/"), ("/sbin/", "/usr/sbin/")):
                if p.startswith(a):
                    cands.append(b + p[len(a):])
        seen = set()
        for c in cands:
            if c in seen:
                continue
            seen.add(c)
            if c in idx:
                return sorted(idx[c])[0]
        for c in cands:
            rc, out = _run(["dpkg-query", "-S", c])
            if rc == 0 and ":" in out:
                return out.split(":", 1)[0].strip().split(",")[0].split(":")[0]
        raise RuntimeError("无法确定随包文件所属 Debian 包：%s" % src_path)

    def meta_for_pkg(self, pkg):
        if pkg not in self._meta_cache:
            self._meta_cache[pkg] = VL.dpkg_meta(pkg)
        return self._meta_cache[pkg]

    def component_for_path(self, src_path, explicit=None):
        if explicit:
            return explicit
        real = os.path.realpath(src_path)
        for ov in self.baseline.get("source_overrides", []):
            pref = ov["prefix"]
            if src_path.startswith(pref) or real.startswith(pref):
                return ov["component"]
        return self.pkg_for_path(src_path)

    # ---------- 记录
    def record_copy(self, dest_path, src_path, explicit_component=None,
                    source_label=None):
        rel = os.path.relpath(dest_path, self.dest)
        comp = self.component_for_path(src_path, explicit_component)
        if comp in self.baseline.get("components", {}) or comp in self.baseline.get("deb_blobs", {}):
            kind = "custom" if comp in self.baseline.get("components", {}) else "deb-blob"
            if comp not in self.components:
                self.components[comp] = {"id": comp, "kind": kind}
        else:
            meta = self.meta_for_pkg(comp)
            self.package_meta[comp] = meta
            if comp not in self.components:
                self.components[comp] = {"id": comp, "kind": "deb"}
        self.records[rel] = {
            "path": rel, "type": "file",
            "sha256": VL.sha256_file(dest_path),
            "size": os.path.getsize(dest_path),
            "component": comp,
            "source": source_label or src_path,
        }
        return comp

    def record_generated(self, dest_path, component, source_label):
        rel = os.path.relpath(dest_path, self.dest)
        self.components.setdefault(component, {"id": component, "kind": "deb"})
        self.package_meta[component] = self.meta_for_pkg(component)
        self.records[rel] = {
            "path": rel, "type": "file",
            "sha256": VL.sha256_file(dest_path),
            "size": os.path.getsize(dest_path),
            "component": component,
            "source": source_label,
        }

    def record_tree(self, src, dst):
        for dp, ds, fs in os.walk(src):
            ds[:] = [d for d in ds if d != "__pycache__"]
            rel_dir = os.path.relpath(dp, src)
            for f in fs:
                if f.endswith(".pyc") and "__pycache__" not in rel_dir:
                    continue
                s = os.path.join(dp, f)
                d = os.path.join(dst, rel_dir, f) if rel_dir != "." else os.path.join(dst, f)
                if not os.path.lexists(d):
                    continue  # copytree 跳过的悬空链接等
                self.record_copy(d, s)
            # 某些树里可能有符号链接文件（os.walk 把它们列在 fs 中）
        # 若 copytree 引入了空目录之外的东西，不记录；文件会由 os.walk 列全。

    def record_symlink(self, dest_path, target_rel, component=None):
        rel = os.path.relpath(dest_path, self.dest)
        if component is None:
            # 目标实文件已在 records 中
            trel = os.path.normpath(os.path.join(os.path.dirname(rel), target_rel))
            component = (self.records.get(trel) or {}).get("component") or "unknown"
        self.records[rel] = {
            "path": rel, "type": "symlink", "target": target_rel,
            "component": component, "source": "symlink",
        }

    # ---------- 固定 .deb 提取
    def deb_path(self, comp_id):
        if comp_id in self._deb_cache:
            return self._deb_cache[comp_id]
        blob = self.baseline.get("deb_blobs", {}).get(comp_id)
        if not blob:
            raise RuntimeError("基线未锁定的 deb 组件：%s" % comp_id)
        p = VL._locate_deb(blob, REPO)
        self._deb_cache[comp_id] = p
        self.deb_blobs_used[comp_id] = {
            "package": blob["package"], "version": blob["version"],
            "arch": blob.get("arch", "amd64"), "sha256": blob["sha256"],
        }
        return p

    def extract_deb_binary(self, comp_id):
        deb = self.deb_path(comp_id)
        tmp = tempfile.mkdtemp(prefix="fntv-deb-%s-" % comp_id)
        try:
            rc, out = _run(["dpkg-deb", "-x", deb, tmp])
            if rc != 0:
                raise RuntimeError("解包 %s 失败：%s" % (deb, out[-300:]))
            blob = self.baseline["deb_blobs"][comp_id]
            for member, rel_dst, mode in DEB_BINARY_MEMBERS[comp_id]:
                src = os.path.join(tmp, member)
                if not os.path.isfile(src):
                    raise RuntimeError("%s 缺少成员 %s" % (deb, member))
                dst = os.path.join(self.dest, rel_dst)
                _copy_file(src, dst, mode=mode)
                self.record_copy(dst, src, explicit_component=comp_id,
                                 source_label="deb:%s:%s" % (blob["sha256"][:16], member))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------- 最终清单与校验
    def _file_fingerprint(self):
        out = {}
        for dp, _ds, fs in os.walk(self.dest):
            for n in fs:
                p = os.path.join(dp, n)
                rel = os.path.relpath(p, self.dest)
                if rel in ("VENDOR_MANIFEST.json", "VENDOR_MANIFEST.txt",
                           "SBOM.cdx.json"):
                    continue
                if os.path.islink(p):
                    out[rel] = "link:" + os.readlink(p)
                else:
                    out[rel] = VL.sha256_file(p)
        return out

    def finalize(self):
        fingerprint = self._file_fingerprint()
        # 所有普通文件必须已被记录（来源明确）；符号链接补齐记录
        for rel, val in fingerprint.items():
            if val.startswith("link:"):
                if rel not in self.records:
                    target = os.readlink(os.path.join(self.dest, rel))
                    trel = os.path.normpath(os.path.join(os.path.dirname(rel), target))
                    comp = (self.records.get(trel) or {}).get("component")
                    if not comp:
                        raise RuntimeError("符号链接目标未记录: %s -> %s" % (rel, target))
                    self.records[rel] = {"path": rel, "type": "symlink",
                                         "target": target, "component": comp,
                                         "source": "symlink"}
            elif rel not in self.records:
                raise RuntimeError("随包文件缺少来源记录: " + rel)
        files = [self.records[k] for k in sorted(self.records)]
        files = [f for f in files if f["path"] in fingerprint]
        # 对最终内容重新取哈希（防止 copy 后被就地修改）
        for f in files:
            if f["type"] == "file":
                f["sha256"] = VL.sha256_file(os.path.join(self.dest, f["path"]))
                f["size"] = os.path.getsize(os.path.join(self.dest, f["path"]))

        # 双份校验：路径->哈希 严格等于基线
        if not self.unlocked:
            want_host = self.baseline.get("host") or {}
            got_host = VL.host_fingerprint()
            if want_host != got_host:
                diff = {k: (want_host.get(k), got_host.get(k)) for k in set(want_host) | set(got_host)
                        if want_host.get(k) != got_host.get(k)}
                raise RuntimeError("构建宿主不在固定基线内（%r）；仅允许 Debian 12 bookworm amd64" % diff)
            lock_files = self.baseline.get("files") or {}
            if not lock_files:
                raise RuntimeError("基线尚未锁定文件哈希；请先 --unlocked + vendor_lock.py sync")
            if fingerprint != lock_files:
                only_now = sorted(set(fingerprint) - set(lock_files))[:8]
                only_lock = sorted(set(lock_files) - set(fingerprint))[:8]
                diff = [r for r in sorted(set(fingerprint) & set(lock_files))
                        if fingerprint[r] != lock_files[r]][:8]
                raise RuntimeError(
                    "随包文件与锁定基线不一致（新增 %s；缺失 %s；变更 %s）。"
                    "升级依赖请走 --unlocked + tools/vendor_lock.py sync 流程。"
                    % (only_now, only_lock, diff))
            # 组件版本校验
            for cid, meta in sorted(self.package_meta.items()):
                base = (self.baseline.get("packages") or {}).get(cid)
                if not base:
                    raise RuntimeError("组件未登记在基线：%s（请 sync）" % cid)
                for key in ("version", "arch", "source", "source_version"):
                    if base.get(key) != meta.get(key):
                        raise RuntimeError(
                            "组件 %s 的 %s 与基线不一致：构建机=%r 基线=%r"
                            % (cid, key, meta.get(key), base.get(key)))
            known = set(self.baseline.get("packages") or {}) | set(self.baseline.get("components") or {})
            used = set(self.components)
            if known != used:
                raise RuntimeError("基线组件集合与本次打包不一致：仅基线 %s；仅本次 %s"
                                   % (sorted(known - used)[:8], sorted(used - known)[:8]))
            # 许可证文本完整性
            for rel, digest in (self.baseline.get("license_files") or {}).items():
                p = os.path.join(REPO, rel)
                if not os.path.isfile(p):
                    raise RuntimeError("缺少许可证文本：" + rel)
                if VL.sha256_file(p) != digest:
                    raise RuntimeError("许可证文本与基线不一致：" + rel)

        app_ver = VL.app_version(REPO)
        components = []
        for cid in sorted(self.components):
            c = self.components[cid]
            base = (self.baseline.get("packages") or {}).get(cid) or \
                   (self.baseline.get("components") or {}).get(cid) or {}
            meta = dict(base)
            if cid in self.package_meta:
                meta.update({k: self.package_meta[cid][k] for k in
                             ("name", "version", "arch", "source", "source_version")})
            components.append({
                "id": cid, "kind": c["kind"],
                "name": cid,
                "version": meta.get("version", ""),
                "license": meta.get("license", ""),
                "purl": ("pkg:deb/debian/%s@%s?arch=%s&distro=debian-12"
                         % (cid, meta.get("version", ""), meta.get("arch", "amd64")))
                        if c["kind"] in ("deb", "deb-blob") else
                        ("pkg:generic/%s@%s" % (cid, meta.get("version", ""))),
            })

        # 可复现构建：build_fpk.sh 会导出 SOURCE_DATE_EPOCH；显式指定时用它作为
        # 所有生成元数据的时间戳，保证同一源码树重复构建得到相同 manifest/SBOM。
        sde = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
        if sde:
            try:
                epoch = int(sde)
            except ValueError:
                raise RuntimeError("SOURCE_DATE_EPOCH 不是整数: %r" % sde)
            if epoch < 0:
                raise RuntimeError("SOURCE_DATE_EPOCH 不能为负数")
            generated_at = datetime.datetime.fromtimestamp(
                epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            generated_at = datetime.datetime.now(
                datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        baseline_sha = VL.sha256_file(os.path.join(REPO, VL.BASELINE_REL))
        manifest = {
            "schema": 1,
            "app": "fnos-desktop",
            "app_version": app_ver,
            "generated_at": generated_at,
            "baseline": VL.BASELINE_REL,
            "baseline_sha256": baseline_sha,
            "host": VL.host_fingerprint(),
            "deb_blobs": self.deb_blobs_used,
            "summary": {
                "files": len(files),
                "regular_files": sum(1 for f in files if f["type"] == "file"),
                "symlinks": sum(1 for f in files if f["type"] == "symlink"),
                "bytes": sum(f.get("size", 0) for f in files),
                "components": len(components),
            },
            "components": components,
            "files": files,
        }
        manifest["manifest_sha256"] = VL.sha256_bytes(
            json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        VL.dump_json(os.path.join(self.dest, "VENDOR_MANIFEST.json"), manifest)

        # SBOM 由基线元数据 + 实际文件哈希确定性生成
        sbom = VL.build_sbom(manifest, self.baseline, app_ver)
        VL.dump_json(os.path.join(self.dest, "SBOM.cdx.json"), sbom)

        # 兼容旧排障脚本的文本摘要
        with open(os.path.join(self.dest, "VENDOR_MANIFEST.txt"), "w", encoding="utf-8") as fh:
            fh.write("# 由 tools/prepare_vendor.py 生成；详细哈希见 VENDOR_MANIFEST.json\n")
            fh.write("baseline_sha256: %s\n" % baseline_sha)
            fh.write("manifest_sha256: %s\n" % manifest["manifest_sha256"])
            fh.write("bins: " + ",".join(sorted(
                os.path.basename(f["path"]) for f in files
                if f["path"].startswith("bin/"))) + "\n")
            fh.write("regular_files: %d\n" % manifest["summary"]["regular_files"])
            fh.write("symlinks: %d\n" % manifest["summary"]["symlinks"])
            fh.write("components: %d\n" % manifest["summary"]["components"])
        log("清单/SBOM 已生成：%d 个文件（%d 常规 + %d 链接），%d 个组件"
            % (manifest["summary"]["files"], manifest["summary"]["regular_files"],
               manifest["summary"]["symlinks"], manifest["summary"]["components"]))
        return manifest


class LibCollector:
    def __init__(self, libdir, prov):
        self.libdir = libdir
        self.prov = prov
        self.baseline = prov.baseline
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
            # 受控重定向：fnOS trim 包替换了同名系统库（libstdc++/libzmq），
            # 这里优先固定到 Debian 包自带版本，许可证/来源可追溯到 Debian 包。
            redirects = self.baseline.get("lib_redirects") or {}
            for cand in (name, os.path.basename(src)):
                tgt = redirects.get(cand)
                if tgt and os.path.exists(tgt):
                    src = tgt
                    break
            base = os.path.basename(src)
            if _is_host_gpu_lib(name) or _is_host_gpu_lib(base):
                continue
            if base in SKIP_LIBS or name in SKIP_LIBS:
                continue
            real = os.path.realpath(src)
            real_base = os.path.basename(real)
            dst_real = os.path.join(self.libdir, real_base)
            if real_base not in self.seen_real:
                _copy_file(real, dst_real)
                self.prov.record_copy(dst_real, real)
                self.seen_real.add(real_base)
            for link_name in (base, name):
                if not link_name or _is_host_gpu_lib(link_name) or link_name in SKIP_LIBS:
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

    def pin(self, src, component, link_name=None):
        """强制某个 soname 指向指定实文件（覆盖先扫到的旧版本）。

        现在只用于两个自建 VA 显示入口垫片（libva-x11 / libva-wayland）：
        真实 libva/libva-drm 已由运行时按目标机 fnOS 动态组装，不再把
        构建机版本固定进包内；这里把垫片安装到 vendor/lib 供 mpv 链接。
        """
        if not src or not os.path.exists(src):
            return False
        real = os.path.realpath(src)
        real_base = os.path.basename(real)
        dst_real = os.path.join(self.libdir, real_base)
        link_name = link_name or os.path.basename(src)
        if real_base == link_name:
            if os.path.lexists(dst_real) and os.path.islink(dst_real):
                os.unlink(dst_real)
            if real_base not in self.seen_real:
                _copy_file(real, dst_real)
                self.prov.record_copy(dst_real, src, explicit_component=component)
                self.seen_real.add(real_base)
            self.seen_names.add(link_name)
            return True
        if real_base not in self.seen_real:
            _copy_file(real, dst_real)
            self.prov.record_copy(dst_real, src, explicit_component=component)
            self.seen_real.add(real_base)
        link_path = os.path.join(self.libdir, link_name)
        try:
            if os.path.lexists(link_path):
                os.unlink(link_path)
            os.symlink(real_base, link_path)
            self.seen_names.add(link_name)
        except OSError:
            return False
        return True


def _check_host(baseline, unlocked):
    if unlocked:
        return
    want = baseline.get("host") or {}
    got = VL.host_fingerprint()
    diffs = []
    for key in ("os", "release", "codename", "arch", "libc", "python"):
        if want.get(key) and want.get(key) != got.get(key):
            diffs.append("%s: 构建机=%r 基线=%r" % (key, got.get(key), want.get(key)))
    if diffs:
        raise RuntimeError("构建宿主不在固定系统基线内：" + "；".join(diffs) +
                           "（升级基线请走 vendor_lock.py sync）")


def prepare(dest, unlocked=False):
    dest = os.path.abspath(dest)
    baseline = VL.load_baseline(REPO)
    _check_host(baseline, unlocked)
    if os.path.exists(dest):
        shutil.rmtree(dest)
    for sub in ("bin", "lib", "libexec", "python", "qt6/plugins", "qt6/libexec",
                "qt6/resources", "qt6/locales", "pulse/modules",
                "pulse/share", "share"):
        os.makedirs(os.path.join(dest, sub), exist_ok=True)
    prov = Provenance(dest, baseline, unlocked=unlocked)
    collector = LibCollector(os.path.join(dest, "lib"), prov)

    # 1) PyQt6（纯 Python + pyuic；含 WebEngine 绑定）
    py_src = "/usr/lib/python3/dist-packages/PyQt6"
    if not os.path.isdir(py_src):
        raise RuntimeError("未安装 python3-pyqt6：找不到 " + py_src)
    py_dst = os.path.join(dest, "python", "PyQt6")
    _copy_tree(py_src, py_dst)
    prov.record_tree(py_src, py_dst)
    ws_src = "/usr/lib/python3/dist-packages/websockets"
    if not os.path.isdir(ws_src):
        raise RuntimeError("未安装 python3-websockets：找不到 " + ws_src)
    ws_dst = os.path.join(dest, "python", "websockets")
    _copy_tree(ws_src, ws_dst)
    prov.record_tree(ws_src, ws_dst)
    log("PyQt6 / websockets 已打包")
    for root, _dirs, files in os.walk(os.path.join(dest, "python")):
        for f in files:
            if f.endswith(".so"):
                collector.add_binary(os.path.join(root, f))

    # 2) Qt6 插件 / WebEngine 进程 / 资源 / locale
    plugins_src = "/usr/lib/x86_64-linux-gnu/qt6/plugins"
    plugins_dst = os.path.join(dest, "qt6", "plugins")
    _copy_tree(plugins_src, plugins_dst)
    prov.record_tree(plugins_src, plugins_dst)
    for root, _dirs, files in os.walk(plugins_dst):
        for f in files:
            if f.endswith(".so"):
                collector.add_binary(os.path.join(root, f))
    qwp = "/usr/lib/qt6/libexec/QtWebEngineProcess"
    if not os.path.isfile(qwp):
        raise RuntimeError("缺少 QtWebEngineProcess: " + qwp)
    qwp_dst = os.path.join(dest, "qt6", "libexec", "QtWebEngineProcess")
    _copy_file(qwp, qwp_dst, mode=0o755)
    prov.record_copy(qwp_dst, qwp)
    collector.add_binary(qwp)
    resources = "/usr/share/qt6/resources"
    if os.path.isdir(resources):
        for name in sorted(os.listdir(resources)):
            src = os.path.join(resources, name)
            if os.path.isfile(src):
                dst = os.path.join(dest, "qt6", "resources", name)
                _copy_file(src, dst)
                prov.record_copy(dst, src)
    locale_src = "/usr/share/qt6/translations/qtwebengine_locales"
    locale_dst = os.path.join(dest, "qt6", "locales", "qtwebengine_locales")
    if os.path.isdir(locale_src):
        _copy_tree(locale_src, locale_dst)
        prov.record_tree(locale_src, locale_dst)
    log("Qt6 插件 / WebEngine 资源已打包")

    # 3) 可执行文件（ffmpeg/ffprobe/Xwayland 走锁定 deb，不取宿主同名文件）
    custom_cage = os.path.join(HERE, "cage", "cage")
    for name in BINARIES:
        src = shutil.which(name) or ("/usr/bin/" + name if os.path.isfile("/usr/bin/" + name) else "")
        if name == "cage" and os.path.isfile(custom_cage):
            src = custom_cage
            log("cage 使用随包自建版本（带 FPK 息屏控制 socket）：%s" % src)
        if not src or not os.path.isfile(src):
            raise RuntimeError("缺少必需的随包可执行文件：%s" % name)
        dst = os.path.join(dest, "bin", name)
        _copy_file(src, dst, mode=0o755)
        prov.record_copy(dst, src,
                         explicit_component="fnos-tv-cage" if name == "cage" else None)
        collector.add_binary(src)
    # 固定版本 Debian ffmpeg/ffprobe 与 Xwayland
    for comp_id in ("ffmpeg", "xwayland"):
        prov.extract_deb_binary(comp_id)
        for _member, rel_dst, _mode in DEB_BINARY_MEMBERS[comp_id]:
            collector.add_binary(os.path.join(dest, rel_dst))

    # PulseAudio：二进制放 libexec，用 wrapper 把模块搜索路径指到 vendor
    pulse_src = "/usr/bin/pulseaudio"
    if not os.path.isfile(pulse_src):
        raise RuntimeError("缺少 /usr/bin/pulseaudio")
    pulse_dst = os.path.join(dest, "libexec", "pulseaudio")
    _copy_file(pulse_src, pulse_dst, mode=0o755)
    prov.record_copy(pulse_dst, pulse_src)
    collector.add_binary(pulse_src)
    wrap = os.path.join(dest, "bin", "pulseaudio")
    with open(wrap, "w", encoding="utf-8") as fh:
        fh.write(PULSE_WRAPPER)
    os.chmod(wrap, 0o755)
    prov.record_generated(wrap, "pulseaudio", "generated:tools/prepare_vendor.py:PULSE_WRAPPER")
    for src, rel in (("/etc/pulse", "pulse"),
                     ("/usr/share/pulseaudio/alsa-mixer",
                      "pulse/share/alsa-mixer")):
        if os.path.isdir(src):
            dst = os.path.join(dest, rel)
            _copy_tree(src, dst)
            prov.record_tree(src, dst)
    # 去掉对宿主 /etc/pulse/*.d 的 include，避免干净机器上目录不存在时报错
    dpa = os.path.join(dest, "pulse", "default.pa")
    if os.path.isfile(dpa):
        lines = []
        with open(dpa, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if ".include /etc/pulse/" in line:
                    continue
                lines.append(line)
        with open(dpa, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
    for mod_dir in ("/usr/lib/x86_64-linux-gnu/pulseaudio",
                    "/usr/lib/pulse-16.1+dfsg1/modules"):
        if not os.path.isdir(mod_dir):
            continue
        for f in sorted(os.listdir(mod_dir)):
            src = os.path.join(mod_dir, f)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(dest, "pulse", "modules", f)
            _copy_file(src, dst, mode=0o755 if f.endswith(".so") else None)
            prov.record_copy(dst, src)
            if f.endswith(".so"):
                collector.add_binary(src)

    # espeak 数据（离线 TTS 兜底）
    for src, rel in (("/usr/lib/x86_64-linux-gnu/espeak-ng-data", "share/espeak-ng-data"),
                     ("/usr/share/espeak-ng-data", "share/espeak-ng-data")):
        if os.path.isdir(src):
            dst = os.path.join(dest, rel)
            _copy_tree(src, dst)
            prov.record_tree(src, dst)
            break

    # VAAPI 显示入口垫片：只提供 vaGetDisplay/vaGetDisplayWl，内部通过
    # libva-drm 的 vaGetDisplayDRM 在所选 render node 上创建 VADisplay。
    # 不链任何 libva 内部 ABI，因此目标机升级 fnOS / 换 libva 版本后仍可
    # 使用本机 mediasrv 同代的 libva + 驱动；真实 libva/libva-drm 在运行时
    # 由 vaapi_gpu 建私有符号链接目录注入，不再固定打包某一台构建机的 2.25。
    prebuilt_dir = os.path.join(REPO, "tools", "vendor-prebuilt")
    for name in ("libva-x11.so.2", "libva-wayland.so.2"):
        src = os.path.join(prebuilt_dir, name)
        if not os.path.isfile(src):
            raise RuntimeError("缺少 VAAPI 显示垫片：%s（运行 tools/build_va_shim.sh）" % src)
        if collector.pin(src, "fnos-tv-va-shim", link_name=name):
            log("固定 %s -> 自建 VA 显示垫片" % name)
        else:
            raise RuntimeError("固定 VAAPI 显示垫片失败：%s" % src)

    manifest = prov.finalize()
    total = sum(os.path.getsize(os.path.join(dp, f))
                for dp, _d, fs in os.walk(dest) for f in fs
                if os.path.isfile(os.path.join(dp, f)) and not os.path.islink(os.path.join(dp, f)))
    log("完成：%s（约 %.1f MB，%d 个常规文件，%d 个组件）"
        % (dest, total / 1048576.0, manifest["summary"]["regular_files"],
           manifest["summary"]["components"]))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description="打包 app/vendor 运行时依赖")
    ap.add_argument("dest", nargs="?", default=os.path.join(REPO, "app", "vendor"))
    ap.add_argument("--unlocked", action="store_true",
                    help="记录模式：暂不校验基线/哈希（仅配合 vendor_lock.py sync 使用）")
    args = ap.parse_args(argv[1:])
    try:
        return prepare(args.dest, unlocked=args.unlocked)
    except Exception as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
