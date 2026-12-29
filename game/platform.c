// One DRM master in a dedicated virtio-gpu guest. The desktop is never captured.
#define _GNU_SOURCE
#include "platform.h"
#include <EGL/egl.h>
#include <EGL/eglext.h>
#if __has_include(<drm/drm.h>)
#include <drm/drm.h>
#include <drm/drm_fourcc.h>
#include <drm/drm_mode.h>
#else
#include <libdrm/drm.h>
#include <libdrm/drm_fourcc.h>
#include <libdrm/drm_mode.h>
#endif
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#include <zlib.h>

// GBM's device is opaque. Only these stable entry points are used.
struct gbm_device;
extern struct gbm_device *gbm_create_device(int);
extern void gbm_device_destroy(struct gbm_device *);

static EGLDisplay display;
static EGLContext context;
static struct gbm_device *gbm;
static int gpu = -1, card = -1;
static struct buffer {
    uint32_t id, stride;
    void *addr;
    size_t size;
} pages[2];
static unsigned front;
static uint32_t crtc;
static uint8_t rgb[H][W * 3];

_Noreturn void fatal(const char *why) {
    fprintf(stderr, "neon-quay: %s\n", why);
    exit(1);
}

uint64_t digest(const void *data, size_t bytes) {
    const uint8_t *p = data;
    uint64_t hash = UINT64_C(14695981039346656037);
    while (bytes--)
        hash = (hash ^ *p++) * UINT64_C(1099511628211);
    return hash;
}

static int device(const char *file) {
    int fd = open(file, O_RDWR | O_CLOEXEC);
    char name[32] = {0};
    struct drm_version v = {.name_len = sizeof(name) - 1, .name = name};
    if (fd < 0 || ioctl(fd, DRM_IOCTL_VERSION, &v) || strcmp(name, "virtio_gpu"))
        fatal("expected the guest's virtio_gpu");
    return fd;
}

static void kms(unsigned long request, void *arg) {
    int rc;
    do {
        rc = ioctl(card, request, arg);
    } while (rc < 0 && errno == EINTR);
    if (rc) {
        fprintf(stderr, "DRM request %lx ", request);
        perror("virtio display");
        fatal("DRM operation failed");
    }
}

// The Virtax single-display profile has one CRTC and one connector.
static void attach(void) {
    card = device("/dev/dri/card0");
    uint32_t port = 0;
    struct drm_mode_card_res res = {.connector_id_ptr = (uintptr_t)&port,
                                    .count_connectors = 1,
                                    .crtc_id_ptr = (uintptr_t)&crtc,
                                    .count_crtcs = 1};
    kms(DRM_IOCTL_MODE_GETRESOURCES, &res);
    if (res.count_crtcs != 1 || res.count_connectors != 1)
        fatal("use a single Virtax monitor");
    struct drm_mode_modeinfo modes[128], *chosen = NULL;
    for (int n = 0; n < 50 && !chosen; n++) {
        struct drm_mode_get_connector q = {.connector_id = port};
        kms(DRM_IOCTL_MODE_GETCONNECTOR, &q);
        if (q.count_modes > 128)
            fatal("too many display modes");
        q.modes_ptr = (uintptr_t)modes;
        q.count_encoders = 0;
        q.count_props = 0;
        if (q.count_modes && q.connection == 1) {
            kms(DRM_IOCTL_MODE_GETCONNECTOR, &q);
            for (unsigned i = 0; i < q.count_modes && i < 128; i++)
                if (modes[i].hdisplay == W && modes[i].vdisplay == H) {
                    chosen = &modes[i];
                    break;
                }
        }
        if (!chosen)
            usleep(100000);
    }
    if (!chosen)
        fatal("no 1280x720 mode");
    for (int i = 0; i < 2; i++) {
        struct drm_mode_create_dumb d = {.width = W, .height = H, .bpp = 32};
        kms(DRM_IOCTL_MODE_CREATE_DUMB, &d);
        struct drm_mode_fb_cmd2 fb = {.width = W,
                                      .height = H,
                                      .handles = {d.handle},
                                      .pitches = {d.pitch},
                                      .pixel_format = DRM_FORMAT_XRGB8888};
        kms(DRM_IOCTL_MODE_ADDFB2, &fb);
        struct drm_mode_map_dumb map = {.handle = d.handle};
        kms(DRM_IOCTL_MODE_MAP_DUMB, &map);
        void *mem = mmap(NULL, d.size, PROT_READ | PROT_WRITE, MAP_SHARED, card, map.offset);
        if (mem == MAP_FAILED || d.pitch < W * 4 || d.pitch % 4)
            fatal("bad framebuffer");
        memset(mem, 0, d.size);
        pages[i] = (struct buffer){fb.fb_id, d.pitch, mem, d.size};
    }
    struct drm_mode_crtc route = {.crtc_id = crtc,
                                  .fb_id = pages[0].id,
                                  .mode_valid = 1,
                                  .mode = *chosen,
                                  .count_connectors = 1,
                                  .set_connectors_ptr = (uintptr_t)&port};
    kms(DRM_IOCTL_MODE_SETCRTC, &route);
}

