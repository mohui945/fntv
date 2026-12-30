#!/bin/sh
# 重新构建 fnos-tv VA 显示垫片（libva-x11.so.2 / libva-wayland.so.2）。
# 产物随 tools/vendor-prebuilt 锁定，只在有意修改 va_shim.c 后运行。
set -eu
cd "$(dirname "$0")/vendor-prebuilt"
CC="${CC:-gcc}"
COMMON="-shared -fPIC -O2 -Wall -Wextra -Wl,--build-id=none -fno-ident"
$CC $COMMON -Wl,-soname,libva-x11.so.2 -o libva-x11.so.2 va_shim.c -ldl
$CC $COMMON -DVA_SHIM_WAYLAND -Wl,-soname,libva-wayland.so.2 -o libva-wayland.so.2 va_shim.c -ldl
sha256sum libva-x11.so.2 libva-wayland.so.2
