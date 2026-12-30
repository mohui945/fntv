/* fnos-voice-overlay: tiny Wayland ARGB overlay client for the TV voice capsule.
 * Reads frames from stdin: struct { uint32 magic, w, h, len; } + BGRA pixels
 * (Qt Format_ARGB32_Premultiplied, little-endian ARGB8888).
 * cage recognizes app_id "fnos-voice-overlay": bottom-centered, no focus steal.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <wayland-client.h>

#include "xdg-shell-client-protocol.h"

#ifndef SYS_memfd_create
#define SYS_memfd_create 319
#endif
#define MAGIC 0x4f564e46u /* "FNVO" */
#define NBUF 2

static struct wl_display *display;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct xdg_wm_base *wm_base;

static struct wl_surface *surface;
static struct xdg_surface *xdg_surface;
static struct xdg_toplevel *toplevel;
static int configured;
static uint32_t cur_w, cur_h;

struct fb {
    struct wl_buffer *buffer;
    uint8_t *data;
    size_t size;
    int busy;
};
static struct fb fbs[NBUF];

static void
fb_release(void *data, struct wl_buffer *buffer)
{
    (void)buffer;
    struct fb *fb = data;
    fb->busy = 0;
}

static const struct wl_buffer_listener fb_listener = { .release = fb_release };

static void
wm_ping(void *data, struct xdg_wm_base *base, uint32_t serial)
{
    (void)data;
    xdg_wm_base_pong(base, serial);
}
static const struct xdg_wm_base_listener wm_listener = { .ping = wm_ping };

static void
xs_configure(void *data, struct xdg_surface *xs, uint32_t serial)
{
    (void)data;
    xdg_surface_ack_configure(xs, serial);
    configured = 1;
}
static const struct xdg_surface_listener xs_listener = { .configure = xs_configure };

static void
tl_configure(void *data, struct xdg_toplevel *tl, int32_t w, int32_t h,
             struct wl_array *states)
{
    (void)data; (void)tl; (void)w; (void)h; (void)states;
}
static void
tl_close(void *data, struct xdg_toplevel *tl)
{
    (void)data; (void)tl;
    exit(0);
}
static void
tl_bounds(void *data, struct xdg_toplevel *tl, int32_t w, int32_t h)
{
    (void)data; (void)tl; (void)w; (void)h;
}
static void
tl_caps(void *data, struct xdg_toplevel *tl, struct wl_array *caps)
{
    (void)data; (void)tl; (void)caps;
}
static const struct xdg_toplevel_listener tl_listener = {
    .configure = tl_configure,
    .close = tl_close,
    .configure_bounds = tl_bounds,
    .wm_capabilities = tl_caps,
};

static void
reg_global(void *data, struct wl_registry *reg, uint32_t name,
           const char *iface, uint32_t version)
{
    (void)data;
    if (strcmp(iface, wl_compositor_interface.name) == 0) {
        compositor = wl_registry_bind(reg, name, &wl_compositor_interface, version < 4 ? version : 4);
    } else if (strcmp(iface, wl_shm_interface.name) == 0) {
        shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
    } else if (strcmp(iface, xdg_wm_base_interface.name) == 0) {
        wm_base = wl_registry_bind(reg, name, &xdg_wm_base_interface, 1);
        xdg_wm_base_add_listener(wm_base, &wm_listener, NULL);
    }
}
static void
reg_remove(void *data, struct wl_registry *reg, uint32_t name)
{
    (void)data; (void)reg; (void)name;
}
static const struct wl_registry_listener reg_listener = {
    .global = reg_global, .global_remove = reg_remove,
};

static int
read_full(int fd, void *buf, size_t n)
{
    uint8_t *p = buf;
    while (n > 0) {
        ssize_t r = read(fd, p, n);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (r == 0) return -1;
        p += r; n -= (size_t)r;
    }
    return 0;
}

static void
drain_wl(int block)
{
    wl_display_dispatch_pending(display);
    int fd = wl_display_get_fd(display);
    if (wl_display_prepare_read(display) == 0) {
        struct pollfd pfd = { .fd = fd, .events = POLLIN };
        int pr = poll(&pfd, 1, block ? 5 : 0);
        if (pr > 0 && (pfd.revents & POLLIN)) {
            if (wl_display_read_events(display) < 0) { wl_display_cancel_read(display); }
        } else {
            wl_display_cancel_read(display);
        }
    }
    wl_display_dispatch_pending(display);
    wl_display_flush(display);
}

static void
destroy_overlay(void)
{
    for (int i = 0; i < NBUF; i++) {
        if (fbs[i].buffer) { wl_buffer_destroy(fbs[i].buffer); fbs[i].buffer = NULL; }
        if (fbs[i].data) { munmap(fbs[i].data, fbs[i].size); fbs[i].data = NULL; }
        fbs[i].size = 0; fbs[i].busy = 0;
    }
    if (toplevel) { xdg_toplevel_destroy(toplevel); toplevel = NULL; }
    if (xdg_surface) { xdg_surface_destroy(xdg_surface); xdg_surface = NULL; }
    if (surface) { wl_surface_destroy(surface); surface = NULL; }
    configured = 0;
}

