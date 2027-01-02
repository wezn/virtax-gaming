/* One decoder and one presentation target per viewer. The caller owns
 * scheduling. No FFmpeg object, event union or pixel pointer crosses the ABI. */
#include "media.h"
#include <libavutil/hwcontext.h>
#include <libavutil/time.h>
#include <libswscale/swscale.h>
#include <stdlib.h>
#include <string.h>

static void reset_decoder(Player *p) {
    avcodec_free_context(&p->codec);
    av_frame_unref(p->decoded);
    av_frame_unref(p->download);
    av_frame_unref(p->reduced);
    gl_forget(p);
    sws_freeContext(p->convert);
    p->convert = NULL;
    p->hardware = AV_PIX_FMT_NONE;
    p->matrix = -1;
    if (p->texture)
        SDL_DestroyTexture(p->texture);
    p->texture = NULL;
    SDL_FreeSurface(p->surface);
    p->surface = NULL;
}

static void close_window(Player *p) {
    gl_close(p);
    if (p->texture)
        SDL_DestroyTexture(p->texture);
    if (p->panel)
        SDL_DestroyTexture(p->panel);
    p->texture = p->panel = NULL;
    if (p->renderer)
        SDL_DestroyRenderer(p->renderer);
    p->renderer = NULL;
    if (p->window)
        SDL_DestroyWindow(p->window);
    p->window = NULL;
}

API void vx_close(Player *p) {
    if (!p)
        return;
    if (p->pad)
        SDL_GameControllerClose(p->pad);
    sound_close(p);
    if (p->opus)
        opus_decoder_destroy(p->opus);
    if (p->decoded && p->download && p->reduced)
        reset_decoder(p);
    av_frame_free(&p->reduced);
    av_frame_free(&p->download);
    av_frame_free(&p->decoded);
    av_packet_free(&p->packet);
    close_window(p);
    free(p->ui);
    // Leave SDL running for another player, such as the one behind a probe.
    if (p->systems)
        SDL_QuitSubSystem(p->systems);
    free(p);
}

static int open_window(Player *p, int target, int x, int y, int width, int height, uint32_t flags) {
    flags |= SDL_WINDOW_RESIZABLE | SDL_WINDOW_ALLOW_HIGHDPI;
    if (target == OPENGL) {
        SDL_GL_ResetAttributes();
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 3);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 2);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_CORE);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_FLAGS, SDL_GL_CONTEXT_FORWARD_COMPATIBLE_FLAG);
        SDL_GL_SetAttribute(SDL_GL_DEPTH_SIZE, 0);
        flags |= SDL_WINDOW_OPENGL;
    }
    p->window = SDL_CreateWindow("Virtax Gaming", x, y, width, height, flags);
    if (!p->window)
        return -1;
    int software = 0;
    if (target == OPENGL) {
        p->gl = gl_open(p, &software);
        // A software OpenGL costs more than SDL's own software renderer.
        if (p->gl && (!software || SDL_getenv("VIRTAX_SOFTWARE_GL"))) {
            p->target = OPENGL;
            return 0;
        }
        close_window(p);
        return -1;
    }
    p->renderer = SDL_CreateRenderer(p->window, -1, p->vsync ? SDL_RENDERER_PRESENTVSYNC : 0);
    if (!p->renderer)
        p->renderer = SDL_CreateRenderer(p->window, -1, SDL_RENDERER_SOFTWARE);
    if (!p->renderer) {
        close_window(p);
        return -1;
    }
    p->target = RENDERER;
    return 0;
}

static int restore_panel(Player *p);

/* Replace a lost device, keeping the window's place and the last picture.
 * The caller may also choose the other presenter. */
API int vx_rebuild(Player *p, int target) {
    if (!p->window || (target != OPENGL && target != RENDERER))
        return -1;
    int x, y, w, h;
    uint32_t keep = SDL_WINDOW_FULLSCREEN_DESKTOP | SDL_WINDOW_HIDDEN | SDL_WINDOW_MAXIMIZED;
    uint32_t flags = SDL_GetWindowFlags(p->window) & keep;
    char *title = SDL_strdup(SDL_GetWindowTitle(p->window));
    SDL_GetWindowPosition(p->window, &x, &y);
    SDL_GetWindowSize(p->window, &w, &h);
    close_window(p);
    int result = open_window(p, target, x, y, w, h, flags);
    if (!result && title)
        SDL_SetWindowTitle(p->window, title);
    SDL_free(title);
    return result ? -1 : restore_panel(p);
}

