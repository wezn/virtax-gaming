/* One decoder and one presentation target per viewer. The caller owns
 * scheduling. No FFmpeg object, event union or pixel pointer crosses the ABI. */
#include <SDL.h>
#include <libavcodec/avcodec.h>
#include <libavutil/hwcontext.h>
#include <libavutil/time.h>
#include <libswscale/swscale.h>
#include <opus.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef VX_CUDA_GL
#include "cuda_gl.h"
#endif

enum { STEREO_SAMPLES = 480, AUDIO_BYTES = STEREO_SAMPLES * 4 };
typedef struct {
    AVCodecContext *codec;
    AVPacket *packet;
    AVFrame *decoded, *download;
    enum AVPixelFormat hardware;
    int matrix; // AV1 only. Negative until read for an affected decoder.
    int width, height;
    struct SwsContext *convert;
    SDL_Surface *surface;
    SDL_Window *window;
    SDL_Renderer *renderer;
    SDL_Texture *texture;
#ifdef VX_CUDA_GL
    Direct *direct;
#endif
    SDL_GameController *pad;
    SDL_AudioDeviceID sound;
    OpusDecoder *opus;
} Player;

typedef struct {
    int64_t packet_us, decode_us, download_us, upload_us, draw_us, present_us;
    int packet_bytes, downloaded_bytes, uploaded_bytes, converted_bytes, lamp;
    int device_bytes;
    int64_t wait_us, device_us;
} Timing;

int vx_timing_size(void) { return sizeof(Timing); }

static void reset_decoder(Player *p) {
#ifdef VX_CUDA_GL
    // Remove the graphics registrations while the decoder still owns its context.
    direct_reset(p->direct);
#endif
    avcodec_free_context(&p->codec);
    av_frame_unref(p->decoded);
    av_frame_unref(p->download);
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

void vx_close(Player *p) {
    if (!p)
        return;
    if (p->pad)
        SDL_GameControllerClose(p->pad);
    if (p->sound)
        SDL_CloseAudioDevice(p->sound);
    if (p->opus)
        opus_decoder_destroy(p->opus);
    if (p->decoded && p->download)
        reset_decoder(p);
    av_frame_free(&p->download);
    av_frame_free(&p->decoded);
    av_packet_free(&p->packet);
#ifdef VX_CUDA_GL
    direct_close(p->direct);
#endif
    if (p->renderer)
        SDL_DestroyRenderer(p->renderer);
    if (p->window)
        SDL_DestroyWindow(p->window);
    SDL_Quit();
    free(p);
}

Player *vx_open(int width, int height, int headless, int vsync, int audio, int hidden) {
    Player *p = calloc(1, sizeof(*p));
    if (!p)
        return NULL;
    av_log_set_level(AV_LOG_QUIET);
    p->decoded = av_frame_alloc();
    p->download = av_frame_alloc();
    p->packet = av_packet_alloc();
    if (!p->decoded || !p->download || !p->packet)
        goto fail;
    if (!headless) {
        if (SDL_Init(SDL_INIT_VIDEO))
            goto fail;
        uint32_t flags = SDL_WINDOW_RESIZABLE | SDL_WINDOW_ALLOW_HIGHDPI;
        if (hidden)
            flags |= SDL_WINDOW_HIDDEN;

#ifdef VX_CUDA_GL
        flags |= SDL_WINDOW_OPENGL;
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 3);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 3);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_CORE);
        SDL_GL_SetAttribute(SDL_GL_DOUBLEBUFFER, 1);
#endif
        p->window = SDL_CreateWindow("Virtax Gaming", SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED,
                                     width, height, flags);
        if (!p->window)
            goto fail;
#ifdef VX_CUDA_GL
        p->direct = direct_open(p->window, vsync);
        if (!p->direct)
            goto fail;
#else
        p->renderer = SDL_CreateRenderer(p->window, -1, vsync ? SDL_RENDERER_PRESENTVSYNC : 0);
        if (!p->renderer)
            p->renderer = SDL_CreateRenderer(p->window, -1, SDL_RENDERER_SOFTWARE);
        if (!p->renderer)
            goto fail;
#endif
    }
    if (audio && !SDL_InitSubSystem(SDL_INIT_AUDIO)) {
        SDL_AudioSpec spec = {.freq = 48000, .format = AUDIO_S16LSB, .channels = 2, .samples = 256};
        p->sound = SDL_OpenAudioDevice(NULL, 0, &spec, NULL, 0);
        if (p->sound)
            SDL_PauseAudioDevice(p->sound, 0);
    }
    return p;
fail:
    vx_close(p);
    return NULL;
}

const char *vx_renderer(Player *p) {
#ifdef VX_CUDA_GL
    if (p->direct)
        return "cuda-opengl";
#endif
    SDL_RendererInfo info;
    if (p->renderer && !SDL_GetRendererInfo(p->renderer, &info))
        return info.name;
    return "surface";
}

