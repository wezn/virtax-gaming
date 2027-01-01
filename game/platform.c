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
#include <unistd.h>
#include <zlib.h>

// The kit only requires the libgbm.so.1 runtime. Use its stable C ABI even
// on build hosts without the optional GBM development headers.
#if __has_include(<gbm.h>)
#include <gbm.h>
#else
enum { GBM_BO_USE_SCANOUT = 1, GBM_BO_USE_RENDERING = 4 };
struct gbm_device;
extern struct gbm_device *gbm_create_device(int);
extern void gbm_device_destroy(struct gbm_device *);
struct gbm_surface;
struct gbm_bo;
union gbm_bo_handle {
    void *ptr;
    int32_t s32;
    uint32_t u32;
    int64_t s64;
    uint64_t u64;
};
extern struct gbm_surface *gbm_surface_create(struct gbm_device *, uint32_t, uint32_t, uint32_t,
                                              uint32_t);
extern void gbm_surface_destroy(struct gbm_surface *);
extern struct gbm_bo *gbm_surface_lock_front_buffer(struct gbm_surface *);
extern void gbm_surface_release_buffer(struct gbm_surface *, struct gbm_bo *);
extern union gbm_bo_handle gbm_bo_get_handle(struct gbm_bo *);
extern uint32_t gbm_bo_get_stride(struct gbm_bo *);
#endif

static struct gbm_surface *window;
static struct gbm_bo *shown;
static EGLSurface surface;
static uint32_t shown_id;
static GLuint presented;
static EGLDisplay display;
static EGLContext context;
static struct gbm_device *gbm;
static int card = -1;
#ifdef MOMENT_WINDOW
static int retiring = -1;
#endif
static struct drm_mode_modeinfo mode;
static uint32_t connector;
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
static void choose_mode(void) {
    struct drm_mode_card_res res = {.connector_id_ptr = (uintptr_t)&connector,
                                    .count_connectors = 1,
                                    .crtc_id_ptr = (uintptr_t)&crtc,
                                    .count_crtcs = 1};
    kms(DRM_IOCTL_MODE_GETRESOURCES, &res);
    if (res.count_crtcs != 1 || res.count_connectors != 1)
        fatal("use a single Virtax monitor");
    struct drm_mode_modeinfo modes[128], *chosen = NULL;
    for (int n = 0; n < 50 && !chosen; n++) {
        struct drm_mode_get_connector q = {.connector_id = connector};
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
        fatal("the display does not offer this game's resolution");
    mode = *chosen;
}

const char *open_graphics(bool headless) {
    if (headless) {
        setenv("LIBGL_ALWAYS_SOFTWARE", "1", 1);
        setenv("__EGL_VENDOR_LIBRARY_FILENAMES", "/usr/share/glvnd/egl_vendor.d/50_mesa.json", 1);
        display = eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, NULL);
    } else {
        // GBM render targets and KMS framebuffer handles must share a DRM file.
        card = device("/dev/dri/card0");
        gbm = gbm_create_device(card);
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
    EGLConfig config = NULL, configs[256];
    EGLint count;
    if (!display || !eglInitialize(display, NULL, NULL) || !eglBindAPI(EGL_OPENGL_API) ||
        !eglChooseConfig(display, cfg, configs, 256, &count))
        fatal("cannot set up EGL/OpenGL");
    for (int i = 0; i < count; i++) {
        EGLint format = 0;
        if (headless || (eglGetConfigAttrib(display, configs[i], EGL_NATIVE_VISUAL_ID, &format) &&
                         format == DRM_FORMAT_XRGB8888)) {
            config = configs[i];
            break;
        }
    }
    if (!config)
        fatal("no XRGB8888 display configuration");
    if (!headless) {
        window = gbm_surface_create(gbm, W, H, DRM_FORMAT_XRGB8888,
                                    GBM_BO_USE_SCANOUT | GBM_BO_USE_RENDERING);
        if (!window)
            fatal("cannot create GBM scanout surface");
        surface = eglCreatePlatformWindowSurface(display, config, window, NULL);
        if (!surface)
            fatal("cannot create EGL window");
    }
    context = eglCreateContext(display, config, EGL_NO_CONTEXT, ctx);
    if (!context || !eglMakeCurrent(display, surface, surface, context))
        fatal("cannot make GL 3.3 context");
    const char *renderer = (const char *)glGetString(GL_RENDERER);
    if (!renderer || (!headless && strncmp(renderer, "virgl", 5)))
        fatal("hardware mode requires Mesa virgl");
    if (!headless)
        choose_mode();
    return renderer;
}

// The previous surface must stay locked until its replacement is visible.
static void flip(uint32_t id) {
    struct drm_mode_crtc_page_flip next = {
        .crtc_id = crtc, .fb_id = id, .flags = DRM_MODE_PAGE_FLIP_EVENT};
    kms(DRM_IOCTL_MODE_PAGE_FLIP, &next);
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

    // Flip a GPU-rendered buffer directly. Copying every page back through a
    // CPU buffer would add 3.5 MiB per frame to the VirGL checkpoint journal.
    // GL window coordinates run opposite to the game's top-first readback.
    presented = framebuffer;
    GLboolean scissor = glIsEnabled(GL_SCISSOR_TEST);
    if (scissor)
        glDisable(GL_SCISSOR_TEST);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
    glBlitFramebuffer(0, 0, W, H, 0, H, W, 0, GL_COLOR_BUFFER_BIT, GL_NEAREST);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, framebuffer);
    if (scissor)
        glEnable(GL_SCISSOR_TEST);
    if (!eglSwapBuffers(display, surface))
        fatal("cannot swap scanout buffers");
    struct gbm_bo *bo = gbm_surface_lock_front_buffer(window);
    if (!bo)
        fatal("cannot lock scanout buffer");
    struct drm_mode_fb_cmd2 fb = {.width = W,
                                  .height = H,
                                  .handles = {gbm_bo_get_handle(bo).u32},
                                  .pitches = {gbm_bo_get_stride(bo)},
                                  .pixel_format = DRM_FORMAT_XRGB8888};
    kms(DRM_IOCTL_MODE_ADDFB2, &fb);
    if (!shown) {
        struct drm_mode_crtc route = {.crtc_id = crtc,
                                      .fb_id = fb.fb_id,
                                      .set_connectors_ptr = (uintptr_t)&connector,
                                      .count_connectors = 1,
                                      .mode_valid = 1,
                                      .mode = mode};
        kms(DRM_IOCTL_MODE_SETCRTC, &route);
#ifdef MOMENT_WINDOW
        if (retiring >= 0) {
            close(retiring);
            retiring = -1;
        }
#endif
    } else {
        flip(fb.fb_id);
        kms(DRM_IOCTL_MODE_RMFB, &shown_id);
        gbm_surface_release_buffer(window, shown);
    }
    shown = bo;
    shown_id = fb.fb_id;
}