API Player *vx_open(int width, int height, int target, int vsync, int audio, int hidden) {
    Player *p = calloc(1, sizeof(*p));
    if (!p)
        return NULL;
    av_log_set_level(AV_LOG_QUIET);
    p->vsync = vsync;
    p->volume = 100;
    p->show_video = 1;
    p->decoded = av_frame_alloc();
    p->download = av_frame_alloc();
    p->reduced = av_frame_alloc();
    p->packet = av_packet_alloc();
    if (!p->decoded || !p->download || !p->reduced || !p->packet)
        goto fail;
    if (target != SURFACE) {
        SDL_SetHint(SDL_HINT_VIDEO_HIGHDPI_DISABLED, "0");
        SDL_SetHint(SDL_HINT_WINDOWS_DPI_AWARENESS, "permonitorv2");
        SDL_SetHint(SDL_HINT_APP_NAME, "Virtax Gaming");
        if (SDL_InitSubSystem(SDL_INIT_VIDEO))
            goto fail;
        p->systems = SDL_INIT_VIDEO;
        SDL_StopTextInput();
        SDL_EnableScreenSaver();
        if (open_window(p, target, SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED, width, height,
                        hidden ? SDL_WINDOW_HIDDEN : 0))
            goto fail;
    }
    if (audio)
        vx_sound(p, NULL);
    return p;
fail:
    vx_close(p);
    return NULL;
}

API const char *vx_renderer(Player *p) {
    SDL_RendererInfo info;
    if (p->gl)
        return "direct";
    if (p->renderer && !SDL_GetRendererInfo(p->renderer, &info))
        return info.name;
    return "surface";
}

API int vx_vsync(Player *p) {
    SDL_RendererInfo info;
    if (p->gl)
        return SDL_GL_GetSwapInterval() != 0;
    return p->renderer && !SDL_GetRendererInfo(p->renderer, &info) &&
           (info.flags & SDL_RENDERER_PRESENTVSYNC);
}

// An unsupported YUV format lets SDL convert through another texture.
// A listed format does not rule out conversion inside the driver.
API int vx_texture_support(Player *p) {
    SDL_RendererInfo info;
    Uint32 format;
    if (!p->texture || !p->renderer || SDL_GetRendererInfo(p->renderer, &info) ||
        SDL_QueryTexture(p->texture, &format, NULL, NULL, NULL))
        return -1;
    for (Uint32 i = 0; i < info.num_texture_formats; i++)
        if (info.texture_formats[i] == format)
            return 1;
    return 0;
}

static enum AVPixelFormat choose_format(AVCodecContext *ctx, const enum AVPixelFormat *formats) {
    const Player *p = ctx->opaque;
    for (; *formats != AV_PIX_FMT_NONE; ++formats)
        if (*formats == p->hardware)
            return *formats;
    return AV_PIX_FMT_NONE;
}

static int device(Player *p, const AVCodec *decoder, const char *backend) {
    enum AVHWDeviceType type = av_hwdevice_find_type_by_name(backend);
    const AVCodecHWConfig *cfg;
    for (int i = 0; (cfg = avcodec_get_hw_config(decoder, i)); ++i) {
        if (cfg->device_type != type || !(cfg->methods & AV_CODEC_HW_CONFIG_METHOD_HW_DEVICE_CTX))
            continue;
        if (av_hwdevice_ctx_create(&p->codec->hw_device_ctx, type, NULL, NULL, 0) < 0)
            return -1;
        p->hardware = cfg->pix_fmt;
        p->codec->opaque = p;
        p->codec->get_format = choose_format;
        return 0;
    }
    return -1;
}

API int vx_configure(Player *p, int width, int height, int av1, const char *backend) {
    reset_decoder(p);
    int cpu = !strcmp(backend, "cpu");
    const AVCodec *decoder = avcodec_find_decoder_by_name(av1 ? (cpu ? "libdav1d" : "av1") : "h264");
    if (!decoder || width < 2 || height < 2 || width > 3840 || height > 2160)
        return -1;
    p->codec = avcodec_alloc_context3(decoder);
    if (!p->codec || (!cpu && device(p, decoder, backend)))
        return -1;
    p->width = width;
    p->height = height;
    p->codec->max_pixels = 4096 * 2304;
    p->codec->thread_count = cpu ? 4 : 1;
    p->codec->thread_type = FF_THREAD_SLICE;
    p->codec->flags |= AV_CODEC_FLAG_LOW_DELAY;
    if (avcodec_open2(p->codec, decoder, NULL) < 0)
        return -1;
    p->fresh = 1;
    return 0;
}

