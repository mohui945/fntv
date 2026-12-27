/*
 * fnos-tv VA display shim
 *
 * mpv is linked against libva-x11.so.2 / libva-wayland.so.2 for their
 * vaGetDisplay* entry points, but on fnOS the VAAPI stack used by the app is
 * the coherent libva + driver pair shipped by the target host's mediasrv
 * (its libva version can change with fnOS upgrades).  A real libva-x11 built
 * for one libva version mixes with another version and can segfault inside
 * vaGetDisplay, so this shim deliberately has no libva internal dependencies:
 * it creates the VA display from the selected DRM render node via
 * libva-drm's vaGetDisplayDRM().  libva and libva-drm always come from the
 * same host bundle, so their ABI is always matched on every machine/CPU.
 *
 * MIT License.  Copyright (c) 2026 fnos-tv contributors.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>

typedef void *VADisplay;
typedef int VAStatus;
typedef VADisplay (*vaGetDisplayDRMFn)(int);

static int va_open_render_node(void)
{
    const char *node = getenv("FNOS_TV_VA_DRM_NODE");
    if (!node || !*node)
        node = "/dev/dri/renderD128";
    return open(node, O_RDWR | O_CLOEXEC);
}

static VADisplay va_get_drm_display(void)
{
    vaGetDisplayDRMFn fn = (vaGetDisplayDRMFn)dlsym(RTLD_DEFAULT, "vaGetDisplayDRM");
    if (!fn) {
        void *h = dlopen("libva-drm.so.2", RTLD_NOW | RTLD_GLOBAL);
        if (h)
            fn = (vaGetDisplayDRMFn)dlsym(h, "vaGetDisplayDRM");
    }
    if (!fn)
        return NULL;
    int fd = va_open_render_node();
    if (fd < 0)
        return NULL;
    VADisplay dpy = fn(fd);
    if (!dpy)
        close(fd);
    return dpy;
}

__attribute__((visibility("default")))
VADisplay vaGetDisplay(void *native_dpy)
{
    (void)native_dpy;
    return va_get_drm_display();
}

#ifdef VA_SHIM_WAYLAND
__attribute__((visibility("default")))
VADisplay vaGetDisplayWl(void *wl_display)
{
    (void)wl_display;
    return va_get_drm_display();
}
#else
__attribute__((visibility("default")))
VAStatus vaPutSurface(VADisplay dpy, unsigned int surface, unsigned long draw,
                      short srcx, short srcy, unsigned short srcw, unsigned short srch,
                      short destx, short desty, unsigned short destw, unsigned short desth,
                      void *cliprects, unsigned int number_cliprects, unsigned int flags)
{
    (void)dpy; (void)surface; (void)draw; (void)srcx; (void)srcy; (void)srcw; (void)srch;
    (void)destx; (void)desty; (void)destw; (void)desth; (void)cliprects;
    (void)number_cliprects; (void)flags;
    /* vo=gpu consumes dmabuf exports; vo=vaapi is not supported by this shim. */
    return 0x00000001; /* VA_STATUS_ERROR_UNKNOWN */
}
#endif