static struct fb *
make_fb(uint32_t w, uint32_t h)
{
    size_t size = (size_t)w * h * 4;
    int fd = (int)syscall(SYS_memfd_create, "fnvo", 0x0001 /* MFD_CLOEXEC */);
    if (fd < 0) return NULL;
    if (ftruncate(fd, (off_t)size) < 0) { close(fd); return NULL; }
    void *data = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (data == MAP_FAILED) { close(fd); return NULL; }
    struct wl_shm_pool *pool = wl_shm_create_pool(shm, fd, (int)size);
    struct wl_buffer *buffer = wl_shm_pool_create_buffer(pool, 0, (int)w, (int)h,
                                                         (int)(w * 4), WL_SHM_FORMAT_ARGB8888);
    wl_shm_pool_destroy(pool);
    close(fd);
    if (!buffer) { munmap(data, size); return NULL; }
    struct fb *fb = NULL;
    for (int i = 0; i < NBUF; i++) {
        if (!fbs[i].buffer) { fb = &fbs[i]; break; }
    }
    if (!fb) { wl_buffer_destroy(buffer); munmap(data, size); return NULL; }
    fb->buffer = buffer; fb->data = data; fb->size = size; fb->busy = 0;
    wl_buffer_add_listener(buffer, &fb_listener, fb);
    return fb;
}

static int
ensure_overlay(uint32_t w, uint32_t h)
{
    if (surface && cur_w == w && cur_h == h) return 0;
    destroy_overlay();
    if (!compositor || !shm || !wm_base) return -1;
    cur_w = w; cur_h = h;
    surface = wl_compositor_create_surface(compositor);
    xdg_surface = xdg_wm_base_get_xdg_surface(wm_base, surface);
    xdg_surface_add_listener(xdg_surface, &xs_listener, NULL);
    toplevel = xdg_surface_get_toplevel(xdg_surface);
    xdg_toplevel_add_listener(toplevel, &tl_listener, NULL);
    xdg_toplevel_set_title(toplevel, "fnos-voice-overlay");
    xdg_toplevel_set_app_id(toplevel, "fnos-voice-overlay");
    wl_surface_commit(surface);
    wl_display_flush(display);
    while (!configured) {
        if (wl_display_dispatch(display) < 0) return -1;
    }
    if (!make_fb(w, h) || !make_fb(w, h)) return -1;
    return 0;
}

static int
present(uint32_t w, uint32_t h, const uint8_t *pixels, size_t len)
{
    if (len < (size_t)w * h * 4) return -1;
    if (ensure_overlay(w, h) < 0) return -1;
    struct fb *fb = NULL;
    for (int tries = 0; tries < 200 && !fb; tries++) {
        drain_wl(0);
        for (int i = 0; i < NBUF; i++) {
            if (!fbs[i].busy) { fb = &fbs[i]; break; }
        }
        if (!fb) usleep(5000);
    }
    if (!fb) return -1;
    memcpy(fb->data, pixels, (size_t)w * h * 4);
    fb->busy = 1;
    wl_surface_attach(surface, fb->buffer, 0, 0);
    wl_surface_damage_buffer(surface, 0, 0, (int32_t)w, (int32_t)h);
    wl_surface_commit(surface);
    wl_display_flush(display);
    return 0;
}

int
main(void)
{
    display = wl_display_connect(NULL);
    if (!display) {
        fprintf(stderr, "fnos-voice-overlay: cannot connect Wayland display\n");
        return 1;
    }
    struct wl_registry *reg = wl_display_get_registry(display);
    wl_registry_add_listener(reg, &reg_listener, NULL);
    wl_display_roundtrip(display);
    if (!compositor || !shm || !wm_base) {
        fprintf(stderr, "fnos-voice-overlay: missing wayland globals\n");
        return 1;
    }
    for (;;) {
        uint32_t hdr[4];
        if (read_full(0, hdr, sizeof(hdr)) < 0) break;
        if (hdr[0] != MAGIC) { fprintf(stderr, "bad magic\n"); break; }
        uint32_t w = hdr[1], h = hdr[2], len = hdr[3];
        if (w == 0 || h == 0 || w > 8192 || h > 8192 || len < (size_t)w * h * 4) break;
        uint8_t *pixels = malloc(len);
        if (!pixels) break;
        if (read_full(0, pixels, len) < 0) { free(pixels); break; }
        present(w, h, pixels, len);
        free(pixels);
    }
    destroy_overlay();
    if (display) wl_display_disconnect(display);
    return 0;
}