static int av1_matrix(const AVPacket *packet) {
    const AVCodec *decoder = avcodec_find_decoder_by_name("libdav1d");
    AVCodecContext *codec = decoder ? avcodec_alloc_context3(decoder) : NULL;
    AVFrame *frame = av_frame_alloc();
    int matrix = -1;
    if (codec && frame) {
        codec->max_pixels = 4096 * 2304;
        codec->thread_count = 4;
        codec->flags |= AV_CODEC_FLAG_LOW_DELAY;
        if (!avcodec_open2(codec, decoder, NULL) && !avcodec_send_packet(codec, packet) &&
            !avcodec_receive_frame(codec, frame))
            matrix = frame->colorspace;
    }
    av_frame_free(&frame);
    avcodec_free_context(&codec);
    return matrix;
}

/* FFmpeg before 7.0 reports the AV1 primaries as the matrix of every frame
 * from its hardware decoders. That swaps the two matrices for our encoders.
 * Read the real one once, from the same keyframe, with the CPU decoder. */
static int wrong_matrix(const Player *p) {
    return p->hardware != AV_PIX_FMT_NONE && p->codec->codec_id == AV_CODEC_ID_AV1 &&
           avcodec_version() < AV_VERSION_INT(61, 0, 0);
}

/* Lets the offline tests check the keyframe reader without a hardware decoder. */
API int vx_av1_matrix(Player *p, const uint8_t *data, int length, int offset) {
    if (offset < 0 || length <= offset || av_new_packet(p->packet, length - offset) < 0)
        return -1;
    memcpy(p->packet->data, data + offset, length - offset);
    int matrix = av1_matrix(p->packet);
    av_packet_unref(p->packet);
    return matrix;
}

API int vx_height(Player *p) { return p->height; }

/* The server may shrink a fast stream for software decoders. Accept a smaller
 * picture of the negotiated shape, but only when a stream begins. */
static int opening(Player *p, int width, int height) {
    if (width < 2 || height < 2 || height > p->height || width * p->height != height * p->width)
        return -1;
    p->width = width;
    p->height = height;
    p->fresh = 0;
    if (p->renderer)
        return 0;
    p->surface = SDL_CreateRGBSurfaceWithFormat(0, width, height, 32, SDL_PIXELFORMAT_BGRA32);
    return p->surface ? 0 : -1;
}

AVFrame *picture(Player *p) { return p->decoded->hw_frames_ctx ? p->download : p->decoded; }

/* Copy a decoded surface to CPU memory, once. */
static int download(Player *p, Timing *t) {
    if (!p->decoded->hw_frames_ctx || p->download->data[0])
        return 0;
    int64_t start = av_gettime_relative();
    if (av_hwframe_transfer_data(p->download, p->decoded, 0) < 0 ||
        av_frame_copy_props(p->download, p->decoded) < 0)
        return -1;
    if (t) {
        t->download_us = av_gettime_relative() - start;
        t->downloaded_bytes = p->width * p->height * 3 / (is_deep(p->download) ? 1 : 2);
    }
    return 0;
}

/* SDL's renderers take 8-bit samples only. Spread the lost two bits over each
 * 2x2 block, so the average level of a smooth area stays exact. */
static AVFrame *shallow(Player *p) {
    static const uint8_t order[2][2] = {{0, 2}, {3, 1}};
    AVFrame *src = picture(p), *f = p->reduced;
    if (!is_deep(src))
        return src;
    int paired = is_paired(src), shift = paired ? 6 : 0;
    if (!f->data[0]) {
        f->format = paired ? AV_PIX_FMT_NV12 : AV_PIX_FMT_YUV420P;
        f->width = src->width;
        f->height = src->height;
        if (av_frame_get_buffer(f, 0) < 0)
            return NULL;
    }
    av_frame_copy_props(f, src);
    for (int plane = 0; plane < (paired ? 2 : 3); plane++) {
        int w = plane && !paired ? (src->width + 1) / 2 : src->width;
        int h = plane ? (src->height + 1) / 2 : src->height;
        for (int y = 0; y < h; y++) {
            const uint16_t *in =
                (const uint16_t *)(src->data[plane] + (ptrdiff_t)y * src->linesize[plane]);
            uint8_t *out = f->data[plane] + (ptrdiff_t)y * f->linesize[plane];
            const uint8_t *add = order[y & 1];
            for (int x = 0; x < w; x++) {
                unsigned v = ((in[x] >> shift) + add[(paired && plane ? x >> 1 : x) & 1]) >> 2;
                out[x] = (uint8_t)(v > 255 ? 255 : v);
            }
        }
    }
    return f;
}

/* One luma sample of the decoded picture as 8 bits, wherever it is. */
static int luma(Player *p, int x, int y) {
    if (gl_shares(p, p->decoded))
        return surface_sample(p->decoded, x, y);
    const AVFrame *f = picture(p);
    if (!f->data[0])
        return -1;
    const uint8_t *row = f->data[0] + (ptrdiff_t)y * f->linesize[0];
    return !is_deep(f) ? row[x] : ((const uint16_t *)row)[x] >> (is_paired(f) ? 8 : 2);
}

