/* Shared by the decoder, presenters, sound and input. Nothing here crosses the ABI. */
#ifndef VIRTAX_MEDIA_H
#define VIRTAX_MEDIA_H
#include <SDL.h>
#include <libavcodec/avcodec.h>
#include <opus.h>
#include <stdint.h>

#ifdef _WIN32
#define API __declspec(dllexport)
#else
#define API __attribute__((visibility("default")))
#endif

enum { SURFACE, RENDERER, OPENGL };
enum { STEREO_SAMPLES = 480, AUDIO_BYTES = STEREO_SAMPLES * 4, TAPS = 16 };

typedef struct Gl Gl;
typedef struct {
    double phase, level, cushion;
    int64_t expected, late;
    int warm, loud;
    int16_t history[(TAPS + STEREO_SAMPLES) * 2];
} Resampler;

typedef struct {
    AVCodecContext *codec;
    AVPacket *packet;
    AVFrame *decoded, *download, *reduced;
    enum AVPixelFormat hardware;
    int matrix; // AV1 only. Negative until read for an affected decoder.
    int width, height, fresh;
    struct SwsContext *convert;
    SDL_Surface *surface;
    SDL_Window *window;
    SDL_Renderer *renderer;
    SDL_Texture *texture, *panel;
    Gl *gl;
    int target, vsync, show_ui, show_video, lost;
    uint8_t *ui; // The last full panel, kept to rebuild a lost device.
    int ui_width, ui_height;
    SDL_GameController *pad;
    SDL_AudioDeviceID sound;
    OpusDecoder *opus;
    Resampler mix;
    int volume, systems, typing;
    char text[1025];
} Player;

typedef struct {
    int64_t packet_us, decode_us, download_us, upload_us, draw_us, present_us;
    int packet_bytes, downloaded_bytes, uploaded_bytes, converted_bytes, lamp, hardware;
} Timing;

/* A picture in CPU memory. Depth 10 samples are aligned to bit 0 or bit 6. */
static inline int is_deep(const AVFrame *f) {
    return f->format == AV_PIX_FMT_YUV420P10LE || f->format == AV_PIX_FMT_P010LE;
}
static inline int is_paired(const AVFrame *f) {
    return f->format == AV_PIX_FMT_NV12 || f->format == AV_PIX_FMT_P010LE;
}

/* macOS only. A decoded surface that OpenGL reads in place. Elsewhere there is never one. */
int surface_depth(const AVFrame *f); // 8, 10, or zero when it has to be copied.
int surface_bind(const AVFrame *f, int plane);
int surface_sample(const AVFrame *f, int x, int y);

AVFrame *picture(Player *p);
SDL_Rect fit(int w, int h, int width, int height);
void sound_close(Player *p);
API int vx_sound(Player *p, const char *device);

Gl *gl_open(Player *p, int *software);
void gl_close(Player *p);
void gl_forget(Player *p);
int gl_shares(Player *p, const AVFrame *frame);
int gl_draw(Player *p, const AVFrame *frame, Timing *t);
int gl_panel(Player *p, int x, int y, int w, int h);
int gl_read(Player *p, int x, int y, int w, int h, uint8_t *rgba);
#endif
