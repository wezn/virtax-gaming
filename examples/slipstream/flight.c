// Slipstream. Simulation, controls and the entire world run in the guest.
#define _GNU_SOURCE
#include "flight_state.h"
#include "platform.h"
#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}
static GLuint shader(GLenum type, const char *source, const char *define) {
    GLuint id = glCreateShader(type);
    if (define) {
        // A #version line must stay first.
        const char *body = strchr(source, '\n') + 1;
        const char *parts[] = {source, define, body};
        const GLint sizes[] = {body - source, strlen(define), strlen(body)};
        glShaderSource(id, 3, parts, sizes);
    } else {
        glShaderSource(id, 1, &source, NULL);
    }
    glCompileShader(id);
    GLint ok;
    glGetShaderiv(id, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[4096];
        glGetShaderInfoLog(id, sizeof log, NULL, log);
        fatal(log);
    }
    return id;
}
static GLuint program(const char *source, const char *define) {
    GLuint id = glCreateProgram();
    glAttachShader(
        id, shader(GL_VERTEX_SHADER,
                   "#version 330 core\nvoid "
                   "main(){gl_Position=vec4((gl_VertexID==1)?3.:-1.,(gl_VertexID==2)?3.:-1.,0.,1.);}",
                   NULL));
    glAttachShader(id, shader(GL_FRAGMENT_SHADER, source, define));
    glLinkProgram(id);
    GLint linked;
    glGetProgramiv(id, GL_LINK_STATUS, &linked);
    if (!linked)
        fatal("link");
    return id;
}
// Weather along the course, in the order of the bits in --effects. The
// names and their order are part of tools/launcher/flight_shared.py.
enum { EFFECTS = 2 };
static const struct {
    const char *define;
    unsigned from, until;
} weather[EFFECTS] = {{"#define AURORA\n", 4, 9}, {"#define TEMPEST\n", 12, 18}};
static float clamp(float a, float lo, float hi) { return fminf(hi, fmaxf(lo, a)); }
static void scene(GLuint prog, float x, float y, float z, float vx, float vy, float flash, float speed,
                  uint32_t frame) {
    glUniform4f(glGetUniformLocation(prog, "flight"), x, y, z, vx * .019);
    glUniform4f(glGetUniformLocation(prog, "state"), flash, speed, frame & 65535, vy);
    glUniform2f(glGetUniformLocation(prog, "screen"), W, H);
    glDrawArrays(GL_TRIANGLES, 0, 3);
}
static void draw(GLuint prog, GLuint fbo, float x, float y, float z, float vx, float vy, float flash,
                 float speed, uint32_t frame) {
    scene(prog, x, y, z, vx, vy, flash, speed, frame);
    present(fbo);
}