/* The server uses a single low-delay access unit per message with no B frames.
 * Don't acknowledge a buffered or undecodable picture, or one that changes size mid-stream. */
API int vx_decode(Player *p, const uint8_t *data, int length, int offset, Timing *t) {
    int64_t start = av_gettime_relative();
    if (!p->codec || length > (16 << 20) || offset < 0 || length <= offset)
        return -1;
    t->packet_bytes = length - offset;
    if (av_new_packet(p->packet, t->packet_bytes) < 0)
        return -1;
    memcpy(p->packet->data, data + offset, t->packet_bytes);
    int64_t copied = av_gettime_relative();
    t->packet_us = copied - start;
    if (wrong_matrix(p) && p->matrix < 0 && (p->matrix = av1_matrix(p->packet)) < 0) {
        av_packet_unref(p->packet);
        return -1;
    }
    int result = avcodec_send_packet(p->codec, p->packet);
    av_packet_unref(p->packet);
    if (result < 0 || avcodec_receive_frame(p->codec, p->decoded) < 0)
        return -1;
    AVFrame *src = p->decoded;
    if (p->matrix >= 0)
        src->colorspace = p->matrix;
    int64_t decoded = av_gettime_relative();
    t->decode_us = decoded - copied;
    if (p->fresh && opening(p, src->width, src->height))
        return -1;
    if (src->width != p->width || src->height != p->height || src->decode_error_flags)
        return -1;
    av_frame_unref(p->download);
    if (p->hardware != AV_PIX_FMT_NONE && src->format != p->hardware)
        return -1;
    int shared = gl_shares(p, src);
    if (!shared && download(p, t))
        return -1;
    AVFrame *frame = shared ? src : picture(p);
    if (!shared && frame->format != AV_PIX_FMT_YUV420P && frame->format != AV_PIX_FMT_NV12 &&
        !is_deep(frame))
        return -1;
    // The server negotiates SDR only. Show nothing rather than wrong colors.
    if (frame->color_trc == AVCOL_TRC_SMPTE2084 || frame->color_trc == AVCOL_TRC_ARIB_STD_B67 ||
        frame->colorspace == AVCOL_SPC_BT2020_NCL || frame->colorspace == AVCOL_SPC_BT2020_CL)
        return -1;
    t->hardware = p->hardware != AV_PIX_FMT_NONE;
    t->lamp = luma(p, (p->width / 3) & ~1, (p->height * 75 / 1080) & ~1);
    return t->lamp < 0 ? -1 : 0;
}

static int surface_draw(Player *p, AVFrame *src) {
    p->convert = sws_getCachedContext(p->convert, p->width, p->height, src->format, p->width, p->height,
                                      AV_PIX_FMT_BGRA, SWS_FAST_BILINEAR, NULL, NULL, NULL);
    if (!p->convert)
        return -1;
    const int *coeffs =
        sws_getCoefficients(src->colorspace == AVCOL_SPC_BT709 ? SWS_CS_ITU709 : SWS_CS_ITU601);
    if (sws_setColorspaceDetails(p->convert, coeffs, src->color_range == AVCOL_RANGE_JPEG, coeffs, 1, 0,
                                 1 << 16, 1 << 16) < 0)
        return -1;
    uint8_t *dest[] = {p->surface->pixels, NULL, NULL, NULL};
    int pitch[] = {p->surface->pitch, 0, 0, 0};
    return sws_scale(p->convert, (const uint8_t *const *)src->data, src->linesize, 0, p->height, dest,
                     pitch) == p->height
               ? 0
               : -1;
}

SDL_Rect fit(int w, int h, int width, int height) {
    int rw = SDL_min(w, (int)((int64_t)h * width / height));
    int rh = SDL_min(h, (int)((int64_t)w * height / width));
    return (SDL_Rect){(w - rw) / 2, (h - rh) / 2, rw, rh};
}

