/* Draw VideoToolbox pictures without copying them. macOS keeps each one in an
 * IOSurface, which OpenGL can read directly as one texture per plane. */
#include "media.h"

#ifdef __APPLE__
#include <CoreVideo/CoreVideo.h>
#include <OpenGL/CGLCurrent.h>
#include <OpenGL/CGLIOSurface.h>
#include <SDL_opengl.h>
#include <libavutil/hwcontext.h>

static CVPixelBufferRef buffer(const AVFrame *f) { return (CVPixelBufferRef)(void *)f->data[3]; }

int surface_depth(const AVFrame *f) {
    if (f->format != AV_PIX_FMT_VIDEOTOOLBOX || !f->hw_frames_ctx || !f->data[3] ||
        !CVPixelBufferGetIOSurface(buffer(f)))
        return 0;
    enum AVPixelFormat kind = ((AVHWFramesContext *)f->hw_frames_ctx->data)->sw_format;
    return kind == AV_PIX_FMT_NV12 ? 8 : kind == AV_PIX_FMT_P010LE ? 10 : 0;
}

/* Point the bound rectangle texture at one plane. */
int surface_bind(const AVFrame *f, int plane) {
    int deep = surface_depth(f) > 8;
    int w = plane ? (f->width + 1) / 2 : f->width, h = plane ? (f->height + 1) / 2 : f->height;
    GLenum store = plane ? (deep ? GL_RG16 : GL_RG8) : (deep ? GL_R16 : GL_R8);
    return CGLTexImageIOSurface2D(CGLGetCurrentContext(), GL_TEXTURE_RECTANGLE, store, w, h,
                                  plane ? GL_RG : GL_RED, deep ? GL_UNSIGNED_SHORT : GL_UNSIGNED_BYTE,
                                  CVPixelBufferGetIOSurface(buffer(f)), plane) == kCGLNoError
               ? 0
               : -1;
}

/* One luma sample as 8 bits. Decoding has finished, so this doesn't wait for the GPU. */
int surface_sample(const AVFrame *f, int x, int y) {
    CVPixelBufferRef pixels = buffer(f);
    if (CVPixelBufferLockBaseAddress(pixels, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess)
        return -1;
    const uint8_t *row = CVPixelBufferGetBaseAddressOfPlane(pixels, 0);
    int value = -1;
    if (row) {
        row += (size_t)y * CVPixelBufferGetBytesPerRowOfPlane(pixels, 0);
        value = surface_depth(f) > 8 ? ((const uint16_t *)row)[x] >> 8 : row[x];
    }
    CVPixelBufferUnlockBaseAddress(pixels, kCVPixelBufferLock_ReadOnly);
    return value;
}
#else
int surface_depth(const AVFrame *f) { return (void)f, 0; }
int surface_bind(const AVFrame *f, int plane) { return (void)f, (void)plane, -1; }
int surface_sample(const AVFrame *f, int x, int y) { return (void)f, (void)x, (void)y, -1; }
#endif