const char *open_graphics(bool headless) {
    if (headless) {
        setenv("LIBGL_ALWAYS_SOFTWARE", "1", 1);
        setenv("__EGL_VENDOR_LIBRARY_FILENAMES", "/usr/share/glvnd/egl_vendor.d/50_mesa.json", 1);
        display = eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, NULL);
    } else {
        gpu = device("/dev/dri/renderD128");
        gbm = gbm_create_device(gpu);
        if (!gbm)
            fatal("cannot open guest GBM");
        display = eglGetPlatformDisplay(EGL_PLATFORM_GBM_KHR, gbm, NULL);
    }
    const EGLint cfg[] = {EGL_SURFACE_TYPE, headless ? EGL_PBUFFER_BIT : EGL_WINDOW_BIT,
                          EGL_RENDERABLE_TYPE, EGL_OPENGL_BIT, EGL_NONE};
    const EGLint ctx[] = {EGL_CONTEXT_MAJOR_VERSION,
                          3,
                          EGL_CONTEXT_MINOR_VERSION,
                          3,
                          EGL_CONTEXT_OPENGL_PROFILE_MASK,
                          EGL_CONTEXT_OPENGL_CORE_PROFILE_BIT,
                          EGL_NONE};
    EGLConfig config;
    EGLint count;
    if (!display || !eglInitialize(display, NULL, NULL) || !eglBindAPI(EGL_OPENGL_API) ||
        !eglChooseConfig(display, cfg, &config, 1, &count) || count != 1)
        fatal("cannot set up EGL/OpenGL");
    context = eglCreateContext(display, config, EGL_NO_CONTEXT, ctx);
    if (!context || !eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, context))
        fatal("cannot make GL 3.3 context");
    const char *renderer = (const char *)glGetString(GL_RENDERER);
    if (!renderer || (!headless && strncmp(renderer, "virgl", 5)))
        fatal("hardware mode requires Mesa virgl");
    if (!headless)
        attach();
    return renderer;
}

void present(GLuint framebuffer) {
    glBindFramebuffer(GL_READ_FRAMEBUFFER, framebuffer);
    if (card < 0) {
        // Native software preview uses the same world shader and writes atomic PPMs.
        glReadPixels(0, 0, W, H, GL_RGB, GL_UNSIGNED_BYTE, rgb);
        FILE *file = fopen("screen.tmp", "wb");
        if (!file)
            fatal("frame output");
        fprintf(file, "P6\n%d %d\n255\n", W, H);
        if (fwrite(rgb, 1, sizeof(rgb), file) != sizeof(rgb) || fclose(file) ||
            rename("screen.tmp", "screen.ppm"))
            fatal("write frame");
        return;
    }
    front ^= 1;
    struct buffer *p = pages + front;
    glPixelStorei(GL_PACK_ROW_LENGTH, p->stride / 4);
    glReadPixels(0, 0, W, H, GL_BGRA, GL_UNSIGNED_BYTE, p->addr);
    glPixelStorei(GL_PACK_ROW_LENGTH, 0);
    struct drm_mode_crtc_page_flip next = {
        .crtc_id = crtc, .fb_id = p->id, .flags = DRM_MODE_PAGE_FLIP_EVENT};
    kms(DRM_IOCTL_MODE_PAGE_FLIP, &next);
    // An input boundary is always after completion, even on a capture just after a dash.
    for (int i = 0; i < 50; i++) {
        struct pollfd event = {.fd = card, .events = POLLIN};
        if (poll(&event, 1, 100) <= 0)
            continue;
        struct drm_event_vblank payload;
        if (read(card, &payload, sizeof(payload)) >= (ssize_t)sizeof(struct drm_event) &&
            payload.base.type == DRM_EVENT_FLIP_COMPLETE)
            return;
    }
    fatal("display flip timed out");
}

// The host monitor can still be showing a previous page after the guest flip event.
// At a reply boundary, identify the final page in the monitor's packed RGB order.
uint32_t display_crc32(void) {
    if (card >= 0) {
        const struct buffer *page = &pages[front];
        for (int y = 0; y < H; y++) {
            const uint8_t *src = (const uint8_t *)page->addr + y * page->stride;
            for (int x = 0; x < W; x++, src += 4) {
                rgb[y][3 * x] = src[2];
                rgb[y][3 * x + 1] = src[1];
                rgb[y][3 * x + 2] = src[0];
            }
        }
    }
    return (uint32_t)crc32(0, (const Bytef *)rgb, sizeof(rgb));
}

void close_graphics(void) {
    eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    eglDestroyContext(display, context);
    eglTerminate(display);
    if (gbm)
        gbm_device_destroy(gbm);
    if (gpu >= 0)
        close(gpu);
    if (card >= 0) {
        for (int i = 0; i < 2; i++)
            munmap(pages[i].addr, pages[i].size);
        close(card);
    }
}