int main(int argc, char **argv) {
    const int preview = argc > 1 && !strcmp(argv[1], "--preview");
    const int library =
        (argc == 3 || argc == 5) && !strcmp(argv[1], "--virtax") && !strcmp(argv[2], "--library");
    // The host lists the variants to compile before the opening frame.
    const int effects = library && argc == 5 && !strcmp(argv[3], "--effects");
    const unsigned warm = effects ? strtoul(argv[4], NULL, 10) & ((1u << EFFECTS) - 1) : 0;
    const char *renderer = open_graphics(preview);
    FILE *file = fopen("flight.frag", "r");
    if (!file)
        fatal("shader");
    static char source[32768];
    if (!fread(source, 1, sizeof source - 1, file))
        fatal("empty shader");
    fclose(file);
    GLuint prog = program(source, NULL), vao, tex, fbo;
    glUseProgram(prog);
    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, W, H, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glGenFramebuffers(1, &fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex, 0);
    glViewport(0, 0, W, H);
    int server = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    struct sockaddr_in addr = {
        .sin_family = AF_INET, .sin_port = htons(4731), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (bind(server, (void *)&addr, sizeof addr) || listen(server, 1))
        fatal("input socket");
    // In the library the clean checkpoint includes the compiled program
    // and the first real scanout. No input connection exists at this point.
    struct flight race = start;
    int playing = preview, parked = 0;
    GLuint variants[EFFECTS] = {0};
    unsigned found = 0;
    for (int i = 0; i < EFFECTS; i++) {
        if (!(warm >> i & 1))
            continue;
        // Draw once so the driver finishes the pipeline. This picture is
        // never presented and the opening frame replaces it.
        variants[i] = program(source, weather[i].define);
        glUseProgram(variants[i]);
        scene(variants[i], 0, 5, weather[i].from * 55 + 20, 0, 0, 0, 0, 0);
        glFinish();
    }
    glUseProgram(prog);
    if (library)
        draw(prog, fbo, 0, 5, 0, 0, 0, 0, 0, 0);
    FILE *ready = fopen("reply", "w");
    if (!ready)
        fatal("ready");
    fprintf(ready, "%s", renderer);
    if (library)
        fputs(" (flight-save-v1)", ready);
    if (effects)
        fprintf(ready, " (library 4 effects %u)\n", warm);
    else
        fputs(library ? " (library 4)\n" : "\n", ready);
    fclose(ready);
    for (;;) {
        int fd = preview ? -1 : accept(server, NULL, NULL);
        if (!preview && fd < 0)
            fatal("accept");
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        // A viewer can leave or change video settings without restarting
        // this VM's race. The standalone viewer retains one race per link.
        if (!library) {
            race = start;
            playing = preview;
        }
        int keys = 0, hz = 60, review = 0, waiting = 0;
        double shown = now();
        double last = now(), deadline = last;
        // Little endian 32-bit sequence and held-key mask.
        uint32_t input[2] = {0}, acknowledged = 0;
        size_t used = 0;
        for (uint32_t frame = 1;; frame++) {
            double t = now();
            float dt = clamp(t - last, 0, .05);
            last = t;
            if (!preview)
                for (;;) {
                    // A newly connected viewer must verify the frozen flight
                    // before the first tick. No network time advances the race.
                    ssize_t n =
                        recv(fd, (char *)input + used, sizeof input - used, parked ? 0 : MSG_DONTWAIT);
                    if (n < 0) {
                        if (errno == EINTR)
                            continue;
                        if (errno == EAGAIN)
                            break;
                        goto done;
                    }
                    if (!n)
                        goto done;
                    used += n;
                    if (used == sizeof input) {
                        used = 0;
                        if (library && input[1] == FLIGHT_STATE) {
                            if (input[0] == FIRST_PICTURE && !parked) {
                                waiting = 0;
                                continue;
                            }
                            if (exchange_flight(fd, &race, input[0]))
                                goto done;
                            playing = race.elapsed > 0 && race.gates < 24;
                            parked = input[0] != PLAY;
                            if (parked)
                                goto done;
                            // Keep rendering this exact tick while the encoder
                            // starts. No race time is charged for reconnecting.
                            waiting = playing;
                            last = deadline = now();
                            dt = 0;
                            break;
                        }
                        if (parked)
                            goto done;
                        // The library can retime the guest without releasing
                        // any keys or overwriting the last real input ID.
                        if (library && input[1] == 0x80000000u) {
                            if (input[0] == 60 || input[0] == 90 || input[0] == 120)
                                hz = input[0];
                            continue;
                        }
                        // An offline builder compares each variant at a fixed
                        // place. The library never sends this record.
                        if (effects && input[1] == 0x80000001u) {
                            if (input[0] <= EFFECTS && !playing && !race.gates)
                                review = input[0];
                            continue;
                        }
                        acknowledged = input[0];
                        keys = input[1] & 63;
                        if (keys & 32) {
                            race = start;
                            playing = 1;
                        }
                        if (keys && race.gates < 24)
                            playing = 1;
                    }
                }
            if (playing && !waiting) {
                race.elapsed += dt;
                race.speed += ((keys & 16 ? 48 : 29) - race.speed) * fminf(1, dt * 4);
                race.vx += (((!!(keys & 2)) - (!!(keys & 1))) * 13 - race.vx) * fminf(1, dt * 10);
                race.vy += (((!!(keys & 4)) - (!!(keys & 8))) * 9 - race.vy) * fminf(1, dt * 10);
                race.x = clamp(race.x + race.vx * dt, -8, 8);
                race.y = clamp(race.y + race.vy * dt, 1.5, 10);
                race.z += dt * race.speed;
                race.flash *= expf(-dt * 4);
                if (race.z >= 55 * (race.gates + 1)) {
                    float dx = race.x - 5.6f * sinf(race.gates * 1.73f),
                          dy = race.y - (5 + 2.7f * sinf(race.gates * 2.37f));
                    int hit = dx * dx + dy * dy < 2.45f * 2.45f;
                    race.hits += hit;
                    race.hit_mask |= (unsigned)hit << race.gates;
                    race.flash = hit ? 1 : -1;
                    if (++race.gates == 24)
                        playing = 0;
                }
            }
            int active = playing ? 0 : review;
            for (int i = 0; effects && playing && i < EFFECTS; i++)
                if (race.gates >= weather[i].from && race.gates < weather[i].until)
                    active = i + 1;
            GLuint chosen = prog;
            double building = 0;
            unsigned built = 0;
            if (active) {
                GLuint *variant = &variants[active - 1];
                if (!*variant) {
                    building = now();
                    *variant = program(source, weather[active - 1].define);
                    found |= 1u << (active - 1);
                }
                chosen = *variant;
            }
            if (effects)
                glUseProgram(chosen);
            draw(chosen, fbo, race.x, race.y,
                 review && !playing ? weather[review - 1].from * 55 + 20 : race.z, race.vx, race.vy,
                 race.flash, race.speed, frame);
            if (preview)
                return 0;
            if (building) {
                // The driver may leave part of its work to the first draw.
                glFinish();
                built = (now() - building) * 1e6;
            }
            char row[200];
            int len = snprintf(row, sizeof row, "%u %u %u %u %d %d %d %d", frame & 65535, acknowledged,
                               race.gates, race.hits, (int)(race.speed * 3.6), playing, keys,
                               (int)(race.flash * 100));
            if (library)
                len += snprintf(row + len, sizeof row - len, " %u %u", race.hit_mask,
                                (unsigned)(race.elapsed * 1000));
            if (effects) {
                double at = now();
                len += snprintf(row + len, sizeof row - len, " %d %u %u %u", active, found, built,
                                (unsigned)((at - shown) * 1e6));
                shown = at;
            }
            row[len++] = '\n';
            if (send(fd, row, len, MSG_NOSIGNAL) != len)
                break;
            deadline += 1. / hz;
            double delay = deadline - now();
            if (delay > 0 && library && !playing && race.gates == 0) {
                // Wake an idle flight on its first control. Keep fixed pacing
                // for the race and for the standalone viewer.
                struct pollfd control = {.fd = fd, .events = POLLIN};
                struct timespec remaining = {.tv_nsec = (long)(delay * 1e9)};
                if (ppoll(&control, 1, &remaining, NULL) != 0)
                    deadline = now();
            } else if (delay > 0) {
                usleep(delay * 1e6);
            } else if (delay < -.02) {
                deadline = now();
            }
        }
    done:
        close(fd);
    }
}
