// Slipstream. Simulation, controls and the entire world run in the guest.
#define _GNU_SOURCE
#include "platform.h"
#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/tcp.h>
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
static GLuint shader(GLenum type, const char *source) {
    GLuint id = glCreateShader(type);
    glShaderSource(id, 1, &source, NULL);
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
static float clamp(float a, float lo, float hi) { return fminf(hi, fmaxf(lo, a)); }
int main(int argc, char **argv) {
    const int preview = argc > 1 && !strcmp(argv[1], "--preview");
    const char *renderer = open_graphics(preview);
    FILE *file = fopen("flight.frag", "r");
    if (!file)
        fatal("shader");
    static char source[32768];
    if (!fread(source, 1, sizeof source - 1, file))
        fatal("empty shader");
    fclose(file);
    GLuint prog = glCreateProgram(), vao, tex, fbo;
    glAttachShader(
        prog,
        shader(GL_VERTEX_SHADER,
               "#version 330 core\nvoid "
               "main(){gl_Position=vec4((gl_VertexID==1)?3.:-1.,(gl_VertexID==2)?3.:-1.,0.,1.);}"));
    glAttachShader(prog, shader(GL_FRAGMENT_SHADER, source));
    glLinkProgram(prog);
    GLint linked;
    glGetProgramiv(prog, GL_LINK_STATUS, &linked);
    if (!linked)
        fatal("link");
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
    FILE *ready = fopen("reply", "w");
    if (!ready)
        fatal("ready");
    fprintf(ready, "%s\n", renderer);
    fclose(ready);
    for (;;) {
        int fd = preview ? -1 : accept(server, NULL, NULL);
        if (!preview && fd < 0)
            fatal("accept");
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        float x = 0, y = 5, z = 0, vx = 0, vy = 0, flash = 0, speed = 0;
        int gates = 0, hits = 0, playing = preview, keys = 0;
        double last = now(), deadline = last;
        // Little endian 32-bit sequence and held-key mask.
        uint32_t input[2] = {0};
        size_t used = 0;
        for (uint32_t frame = 1;; frame++) {
            double t = now();
            float dt = clamp(t - last, 0, .05);
            last = t;
            if (!preview)
                for (;;) {
                    ssize_t n = recv(fd, (char *)input + used, sizeof input - used, MSG_DONTWAIT);
                    if (n < 0) {
                        if (errno == EAGAIN || errno == EINTR)
                            break;
                        goto done;
                    }
                    if (!n)
                        goto done;
                    used += n;
                    if (used == sizeof input) {
                        used = 0;
                        keys = input[1] & 63;
                        if (keys & 32) {
                            x = z = vx = vy = flash = speed = 0;
                            y = 5;
                            gates = hits = 0;
                            playing = 1;
                        }
                        if (keys && gates < 24)
                            playing = 1;
                    }
                }
            if (playing) {
                speed += ((keys & 16 ? 48 : 29) - speed) * fminf(1, dt * 4);
                vx += (((!!(keys & 2)) - (!!(keys & 1))) * 13 - vx) * fminf(1, dt * 10);
                vy += (((!!(keys & 4)) - (!!(keys & 8))) * 9 - vy) * fminf(1, dt * 10);
                x = clamp(x + vx * dt, -8, 8);
                y = clamp(y + vy * dt, 1.5, 10);
                z += dt * speed;
                flash *= expf(-dt * 4);
                if (z >= 55 * (gates + 1)) {
                    float dx = x - 5.6f * sinf(gates * 1.73f),
                          dy = y - (5 + 2.7f * sinf(gates * 2.37f));
                    int hit = dx * dx + dy * dy < 2.45f * 2.45f;
                    hits += hit;
                    flash = hit ? 1 : -1;
                    if (++gates == 24)
                        playing = 0;
                }
            }
            glUniform4f(glGetUniformLocation(prog, "flight"), x, y, z, vx * .019);
            glUniform4f(glGetUniformLocation(prog, "state"), flash, speed, frame & 65535, vy);
            glDrawArrays(GL_TRIANGLES, 0, 3);
            present(fbo);
            if (preview)
                return 0;
            char row[200];
            int len = snprintf(row, sizeof row, "%u %u %d %d %d %d %d %d\n", frame & 65535,
                               used ? 0 : input[0], gates, hits, (int)(speed * 3.6), playing, keys,
                               (int)(flash * 100));
            if (send(fd, row, len, MSG_NOSIGNAL) != len)
                break;
            deadline += 1. / 60;
            if (deadline > now()) {
                double delay = deadline - now();
                if (delay > 0)
                    usleep(delay * 1e6);
            } else if (now() - deadline > .02)
                deadline = now();
        }
    done:
        close(fd);
    }
}
