# VAAPI 显示入口垫片（自建）

`libva-x11.so.2` 与 `libva-wayland.so.2` 是 mpv 动态链接所需的显示入口，
但不再打包任何真实 `libva` / `libva-drm` / 驱动文件：

- 目标机的 `libva.so.2`、`libva-drm.so.2` 和 `dri/*_drv_video.so` 由运行时
  `app/server/vaapi_gpu.py` 从该机 fnOS 自带的 `/usr/trim/lib/mediasrv/lib`
  动态组装（缺失时退回宿主系统 libva）；换 fnOS 版本、换 CPU/GPU 都是
  用目标机自己成套的 libva + 驱动，不会再出现构建机 2.25 与目标机驱动错配。
- 垫片只导出 `vaGetDisplay` / `vaGetDisplayWl`（以及 `vaPutSurface` 空实现），
  实现上调用 `libva-drm.so.2` 的 `vaGetDisplayDRM()`，在
  `FNOS_TV_VA_DRM_NODE` 指定的 render node 上创建 VADisplay。
  它不链接任何 `libva` 内部符号，所以不会因为 libva 升级出现旧
  `libva-x11` 与新版 libva 混用导致 `vaGetDisplay` 段错误的问题。
- `vo=gpu` 使用 dmabuf 导入 VA surface，不使用 `vaPutSurface`。

## 来源与构建

- 源码：`tools/vendor-prebuilt/va_shim.c`（本项目原创，MIT，见同目录 `LICENSE`）
- 构建：`tools/build_va_shim.sh`（Debian 12 bookworm，gcc 12）
  - `libva-x11.so.2`：`-shared -fPIC -O2 -Wl,-soname,libva-x11.so.2`
  - `libva-wayland.so.2`：同上加 `-DVA_SHIM_WAYLAND`
- 产物 sha256：
  - `libva-x11.so.2`：`61dc8e36abaa635232e3099ae163bc23e72187e9e77c56f2595f02ae44d8c2cc`
  - `libva-wayland.so.2`：`a775473c74bbe984e6d6ad354ccde243797b00ff2eedcac86f55bc5e60ed395f`

`tools/prepare_vendor.py` 固定收录这两个文件（组件 `fnos-tv-va-shim`），
并把真实 `libva*`、`libdrm*`、`libgbm.so.1` 排除出 vendor。
