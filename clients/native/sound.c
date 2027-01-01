/* One 48 kHz stereo output. Follow the host's clock without clicks or growing delay. */
#include "media.h"
#include <math.h>
#include <string.h>

enum { PHASES = 256, RATE = 48, SMALLEST = 15, LARGEST = 80 };
static float taps[PHASES + 1][TAPS];

/* A Kaiser-windowed sinc. Phase zero passes each sample through unchanged. */
static double bessel(double x) {
    double sum = 1, term = 1;
    for (int k = 1; k < 24; k++) {
        term *= x / (2 * k);
        sum += term * term;
    }
    return sum;
}

static void prepare(void) {
    if (taps[0][TAPS / 2 - 1] != 0)
        return;
    const double pi = 3.14159265358979323846, beta = 7;
    for (int p = 0; p <= PHASES; p++)
        for (int i = 0; i < TAPS; i++) {
            double x = i - (TAPS / 2 - 1) - (double)p / PHASES, edge = x / (TAPS / 2.);
            double window = fabs(edge) >= 1 ? 0 : bessel(beta * sqrt(1 - edge * edge)) / bessel(beta);
            taps[p][i] = (float)(window * (x == 0 ? 1 : sin(pi * x) / (pi * x)));
        }
}

static int loud(const int16_t *pcm) {
    for (int i = 0; i < STEREO_SAMPLES * 2; i += 14)
        if (pcm[i] > 16 || pcm[i] < -16)
            return 1;
    return 0;
}

/* Turn one block into 475 to 486 samples. The two devices have separate
 * clocks, and a burst after a pause fills the queue. Play up to 1% faster or
 * slower until the queue returns to its cushion. Report the silence needed
 * ahead of a new sound so that a late packet does not interrupt it. */
API int vx_mix(Player *p, const int16_t *pcm, int queued, int64_t now, int16_t *out, int *lead) {
    Resampler *m = &p->mix;
    prepare();
    if (!m->cushion) {
        m->cushion = SMALLEST;
        m->late = now - 1000;
    }
    *lead = 0;
    if (!queued) {
        // The host sends nothing while a game is silent. Only a gap inside
        // audible sound means that packets arrived late.
        if (m->warm && m->loud) {
            m->cushion = now - m->late < 300 ? SDL_min(LARGEST, m->cushion * 1.6) : SMALLEST;
            m->late = now;
        }
        *lead = (int)(m->cushion * RATE);
        m->level = m->cushion;
        m->expected = 0;
        m->phase = 0;
        memset(m->history, 0, sizeof(m->history));
    } else
        m->level += ((double)queued / RATE - m->level) * .02;
    m->warm = 1;
    m->loud = loud(pcm);
    double error = m->level - m->cushion, step = 1;
    // Correct from 4 ms of error until it falls below 1 ms.
    if (fabs(error) > 4)
        m->expected = 1;
    else if (fabs(error) < 1)
        m->expected = 0;
    if (m->expected)
        step += SDL_max(-.01, SDL_min(.01, error * .0005));
    memcpy(m->history + TAPS * 2, pcm, AUDIO_BYTES);
    int count = 0;
    double at = m->phase;
    for (; at < STEREO_SAMPLES; at += step, count++) {
        int whole = (int)at, row = (int)((at - whole) * PHASES);
        float between = (float)((at - whole) * PHASES - row);
        const int16_t *from = m->history + (whole + 1) * 2;
        float left = 0, right = 0;
        for (int i = 0; i < TAPS; i++) {
            float c = taps[row][i] + (taps[row + 1][i] - taps[row][i]) * between;
            left += c * from[i * 2];
            right += c * from[i * 2 + 1];
        }
        float gain = p->volume / 100.f;
        out[count * 2] = (int16_t)lrintf(SDL_max(-32768.f, SDL_min(32767.f, left * gain)));
        out[count * 2 + 1] = (int16_t)lrintf(SDL_max(-32768.f, SDL_min(32767.f, right * gain)));
    }
    m->phase = at - STEREO_SAMPLES;
    memmove(m->history, m->history + STEREO_SAMPLES * 2, TAPS * 2 * sizeof(int16_t));
    return count;
}

API int vx_cushion(Player *p) { return (int)p->mix.cushion; }
API void vx_volume(Player *p, int percent) { p->volume = SDL_max(0, SDL_min(100, percent)); }

/* NULL selects the system's default output and follows it when it changes. */
API int vx_sound(Player *p, const char *device) {
    sound_close(p);
    if (SDL_InitSubSystem(SDL_INIT_AUDIO))
        return -1;
    SDL_AudioSpec spec = {.freq = 48000, .format = AUDIO_S16SYS, .channels = 2, .samples = 256};
    p->sound = SDL_OpenAudioDevice(device, 0, &spec, NULL, 0);
    if (!p->sound) {
        SDL_QuitSubSystem(SDL_INIT_AUDIO);
        return -1;
    }
    SDL_PauseAudioDevice(p->sound, 0);
    return 0;
}

void sound_close(Player *p) {
    if (!p->sound)
        return;
    SDL_CloseAudioDevice(p->sound);
    p->sound = 0;
    SDL_QuitSubSystem(SDL_INIT_AUDIO);
}

/* A name from this computer's own list, for its own settings page. */
API const char *vx_sound_name(Player *p, int index) {
    (void)p;
    return index >= 0 && index < SDL_GetNumAudioDevices(0) ? SDL_GetAudioDeviceName(index, 0) : NULL;
}

API int vx_queued(Player *p) { return p->sound ? (int)SDL_GetQueuedAudioSize(p->sound) : -1; }

API void vx_silence(Player *p) {
    if (p->sound)
        SDL_ClearQueuedAudio(p->sound);
    if (p->opus)
        opus_decoder_destroy(p->opus);
    p->opus = NULL;
    memset(&p->mix, 0, sizeof(p->mix));
}

API int vx_audio(Player *p, const uint8_t *packet, int size, int opus) {
    static const int16_t silence[LARGEST * RATE * 2];
    if (!p->sound)
        return -1;
    int16_t pcm[STEREO_SAMPLES * 2], out[(STEREO_SAMPLES + 16) * 2];
    if (opus) {
        if (!p->opus)
            p->opus = opus_decoder_create(48000, 2, NULL);
        if (!p->opus || size <= 0 || size > 1276 ||
            opus_decode(p->opus, packet, size, pcm, STEREO_SAMPLES, 0) != STEREO_SAMPLES)
            return -1;
    } else if (size != AUDIO_BYTES)
        return -1;
    else
        memcpy(pcm, packet, AUDIO_BYTES);
    int queued = (int)SDL_GetQueuedAudioSize(p->sound) / 4, lead;
    if (queued > RATE * SDL_max(70, (int)p->mix.cushion + 40))
        return 1;
    int count = vx_mix(p, pcm, queued, (int64_t)SDL_GetTicks64(), out, &lead);
    if (lead && SDL_QueueAudio(p->sound, silence, lead * 4))
        return -1;
    return SDL_QueueAudio(p->sound, out, count * 4);
}
