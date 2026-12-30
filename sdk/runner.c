// Compile this file, game/platform.c and your own game into a single native executable.
#define _GNU_SOURCE
#include "moment.h"
#include "platform.h"
#include <errno.h>
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t stopping;
static uint64_t nonce;
static uint32_t variant;
static unsigned tick;
static GLuint target;
static const char *renderer;

static void stop(int ignored) {
    (void)ignored;
    stopping = 1;
}

static void make_target(void) {
    GLuint buffer;
    glGenRenderbuffers(1, &buffer);
    glBindRenderbuffer(GL_RENDERBUFFER, buffer);
    glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, W, H);
    glGenFramebuffers(1, &target);
    glBindFramebuffer(GL_FRAMEBUFFER, target);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, buffer);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE)
        fatal("screen");
}

#ifdef MOMENT_WINDOW
GLuint renew_window_target(void) {
    renderer = renew_graphics();
    make_target();
    return target;
}
#endif

static void frame(float fraction) {
    glBindFramebuffer(GL_FRAMEBUFFER, target);
    glViewport(0, 0, W, H);
    moment_draw(fraction);
    present(target);
    if (glGetError() != GL_NO_ERROR)
        fatal("OpenGL error in game");
}

// Use the same short move duration on fast and slow renderers. A missed
// deadline skips a pose, never an input or the exact final draw.
#ifndef MOMENT_ANIMATION_STEPS
#define MOMENT_ANIMATION_STEPS 9
#endif
static void animate(void) {
    enum { steps = MOMENT_ANIMATION_STEPS };
    struct timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int i = 1; i < steps; i++) {
        struct timespec due = start;
        due.tv_nsec += i * 1000000000L / 60;
        due.tv_sec += due.tv_nsec / 1000000000L;
        due.tv_nsec %= 1000000000L;
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (now.tv_sec > due.tv_sec || (now.tv_sec == due.tv_sec && now.tv_nsec >= due.tv_nsec))
            continue;
        frame((float)i / steps);
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &due, NULL) == EINTR && !stopping)
            ;
    }
}

static void respond(unsigned long long seq) {
    const MomentState s = moment_inspect();
    if (glGetError() != GL_NO_ERROR)
        fatal("OpenGL error inspecting game");
    FILE *file = fopen("reply.next", "w");
    if (!file)
        fatal("status file");
    fprintf(file,
            "{\"seq\":%llu,\"error\":\"\",\"nonce\":\"%016" PRIx64 "\",\"pid\":%d,"
            "\"renderer\":\"%s\",\"variant\":%" PRIu32
            ",\"tick\":%u,\"score\":%d,\"field\":\"%016" PRIx64 "\",\"outcome\":\"%s\","
            "\"display_crc32\":%" PRIu32,
            seq, nonce, getpid(), renderer, variant, tick, s.score, s.fingerprint,
            s.phase == MOMENT_PLAYING ? "ready"
            : s.phase == MOMENT_WON   ? "won"
                                      : "over",
            display_crc32());
#ifdef MOMENT_TAPS
    int w, h;
    moment_window_size(&w, &h);
    fprintf(file, ",\"window_size\":[%d,%d]", w, h);
#endif
    fputs("}\n", file);
    if (fclose(file) || rename("reply.next", "reply"))
        fatal("status publish");
}

int main(int argc, char **argv) {
    bool local = argc >= 2 && !strcmp(argv[1], "--software");
    if ((argc != 2 && argc != 4) || (!local && strcmp(argv[1], "--virtax")))
        fatal("select --software or --virtax");
    unsigned long skip = local && getenv("QUAY_REPLAY") ? strtoul(getenv("QUAY_REPLAY"), NULL, 10) : 0;
    if (local && getenv("QUAY_FAST"))
        skip = ~0UL;
    signal(SIGINT, stop);
    signal(SIGTERM, stop);
    struct {
        uint64_t nonce;
        uint32_t variant;
    } seed;
    if (getrandom(&seed, sizeof(seed), 0) != sizeof(seed))
        fatal("entropy");
    nonce = seed.nonce;
    variant = local ? 0x07121978u : seed.variant;
    explicit_bzero(&seed, sizeof(seed));
    // Only a local replay command can select the initial game variant.
    // The per-process identity remains fresh, even for identical test inputs.
    if (argc == 4) {
        if (strcmp(argv[2], "--variant") || !*argv[3] || strlen(argv[3]) > 10 ||
            strspn(argv[3], "0123456789") != strlen(argv[3]))
            fatal("invalid variant");
        uintmax_t requested = strtoumax(argv[3], NULL, 10);
        if (requested > UINT32_MAX)
            fatal("variant out of range");
        variant = (uint32_t)requested;
    }
    renderer = open_graphics(local);
    make_target();
    moment_start(variant);
    frame(1);
    respond(0);
    unsigned long long last = 0;
    while (!stopping) {
        FILE *request = fopen("request", "r");
        if (!request) {
            usleep(6000);
            continue;
        }
        unsigned long long seq = 0;
        char op[24] = {0};
#ifdef MOMENT_TAPS
        // Two 720p pixel indices fit in 40 bits.
        long long val = 0;
        int count = fscanf(request, "%llu %23s %lld", &seq, op, &val);
#else
        int val = 0;
        int count = fscanf(request, "%llu %23s %d", &seq, op, &val);
#endif
        fclose(request);
        unlink("request");
        if (count != 3 || seq <= last)
            continue;
        last = seq;
        if (!strcmp(op, "move") && val >= 1 && val <= 6) {
            moment_action((unsigned)val);
#ifdef MOMENT_TAPS
        } else if (!strcmp(op, "tap") && val >= 0 && val < W * H) {
            moment_tap((unsigned)val % W, (unsigned)val / W);
        } else if (!strcmp(op, "drag") && val >= 0 && val < 1LL * W * H * W * H) {
            unsigned from = (unsigned)(val / (W * H)), to = (unsigned)(val % (W * H));
            moment_drag(from % W, from / W, to % W, to / W);
#endif
        } else if (!strcmp(op, "status")) {
            respond(seq);
            continue;
        } else
            fatal("unsupported action");
        tick++;
        if (seq > skip)
            animate();
        frame(1);
        respond(seq);
    }
    close_graphics();
    return 0;
}
