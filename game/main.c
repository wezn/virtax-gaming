// Neon Quay. Each accepted command finishes on a stable simulation tick.
#define _GNU_SOURCE
#include "platform.h"
#include <dlfcn.h>
#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>

enum { Start = 112, Gate = 376, End = 532, Cells = 128 * 64 };
enum { Ready, Moving, Blocked, Cleared, Jumping };
typedef struct {
    GLuint name, fb;
} Surface;
static Surface ocean[2], screen;
static GLuint tide, quay, city, deck;
static int tick, x = Start, mode, age, wind, lastPower, impulses;
static uint64_t nonce, fieldHash;
static volatile sig_atomic_t exiting;
static const char *renderer;
static bool quick;
static void *patch;

static int discrete(int from, int to) {
    (void)from;
    return to >= Gate - 10 && to <= Gate + 10;
}
static int (*blocks)(int, int) = discrete;

static const char *vertex =
    "#version 330 core\n"
    "void main(){vec2 "
    "p=vec2(float(gl_VertexID==1),float(gl_VertexID==2));gl_Position=vec4(p*4.-1.,0.,1.);}";
static void check(const char *stage) {
    GLenum e = glGetError();
    if (e) {
        fprintf(stderr, "GL error 0x%x at %s\n", e, stage);
        exit(1);
    }
}
static void load(const char *file, void *dest, size_t n, bool exact) {
    FILE *in = fopen(file, "rb");
    if (!in)
        fatal(file);
    size_t got = fread(dest, 1, n, in);
    if (!got || (exact && got != n) || fgetc(in) != EOF)
        fatal(file);
    fclose(in);
}
static GLuint shader(GLenum type, const char *source) {
    GLuint obj = glCreateShader(type);
    glShaderSource(obj, 1, &source, NULL);
    glCompileShader(obj);
    GLint ok;
    glGetShaderiv(obj, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char err[4096] = {0};
        glGetShaderInfoLog(obj, sizeof(err), NULL, err);
        fatal(err);
    }
    return obj;
}
static GLuint program(const char *path) {
    char source[32769] = {0};
    load(path, source, sizeof(source) - 1, false);
    GLuint vert = shader(GL_VERTEX_SHADER, vertex), frag = shader(GL_FRAGMENT_SHADER, source);
    GLuint id = glCreateProgram();
    glAttachShader(id, vert);
    glAttachShader(id, frag);
    glLinkProgram(id);
    glDeleteShader(vert);
    glDeleteShader(frag);
    GLint ok;
    glGetProgramiv(id, GL_LINK_STATUS, &ok);
    if (!ok) {
        char err[4096] = {0};
        glGetProgramInfoLog(id, sizeof(err), NULL, err);
        fatal(err);
    }
    return id;
}
static GLuint texture(int w, int h, bool integers, const void *pixels) {
    GLuint tex;
    glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexImage2D(GL_TEXTURE_2D, 0, integers ? GL_RGBA8UI : GL_RGBA8, w, h, 0,
                 integers ? GL_RGBA_INTEGER : GL_RGBA, GL_UNSIGNED_BYTE, pixels);
    return tex;
}
static Surface surface(int w, int h, bool integers) {
    Surface s = {.name = texture(w, h, integers, NULL)};
    glGenFramebuffers(1, &s.fb);
    glBindFramebuffer(GL_FRAMEBUFFER, s.fb);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, s.name, 0);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE)
        fatal("incomplete framebuffer");
    return s;
}
static void input(GLuint prog, const char *uniform, int unit, GLuint tex) {
    glActiveTexture(GL_TEXTURE0 + unit);
    glBindTexture(GL_TEXTURE_2D, tex);
    glUniform1i(glGetUniformLocation(prog, uniform), unit);
}
static void clear_ocean(void) {
    const GLuint calm[] = {128, 128, 0, 255};
    for (int i = 0; i < 2; i++) {
        glBindFramebuffer(GL_FRAMEBUFFER, ocean[i].fb);
        glClearBufferuiv(GL_COLOR, 0, calm);
    }
}
static void init(void) {
    GLuint vao;
    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glDisable(GL_DITHER);
    tide = program("tide.frag");
    quay = program("quay.frag");
    uint8_t *atlas = malloc(W * H * 2);
    if (!atlas)
        fatal("atlas allocation");
    load("quay.atlas", atlas, W * H * 2, true);
    city = texture(W / 2, H / 2, false, atlas);
    deck = texture(W / 2, H / 2, false, atlas + W * H);
    free(atlas);
    for (int i = 0; i < 2; i++)
        ocean[i] = surface(128, 64, true);
    screen = surface(W, H, false);
    clear_ocean();
    check("init");
}
static void advance(int impulse) {
    glViewport(0, 0, 128, 64);
    glBindFramebuffer(GL_FRAMEBUFFER, ocean[1 - (tick & 1)].fb);
    glUseProgram(tide);
    input(tide, "prior", 0, ocean[tick & 1].name);
    glUniform1i(glGetUniformLocation(tide, "tick"), tick);
    glUniform1i(glGetUniformLocation(tide, "splash"), impulse);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    tick++;
}
// Read back for diagnostics at the boundary, never to reconstruct a texture.
static void probe(void) {
    uint8_t cells[Cells][4];
    glBindFramebuffer(GL_READ_FRAMEBUFFER, ocean[tick & 1].fb);
    glReadPixels(0, 0, 128, 64, GL_RGBA_INTEGER, GL_UNSIGNED_BYTE, cells);
    fieldHash = digest(cells, sizeof(cells));
    if (mode == Ready) {
        // Quantise the height and foam at the takeoff zone. Clearing the surface
        // changes the available thrust even at identical CPU positions.
        int h = (int)cells[28 * 128 + 61][0] - 128;
        int foam = cells[28 * 128 + 61][2];
        wind = (h + foam / 4 - 145) / 54;
    }
    explicit_bzero(cells, sizeof(cells));
    check("sampling current");
}
static void uniform(const char *name, int value) {
    glUniform1i(glGetUniformLocation(quay, name), value);
}
static void draw(void) {
    glBindFramebuffer(GL_FRAMEBUFFER, screen.fb);
    glViewport(0, 0, W, H);
    glUseProgram(quay);
    input(quay, "skyline", 0, city);
    input(quay, "docks", 1, deck);
    input(quay, "tide", 2, ocean[tick & 1].name);
    uniform("tick", tick);
    uniform("actor", x);
    uniform("mode", mode);
    uniform("age", age);
    uniform("wind", wind);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    present(screen.fb);
    check("drawing");
}
static void animate(void) {
    if (quick)
        return;
    draw();
    usleep(30000);
}
static int speed(int power) { return 11 + power / 5 + wind; }
// Headless assertion sweep and live play share the actual collision loop.
static bool dash(int power, bool play) {
    int pos = Start;
    while (pos < End) {
        int next = pos + speed(power);
        if (blocks(pos, next)) {
            if (play) {
                x = Gate - 10;
                mode = Blocked;
                advance(0);
            }
            return false;
        }
        pos = next;
        if (play) {
            x = pos > End ? End : pos;
            mode = Moving;
            advance(0);
            if (x < End)
                animate();
        }
    }
    if (play)
        mode = Cleared;
    return true;
}
static void settle(void) {
    for (age = 0; age < 6; age++) {
        advance(0);
        animate();
    }
    probe();
    draw();
}
static const char *apply(const char *op, int val) {
    if (!strcmp(op, "status")) {
        probe();
        return NULL;
    }
    if (!strcmp(op, "jump") && mode != Ready) {
        int prior = mode;
        mode = Jumping;
        for (age = 0; age <= 16; age++) {
            advance(age == 0 ? 4 : 0);
            animate();
        }
        mode = prior;
        probe();
        draw();
        return NULL;
    }
    if (mode != Ready)
        return "This attempt has finished.";
    if (!strcmp(op, "patch")) {
        if (!patch) {
            patch = dlopen("./gate.so", RTLD_NOW | RTLD_LOCAL);
            if (!patch)
                return "No compatible patch.";
            int (*test)(int, int) = dlsym(patch, "gate_blocks");
            if (!test) {
                dlclose(patch);
                patch = NULL;
                return "Missing gate_blocks.";
            }
            blocks = test;
        }
    } else if (!strcmp(op, "pulse")) {
        if (impulses >= 6)
            return "Start a new round to change the tide again.";
        impulses++;
        for (int j = 0; j < 10; j++) {
            advance(j ? 0 : impulses + 1);
            if (j % 2 == 0)
                animate();
        }
        probe();
        draw();
    } else if (!strcmp(op, "reset-field")) {
        clear_ocean();
        probe();
        draw();
    } else if (!strcmp(op, "dash") && val >= 10 && val <= 100 && val % 5 == 0) {
        probe(); // Sample the restored GL texture before accepting the input.
        lastPower = val;
        dash(val, true);
        settle();
    } else
        return "Unsupported command.";
    return NULL;
}