// Read the original render target only at an input boundary. The host checks
// these bytes against the actual scanout before accepting a move or capture.
uint32_t display_crc32(void) {
    if (card >= 0) {
        glBindFramebuffer(GL_READ_FRAMEBUFFER, presented);
        glReadPixels(0, 0, W, H, GL_RGB, GL_UNSIGNED_BYTE, rgb);
        if (glGetError() != GL_NO_ERROR)
            fatal("display readback failed");
    }
    return (uint32_t)crc32(0, (const Bytef *)rgb, sizeof(rgb));
}

void close_graphics(void) {
    eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    if (shown) {
        if (card >= 0)
            kms(DRM_IOCTL_MODE_RMFB, &shown_id);
        gbm_surface_release_buffer(window, shown);
        shown = NULL;
    }
    if (surface)
        eglDestroySurface(display, surface);
    eglDestroyContext(display, context);
    eglTerminate(display);
    if (window)
        gbm_surface_destroy(window);
    if (gbm)
        gbm_device_destroy(gbm);
    if (card >= 0)
        close(card);
}

#ifdef MOMENT_WINDOW
// The X11 adapter owns a complete CPU copy of the picture. Replace only
// its presentation resources. Keep the old DRM file (and its visible
// framebuffer) alive until a new SETCRTC has put the replacement on screen.
const char *renew_graphics(void) {
    if (card < 0 || !shown || retiring >= 0)
        fatal("invalid presentation renewal");
    glFinish();
    kms(DRM_IOCTL_DROP_MASTER, NULL);
    retiring = card;
    card = -1;
    close_graphics();
    return open_graphics(false);
}
#endif