static int renderer_draw(Player *p, const AVFrame *src, Timing *t) {
    int64_t start = av_gettime_relative(), uploaded = start;
    int w, h;
    if (src && p->show_video && (t || !p->texture)) {
        int nv12 = is_paired(src);
        SDL_SetYUVConversionMode(src->color_range == AVCOL_RANGE_JPEG ? SDL_YUV_CONVERSION_JPEG
                                 : src->colorspace == AVCOL_SPC_BT709 ? SDL_YUV_CONVERSION_BT709
                                                                      : SDL_YUV_CONVERSION_BT601);
        if (!p->texture) {
            p->texture =
                SDL_CreateTexture(p->renderer, nv12 ? SDL_PIXELFORMAT_NV12 : SDL_PIXELFORMAT_IYUV,
                                  SDL_TEXTUREACCESS_STREAMING, p->width, p->height);
            if (!p->texture)
                return -1;
            SDL_SetTextureScaleMode(p->texture, SDL_ScaleModeLinear);
        }
        uint8_t *const *d = src->data;
        const int *s = src->linesize;
        if (nv12 ? SDL_UpdateNVTexture(p->texture, NULL, d[0], s[0], d[1], s[1])
                 : SDL_UpdateYUVTexture(p->texture, NULL, d[0], s[0], d[1], s[1], d[2], s[2]))
            return -1;
        uploaded = av_gettime_relative();
        if (t) {
            t->uploaded_bytes = p->width * p->height * 3 / 2;
            t->upload_us = uploaded - start;
        }
    }
    if (SDL_GetRendererOutputSize(p->renderer, &w, &h) ||
        SDL_SetRenderDrawColor(p->renderer, 0, 0, 0, 255) || SDL_RenderClear(p->renderer))
        return -1;
    if (p->texture && p->show_video) {
        SDL_Rect rect = fit(w, h, p->width, p->height);
        if (SDL_RenderCopy(p->renderer, p->texture, NULL, &rect))
            return -1;
    }
    if (p->panel && p->show_ui && SDL_RenderCopy(p->renderer, p->panel, NULL, NULL))
        return -1;
    if (SDL_RenderFlush(p->renderer))
        return -1;
    if (t)
        t->draw_us = av_gettime_relative() - uploaded;
    return 0;
}

/* Without a timing record, draw the last picture again after a resize or a
 * change to the panel. */
API int vx_draw(Player *p, Timing *t) {
    if (p->lost)
        return p->lost = 0, -1;
    if (gl_shares(p, p->decoded)) {
        int result = gl_draw(p, p->decoded, t);
        if (result <= 0)
            return result;
        // This driver can't read the surface. Copy this and every later picture.
    }
    if (download(p, t))
        return -1;
    AVFrame *src = picture(p);
    if (!src->data[0])
        src = NULL;
    if (p->gl)
        return gl_draw(p, src, t);
    int64_t start = av_gettime_relative();
    if (src && !(src = shallow(p)))
        return -1;
    if (p->renderer)
        return renderer_draw(p, src, t);
    if (!src || surface_draw(p, src))
        return -1;
    if (t) {
        t->converted_bytes = p->width * p->height * 4;
        t->draw_us = av_gettime_relative() - start;
    }
    return 0;
}

API void vx_present(Player *p, Timing *t) {
    int64_t start = av_gettime_relative();
    if (p->gl)
        SDL_GL_SwapWindow(p->window);
    else if (p->renderer)
        SDL_RenderPresent(p->renderer);
    else
        return;
    if (t)
        t->present_us = av_gettime_relative() - start;
}

/* The application's own controls, drawn over the picture or on their own. */
static int restore_panel(Player *p) {
    if (!p->ui)
        return 0;
    if (p->gl)
        return gl_panel(p, 0, 0, 0, 0);
    if (!p->renderer)
        return -1;
    if (p->panel)
        SDL_DestroyTexture(p->panel);
    p->panel = SDL_CreateTexture(p->renderer, SDL_PIXELFORMAT_RGBA32, SDL_TEXTUREACCESS_STREAMING,
                                 p->ui_width, p->ui_height);
    if (!p->panel)
        return -1;
    SDL_SetTextureScaleMode(p->panel, SDL_ScaleModeLinear);
    SDL_SetTextureBlendMode(p->panel, SDL_BLENDMODE_BLEND);
    return SDL_UpdateTexture(p->panel, NULL, p->ui, p->ui_width * 4);
}

/* Copy a full panel, or one changed rectangle of a panel of the same size. */
API int vx_panel(Player *p, const uint8_t *rgba, int width, int height, int x, int y, int w, int h) {
    if (!p->window || width < 1 || height < 1 || width > 8192 || height > 8192 || x < 0 || y < 0 ||
        w < 1 || h < 1 || x + w > width || y + h > height)
        return -1;
    int fresh = !p->ui || p->ui_width != width || p->ui_height != height;
    if (fresh) {
        if (w != width || h != height)
            return -1;
        uint8_t *ui = realloc(p->ui, (size_t)width * height * 4);
        if (!ui)
            return -1;
        p->ui = ui;
        p->ui_width = width;
        p->ui_height = height;
    }
    for (int row = 0; row < h; row++)
        memcpy(p->ui + ((size_t)(y + row) * width + x) * 4, rgba + (size_t)row * w * 4, (size_t)w * 4);
    if (fresh || (!p->gl && !p->panel))
        return restore_panel(p);
    if (p->gl)
        return gl_panel(p, x, y, w, h);
    SDL_Rect rect = {x, y, w, h};
    return SDL_UpdateTexture(p->panel, &rect, p->ui + ((size_t)y * width + x) * 4, width * 4);
}