static void reply(unsigned long long seq, const char *error) {
    FILE *out = fopen("reply.next", "w");
    if (!out)
        fatal("reply");
    int mask = 0;
    for (int i = 0; i < 19; i++)
        if (dash(10 + i * 5, false))
            mask |= 1 << i;
    fprintf(out,
            "{\"seq\":%llu,\"error\":\"%s\",\"nonce\":\"%016" PRIx64 "\",\"pid\":%d,"
            "\"renderer\":\"%s\",\"tick\":%d,\"actor\":%d,\"wind\":%d,\"power\":%d,"
            "\"field\":\"%016" PRIx64
            "\",\"outcome\":\"%s\",\"rule\":\"%s\",\"leaks\":%d,\"pulses\":%d,"
            "\"display_crc32\":%" PRIu32 "}\n",
            seq, error ? error : "", nonce, getpid(), renderer, tick, x, wind, lastPower, fieldHash,
            mode == Ready     ? "ready"
            : mode == Cleared ? "escaped"
                              : "blocked",
            patch ? "swept" : "discrete", mask, impulses, display_crc32());
    if (fclose(out) || rename("reply.next", "reply"))
        fatal("reply publish");
}
static void stop(int unused) {
    (void)unused;
    exiting = 1;
}
int main(int argc, char **argv) {
    bool local = argc == 2 && !strcmp(argv[1], "--software");
    if (!local && (argc != 2 || strcmp(argv[1], "--virtax")))
        fatal("choose --software or --virtax");
    bool fast = local && getenv("QUAY_FAST") != NULL;
    unsigned long replay =
        local && getenv("QUAY_REPLAY") ? strtoul(getenv("QUAY_REPLAY"), NULL, 10) : 0;
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    if (getrandom(&nonce, sizeof(nonce), 0) != sizeof(nonce))
        fatal("randomness");
    renderer = open_graphics(local);
    fprintf(stderr, "Neon Quay on %s\n", renderer);
    init();
    for (int i = 0; i < 18; i++)
        advance(i == 0 ? 1 : 0);
    probe();
    draw();
    reply(0, NULL);
    unsigned long long last = 0;
    while (!exiting) {
        FILE *in = fopen("request", "r");
        if (!in) {
            usleep(6000);
            continue;
        }
        unsigned long long id = 0;
        int val = 0;
        char name[24] = {0};
        int count = fscanf(in, "%llu %23s %d", &id, name, &val);
        fclose(in);
        unlink("request");
        if (count < 2 || id <= last)
            continue;
        last = id;
        quick = fast || id <= replay;
        const char *error = apply(name, val);
        reply(id, error);
    }
    close_graphics();
    return 0;
}
