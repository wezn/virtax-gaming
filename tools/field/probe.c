/* Build only in a private field checkout. The viewer owns the frame,
 * SDL objects and window. Only numbers leave this translation unit. */
#include "../../clients/native/media.c"

/* The mixer can prepend silence or resample. Observe the mixed output at
 * the actual SDL queue, in the same thread as Playback.audio. The value
 * is a software schedule. It excludes the device and speaker. */
static _Thread_local int onset = -1;

static int field_queue(SDL_AudioDeviceID device, const void *data, Uint32 bytes) {
    const int16_t *pcm = data;
    onset = -1;
    for (Uint32 i = 0; i < bytes / 4; i++) {
        if (pcm[2 * i] < -64 || pcm[2 * i] > 64) {
            onset = (int)(SDL_GetQueuedAudioSize(device) / 4 + i);
            break;
        }
    }
    return SDL_QueueAudio(device, data, bytes);
}

#define SDL_QueueAudio field_queue
#include "../../clients/native/sound.c"
#undef SDL_QueueAudio

API int vx_field_onset(void) { return onset; }

int vx_field_info(Player *p, int *out) {
    AVFrame *frame = p->hardware == AV_PIX_FMT_NONE ? p->decoded : p->download;
    if (!frame || !frame->data[0])
        return -1;
    out[0] = -1;
    out[1] = 0;
    out[2] = frame->format == AV_PIX_FMT_NV12 ? 1 : frame->format == AV_PIX_FMT_YUV420P ? 2 : 0;
    out[3] = p->width;
    out[4] = p->height;
    if (!out[2] || p->width != 1920 || p->height != 1080)
        return 0;

    /* The optional Range calibration strip includes black and white
     * references. Never interpret the unmarked sky as a frame number. */
    const unsigned char *line = frame->data[0] + 8 * frame->linesize[0];
    int valid = line[200] < 60 && line[216] > 190, serial = 0;
    for (int i = 0; i < 8; ++i) {
        unsigned char level = line[72 + 16 * i];
        if (level >= 60 && level <= 190)
            valid = 0;
        serial |= (level > 190) << i;
    }
    out[0] = valid ? serial : -1;
    out[1] = frame->data[0][75 * frame->linesize[0] + 690] > 120;
    return 0;
}

API void vx_field_raise(Player *p) {
    if (p->window)
        SDL_RaiseWindow(p->window);
}

/* SDL lists the primary display first. Both viewers must fill that one. */
API int vx_field_place(Player *p) {
    if (!p->window)
        return -1;
    SDL_SetWindowPosition(p->window, SDL_WINDOWPOS_CENTERED_DISPLAY(0),
                          SDL_WINDOWPOS_CENTERED_DISPLAY(0));
    vx_field_raise(p);
    return SDL_SetWindowFullscreen(p->window, SDL_WINDOW_FULLSCREEN_DESKTOP);
}

int vx_field_display(Player *p, int *out) {
    SDL_DisplayMode mode;
    int display = p->window ? SDL_GetWindowDisplayIndex(p->window) : -1;
    if (display < 0 || SDL_GetCurrentDisplayMode(display, &mode))
        return -1;
    out[0] = mode.refresh_rate;
    out[3] = display;
    if (!(SDL_GetWindowFlags(p->window) & SDL_WINDOW_FULLSCREEN))
        return -1;
    if (p->renderer)
        return SDL_GetRendererOutputSize(p->renderer, &out[1], &out[2]);
    SDL_GL_GetDrawableSize(p->window, &out[1], &out[2]);
    return out[1] > 0 && out[2] > 0 ? 0 : -1;
}