/* Test-only. Move a picture from the CPU decoder into the kind of surface that this
 * system's hardware decoder returns, so a computer without that decoder can test it. */
API int vx_surface(Player *p) {
    AVFrame *src = p->decoded, *paired = av_frame_alloc(), *out = av_frame_alloc();
    AVBufferRef *gpu = NULL, *pool = NULL;
    struct SwsContext *convert = NULL;
    int result = -1;
    enum AVHWDeviceType type = av_hwdevice_find_type_by_name("videotoolbox");
    if (!paired || !out || !src->data[0] || src->hw_frames_ctx || type == AV_HWDEVICE_TYPE_NONE ||
        av_hwdevice_ctx_create(&gpu, type, NULL, NULL, 0) < 0 || !(pool = av_hwframe_ctx_alloc(gpu)))
        goto done;
    AVHWFramesContext *frames = (AVHWFramesContext *)pool->data;
    frames->format = AV_PIX_FMT_VIDEOTOOLBOX;
    frames->sw_format = is_deep(src) ? AV_PIX_FMT_P010LE : AV_PIX_FMT_NV12;
    frames->width = paired->width = src->width;
    frames->height = paired->height = src->height;
    paired->format = frames->sw_format;
    convert = sws_getContext(src->width, src->height, src->format, src->width, src->height,
                             paired->format, SWS_POINT, NULL, NULL, NULL);
    if (!convert || av_hwframe_ctx_init(pool) < 0 || av_frame_get_buffer(paired, 0) < 0 ||
        av_hwframe_get_buffer(pool, out, 0) < 0 ||
        sws_scale(convert, (const uint8_t *const *)src->data, src->linesize, 0, src->height,
                  paired->data, paired->linesize) != src->height ||
        av_frame_copy_props(paired, src) < 0 || av_hwframe_transfer_data(out, paired, 0) < 0 ||
        av_frame_copy_props(out, src) < 0)
        goto done;
    av_frame_unref(p->download);
    av_frame_unref(src);
    av_frame_move_ref(src, out);
    result = gl_shares(p, src);
done:
    sws_freeContext(convert);
    av_buffer_unref(&pool);
    av_buffer_unref(&gpu);
    av_frame_free(&paired);
    av_frame_free(&out);
    return result;
}

/* Test-only. Report the device as lost on the next draw. */
API void vx_lose(Player *p) { p->lost = 1; }

API void vx_layers(Player *p, int video, int panel) {
    p->show_video = video;
    p->show_ui = panel;
}

/* Read the drawn window before presenting it, for tests and screenshots. */
API int vx_read(Player *p, int x, int y, int w, int h, uint8_t *rgba) {
    SDL_Rect rect = {x, y, w, h};
    if (w < 1 || h < 1 || w > 8192 || h > 8192)
        return -1;
    if (p->gl)
        return gl_read(p, x, y, w, h, rgba);
    return p->renderer ? SDL_RenderReadPixels(p->renderer, &rect, SDL_PIXELFORMAT_RGBA32, rgba, w * 4)
                       : -1;
}

/* Test-only sampling after drawing. No frame dumps or sampled player content. */
API int vx_rgb(Player *p, int x, int y) {
    if (!p->surface || x < 0 || x >= p->width || y < 0 || y >= p->height)
        return -1;
    const uint8_t *bgra = (uint8_t *)p->surface->pixels + y * p->surface->pitch + x * 4;
    return (bgra[2] << 16) | (bgra[1] << 8) | bgra[0];
}

/* SDL stays on the main thread. Forward only physical codes and numeric
 * device state, never window names, device identifiers or typed text. */
static void find_pad(Player *p) {
    for (int i = 0; !p->pad && i < SDL_NumJoysticks(); ++i) {
        if (SDL_IsGameController(i))
            p->pad = SDL_GameControllerOpen(i);
    }
}

API void vx_controllers(Player *p) {
    if (!p->window)
        return;
    if (!(p->systems & SDL_INIT_GAMECONTROLLER)) {
        if (SDL_InitSubSystem(SDL_INIT_GAMECONTROLLER))
            return;
        p->systems |= SDL_INIT_GAMECONTROLLER;
    }
    find_pad(p);
}