int vx_vsync(Player *p) {
#ifdef VX_CUDA_GL
    if (p->direct)
        return SDL_GL_GetSwapInterval() != 0;
#endif
    SDL_RendererInfo info;
    return p->renderer && !SDL_GetRendererInfo(p->renderer, &info) &&
           (info.flags & SDL_RENDERER_PRESENTVSYNC);
}

// An unsupported YUV format lets SDL convert through another texture.
// A listed format does not rule out conversion inside the driver.
int vx_texture_support(Player *p) {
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

int vx_configure(Player *p, int width, int height, int av1, const char *backend) {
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
#ifdef VX_CUDA_GL
    if (p->direct)
        return p->hardware == AV_PIX_FMT_CUDA ? 0 : -1;
#endif
    if (!p->renderer) {
        p->surface = SDL_CreateRGBSurfaceWithFormat(0, width, height, 32, SDL_PIXELFORMAT_BGRA32);
        if (!p->surface)
            return -1;
    }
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
int vx_av1_matrix(Player *p, const uint8_t *data, int length, int offset) {
    if (offset < 0 || length <= offset || av_new_packet(p->packet, length - offset) < 0)
        return -1;
    memcpy(p->packet->data, data + offset, length - offset);
    int matrix = av1_matrix(p->packet);
    av_packet_unref(p->packet);
    return matrix;
}

static AVFrame *pixels(Player *p) { return p->hardware == AV_PIX_FMT_NONE ? p->decoded : p->download; }

/* The server uses a single low-delay access unit per message with no B frames.
 * Don't acknowledge a buffered, undecodable or differently sized picture. */
int vx_decode(Player *p, const uint8_t *data, int length, int offset, Timing *t) {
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
    if (src->width != p->width || src->height != p->height || src->decode_error_flags)
        return -1;
#ifdef VX_CUDA_GL
    if (p->direct) {
        t->lamp = -1; // Avoid reading a pixel back from device memory.
        return src->format == AV_PIX_FMT_CUDA ? 0 : -1;
    }
#endif
    if (p->hardware != AV_PIX_FMT_NONE) {
        av_frame_unref(p->download);
        if (src->format != p->hardware || av_hwframe_transfer_data(p->download, src, 0) < 0 ||
            av_frame_copy_props(p->download, src) < 0)
            return -1;
        t->download_us = av_gettime_relative() - decoded;
        t->downloaded_bytes = p->width * p->height * 3 / 2;
    }
    AVFrame *frame = pixels(p);
    if (frame->format != AV_PIX_FMT_YUV420P && frame->format != AV_PIX_FMT_NV12)
        return -1;
    int x = (p->width / 3) & ~1, y = (p->height * 75 / 1080) & ~1;
    t->lamp = frame->data[0][y * frame->linesize[0] + x];
    return 0;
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

static SDL_Rect fit(int w, int h, int width, int height) {
    int rw = SDL_min(w, (int)((int64_t)h * width / height));
    int rh = SDL_min(h, (int)((int64_t)w * height / width));
    return (SDL_Rect){(w - rw) / 2, (h - rh) / 2, rw, rh};
}

int vx_draw(Player *p, Timing *t) {
    int64_t start = av_gettime_relative();
#ifdef VX_CUDA_GL
    if (p->direct) {
        int w, h;
        SDL_GL_GetDrawableSize(p->window, &w, &h);
        SDL_Rect rect = fit(w, h, p->width, p->height);
        rect.y = h - rect.y - rect.h; // OpenGL counts from the bottom edge.
        if (direct_draw(p->direct, p->decoded, rect, &t->wait_us, &t->device_us))
            return -1;
        t->device_bytes = p->width * p->height * 3 / 2;
        t->draw_us = av_gettime_relative() - start - t->device_us - t->wait_us;
        return 0;
    }
#endif
    AVFrame *src = pixels(p);
    if (!p->renderer) {
        if (surface_draw(p, src))
            return -1;
        t->converted_bytes = p->width * p->height * 4;
        t->draw_us = av_gettime_relative() - start;
        return 0;
    }
    int nv12 = src->format == AV_PIX_FMT_NV12;
    SDL_SetYUVConversionMode(src->color_range == AVCOL_RANGE_JPEG ? SDL_YUV_CONVERSION_JPEG
                             : src->colorspace == AVCOL_SPC_BT709 ? SDL_YUV_CONVERSION_BT709
                                                                  : SDL_YUV_CONVERSION_BT601);
    if (!p->texture) {
        p->texture = SDL_CreateTexture(p->renderer, nv12 ? SDL_PIXELFORMAT_NV12 : SDL_PIXELFORMAT_IYUV,
                                       SDL_TEXTUREACCESS_STREAMING, p->width, p->height);
        if (!p->texture)
            return -1;
        SDL_SetTextureScaleMode(p->texture, SDL_ScaleModeLinear);
    }
    uint8_t **d = src->data;
    int *s = src->linesize;
    int result = nv12 ? SDL_UpdateNVTexture(p->texture, NULL, d[0], s[0], d[1], s[1])
                      : SDL_UpdateYUVTexture(p->texture, NULL, d[0], s[0], d[1], s[1], d[2], s[2]);
    if (result)
        return -1;
    int64_t uploaded = av_gettime_relative();
    t->uploaded_bytes = p->width * p->height * 3 / 2;
    t->upload_us = uploaded - start;
    int w, h;
    if (SDL_GetRendererOutputSize(p->renderer, &w, &h))
        return -1;
    SDL_Rect rect = fit(w, h, p->width, p->height);
    if (SDL_RenderClear(p->renderer) || SDL_RenderCopy(p->renderer, p->texture, NULL, &rect) ||
        SDL_RenderFlush(p->renderer))
        return -1;
    t->draw_us = av_gettime_relative() - uploaded;
    return 0;
}

void vx_present(Player *p, Timing *t) {
#ifdef VX_CUDA_GL
    if (p->direct) {
        int64_t start = av_gettime_relative();
        SDL_GL_SwapWindow(p->window);
        t->present_us = av_gettime_relative() - start;
        return;
    }
#endif
    if (p->renderer) {
        int64_t start = av_gettime_relative();
        SDL_RenderPresent(p->renderer);
        t->present_us = av_gettime_relative() - start;
    }
}

/* Test-only sampling after drawing. No frame dumps or sampled player content. */
int vx_rgb(Player *p, int x, int y) {
    if (!p->surface || x < 0 || x >= p->width || y < 0 || y >= p->height)
        return -1;
    const uint8_t *bgra = (uint8_t *)p->surface->pixels + y * p->surface->pitch + x * 4;
    return (bgra[2] << 16) | (bgra[1] << 8) | bgra[0];
}

int vx_queued(Player *p) { return p->sound ? (int)SDL_GetQueuedAudioSize(p->sound) : -1; }

void vx_silence(Player *p) {
    if (p->sound)
        SDL_ClearQueuedAudio(p->sound);
    if (p->opus) {
        opus_decoder_destroy(p->opus);
        p->opus = NULL;
    }
}

int vx_audio(Player *p, const uint8_t *packet, int size, int opus) {
    if (!p->sound)
        return -1;
    int16_t pcm[STEREO_SAMPLES * 2];
    if (opus) {
        if (!p->opus)
            p->opus = opus_decoder_create(48000, 2, NULL);
        if (!p->opus || size <= 0 || size > 1276 ||
            opus_decode(p->opus, packet, size, pcm, STEREO_SAMPLES, 0) != STEREO_SAMPLES)
            return -1;
        packet = (const uint8_t *)pcm;
    } else if (size != AUDIO_BYTES)
        return -1;
    if (SDL_GetQueuedAudioSize(p->sound) > AUDIO_BYTES * 7)
        return 1;
    return SDL_QueueAudio(p->sound, packet, AUDIO_BYTES);
}

/* SDL stays on the main thread. Forward only physical codes and numeric
 * device state, never window names, device identifiers or typed text. */
static void find_pad(Player *p) {
    for (int i = 0; !p->pad && i < SDL_NumJoysticks(); ++i) {
        if (SDL_IsGameController(i))
            p->pad = SDL_GameControllerOpen(i);
    }
}

void vx_controllers(Player *p) {
    if (p->window && !SDL_InitSubSystem(SDL_INIT_GAMECONTROLLER))
        find_pad(p);
}

int vx_pad(Player *p, int flight, int *values) {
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

void vx_show(Player *p) {
    if (p->window)
        SDL_ShowWindow(p->window);
}

int vx_focused(Player *p) {
    return p->window && (SDL_GetWindowFlags(p->window) & SDL_WINDOW_INPUT_FOCUS);
}

int vx_fullscreen(Player *p) {
    int full = SDL_GetWindowFlags(p->window) & SDL_WINDOW_FULLSCREEN;
    return SDL_SetWindowFullscreen(p->window, full ? 0 : SDL_WINDOW_FULLSCREEN_DESKTOP);
}

void vx_title(Player *p, const char *text) {
    if (p->window)
        SDL_SetWindowTitle(p->window, text);
}

int vx_relative(int locked) { return SDL_SetRelativeMouseMode(locked ? SDL_TRUE : SDL_FALSE); }

int vx_poll(Player *p, int *values) {
    SDL_Event event;
    while (SDL_PollEvent(&event)) {
        switch (event.type) {
        case SDL_KEYDOWN:
        case SDL_KEYUP:
            if (event.key.repeat)
                break;
            values[0] = event.key.keysym.scancode;
            values[1] = event.type == SDL_KEYDOWN;
            return 1;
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