API int vx_pad(Player *p, int flight, int *values) {
    SDL_GameController *pad = p->pad;
    if (!pad || !SDL_GameControllerGetAttached(pad))
        return 0;
    int x = SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_RIGHT) -
            SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_LEFT);
    int y = SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_DOWN) -
            SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_UP);
    values[0] = x ? x * 32767
                  : SDL_GameControllerGetAxis(pad, flight ? SDL_CONTROLLER_AXIS_LEFTX
                                                          : SDL_CONTROLLER_AXIS_RIGHTX);
    values[1] = y ? y * 32767
                  : SDL_GameControllerGetAxis(pad, flight ? SDL_CONTROLLER_AXIS_LEFTY
                                                          : SDL_CONTROLLER_AXIS_RIGHTY);
    values[2] = SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_A) ||
                SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_TRIGGERRIGHT) > 16384;
    values[3] = SDL_GameControllerGetButton(pad, flight ? SDL_CONTROLLER_BUTTON_START
                                                        : SDL_CONTROLLER_BUTTON_Y);
    values[4] = SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_BACK);
    return 1;
}

/* Every button as one mask, with the left stick as bits 24 to 27. */
API int vx_buttons(Player *p) {
    SDL_GameController *pad = p->pad;
    if (!pad || !SDL_GameControllerGetAttached(pad))
        return -1;
    int mask = 0;
    for (int i = 0; i < 15; i++)
        mask |= SDL_GameControllerGetButton(pad, i) << i;
    int x = SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTX);
    int y = SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTY);
    return mask | (y < -18000) << 24 | (y > 18000) << 25 | (x < -18000) << 26 | (x > 18000) << 27;
}

API void vx_show(Player *p) {
    if (p->window)
        SDL_ShowWindow(p->window);
}

API int vx_focused(Player *p) {
    return p->window && (SDL_GetWindowFlags(p->window) & SDL_WINDOW_INPUT_FOCUS);
}

API int vx_fullscreen(Player *p) {
    int full = SDL_GetWindowFlags(p->window) & SDL_WINDOW_FULLSCREEN;
    return SDL_SetWindowFullscreen(p->window, full ? 0 : SDL_WINDOW_FULLSCREEN_DESKTOP);
}

API int vx_is_fullscreen(Player *p) {
    return p->window && (SDL_GetWindowFlags(p->window) & SDL_WINDOW_FULLSCREEN);
}

API void vx_title(Player *p, const char *text) {
    if (p->window)
        SDL_SetWindowTitle(p->window, text);
}

API int vx_relative(int locked) { return SDL_SetRelativeMouseMode(locked ? SDL_TRUE : SDL_FALSE); }

/* Synchronize with the display or not. SDL's renderer can only choose when it opens. */
API int vx_swap(Player *p, int enabled) {
    p->vsync = enabled;
    return vx_rebuild(p, p->target);
}

/* Window and drawable sizes differ on a scaled display. */
API void vx_size(Player *p, int *values) {
    values[0] = values[2] = p->width;
    values[1] = values[3] = p->height;
    if (!p->window)
        return;
    SDL_GetWindowSize(p->window, values, values + 1);
    values[2] = values[0];
    values[3] = values[1];
    if (p->gl)
        SDL_GL_GetDrawableSize(p->window, values + 2, values + 3);
    else if (p->renderer)
        SDL_GetRendererOutputSize(p->renderer, values + 2, values + 3);
}

/* The current display's refresh rate, or zero when it is unknown. */
API int vx_refresh(Player *p) {
    SDL_DisplayMode mode;
    int display = p->window ? SDL_GetWindowDisplayIndex(p->window) : -1;
    return display >= 0 && !SDL_GetCurrentDisplayMode(display, &mode) ? mode.refresh_rate : 0;
}

/* The application's own pages read text. A game only ever receives key codes. */
API void vx_typing(Player *p, int enabled) {
    p->typing = enabled;
    if (enabled)
        SDL_StartTextInput();
    else
        SDL_StopTextInput();
}

API const char *vx_text(Player *p) { return p->text; }

/* Called only for an explicit Paste. */
API const char *vx_clipboard(Player *p) {
    char *text = SDL_GetClipboardText();
    SDL_strlcpy(p->text, text ? text : "", sizeof(p->text));
    SDL_free(text);
    return p->text;
}

API int vx_browse(const char *url) { return SDL_OpenURL(url); }

API void vx_message(const char *text) {
    SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_INFORMATION, "Virtax Gaming", text, NULL);
}

/* Keep the display on during play. */
API void vx_awake(int enabled) {
    if (enabled)
        SDL_DisableScreenSaver();
    else
        SDL_EnableScreenSaver();
}

API void vx_resize(Player *p, int width, int height) {
    if (p->window)
        SDL_SetWindowSize(p->window, width, height);
}

/* Give a new window the same apparent size on every display, and keep it on the screen. */
API void vx_fit(Player *p) {
    SDL_Rect room;
    int w, h, top = 0, left = 0, bottom = 0, right = 0;
    int display = p->window ? SDL_GetWindowDisplayIndex(p->window) : -1;
    if (display < 0 || SDL_GetDisplayUsableBounds(display, &room))
        return;
    SDL_GetWindowSize(p->window, &w, &h);
    double scale = 1;
#ifdef _WIN32
    // Only Windows measures windows in pixels at any display scale.
    float dpi;
    if (!SDL_GetDisplayDPI(display, NULL, &dpi, NULL))
        scale = dpi / 96;
#endif
    SDL_GetWindowBordersSize(p->window, &top, &left, &bottom, &right);
    scale = SDL_min(scale, (double)(room.w - left - right) / w);
    scale = SDL_min(scale, (double)(room.h - top - bottom) / h);
    w = SDL_max(320, (int)(w * scale));
    h = SDL_max(180, (int)(h * scale));
    SDL_SetWindowSize(p->window, w, h);
    SDL_SetWindowPosition(p->window, room.x + (room.w - w - left - right) / 2 + left,
                          room.y + (room.h - h - top - bottom) / 2 + top);
}

API void vx_hide(Player *p) {
    if (p->window)
        SDL_HideWindow(p->window);
}

API void vx_icon(Player *p, uint8_t *rgba, int size) {
    SDL_Surface *icon = p->window ? SDL_CreateRGBSurfaceWithFormatFrom(rgba, size, size, 32, size * 4,
                                                                       SDL_PIXELFORMAT_RGBA32)
                                  : NULL;
    if (icon)
        SDL_SetWindowIcon(p->window, icon);
    SDL_FreeSurface(icon);
}

API int vx_poll(Player *p, int *values) {
    SDL_Event event;
    while (SDL_PollEvent(&event)) {
        switch (event.type) {
        case SDL_KEYDOWN:
        case SDL_KEYUP:
            if (event.key.repeat && !p->typing)
                break;
            values[0] = event.key.keysym.scancode;
            values[1] = event.type == SDL_KEYDOWN;
            values[2] = event.key.keysym.mod;
            return 1;
        case SDL_TEXTINPUT:
            if (!p->typing)
                break;
            SDL_strlcpy(p->text, event.text.text, sizeof(p->text));
            return 9;
        case SDL_MOUSEMOTION:
            values[0] = event.motion.x;
            values[1] = event.motion.y;
            values[2] = event.motion.xrel;
            values[3] = event.motion.yrel;
            SDL_GetWindowSize(p->window, values + 4, values + 5);
            return 2;
        case SDL_MOUSEBUTTONDOWN:
        case SDL_MOUSEBUTTONUP:
            values[0] = event.button.button - 1;
            values[1] = event.type == SDL_MOUSEBUTTONDOWN;
            values[2] = event.button.x;
            values[3] = event.button.y;
            SDL_GetWindowSize(p->window, values + 4, values + 5);
            return 3;
        case SDL_MOUSEWHEEL:
            if (event.wheel.y) {
                values[0] = event.wheel.y > 0 ? -1 : 1;
                if (event.wheel.direction == SDL_MOUSEWHEEL_FLIPPED)
                    values[0] *= -1;
                return 4;
            }
            break;
        case SDL_WINDOWEVENT:
            if (event.window.event == SDL_WINDOWEVENT_FOCUS_LOST ||
                event.window.event == SDL_WINDOWEVENT_FOCUS_GAINED) {
                values[0] = event.window.event == SDL_WINDOWEVENT_FOCUS_GAINED;
                return 5;
            }
            if (event.window.event == SDL_WINDOWEVENT_CLOSE)
                return 6;
            if (event.window.event == SDL_WINDOWEVENT_LEAVE ||
                event.window.event == SDL_WINDOWEVENT_ENTER ||
                event.window.event == SDL_WINDOWEVENT_SIZE_CHANGED)
                return 8;
            if (event.window.event == SDL_WINDOWEVENT_EXPOSED)
                return 12;
            break;
        case SDL_RENDER_TARGETS_RESET:
        case SDL_RENDER_DEVICE_RESET:
            return 11;
        case SDL_AUDIODEVICEREMOVED:
            if (!event.adevice.iscapture && event.adevice.which == p->sound && p->sound)
                return 10;
            break;
        case SDL_QUIT:
            return 6;
        case SDL_CONTROLLERDEVICEADDED:
            find_pad(p);
            break;
        case SDL_CONTROLLERDEVICEREMOVED:
            if (p->pad && !SDL_GameControllerGetAttached(p->pad)) {
                SDL_GameControllerClose(p->pad);
                p->pad = NULL;
                find_pad(p);
                return 7;
            }
            break;
        case SDL_DROPFILE:
        case SDL_DROPTEXT:
            SDL_free(event.drop.file);
            break;
        }
    }
    return 0;
}
