// Startrail only retains the pilot on the CPU. The tile map lives in an integer GL texture.
#include "moment.h"
#include "platform.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { Empty, Tile, Star, Portal, Gone };
enum { NX = 7, NY = 5 };
static GLuint board, reader, screen_program, quad;
static int x, y, prev_x, prev_y, score;
static MomentPhase phase;
static const int delta[4][2] = {{-1, 0}, {0, -1}, {1, 0}, {0, 1}};

static GLuint shader(GLenum kind, const char *source) {
    GLuint id = glCreateShader(kind);
    glShaderSource(id, 1, &source, NULL);
    glCompileShader(id);
    GLint ok;
    glGetShaderiv(id, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char msg[4096];
        glGetShaderInfoLog(id, sizeof(msg), NULL, msg);
        fatal(msg);
    }
    return id;
}

void moment_start(uint32_t variant) {
    char source[32768] = {0};
    FILE *f = fopen("board.frag", "rb");
    if (!f || !fread(source, 1, sizeof(source) - 1, f) || !feof(f))
        fatal("board.frag");
    fclose(f);
    screen_program = glCreateProgram();
    glAttachShader(screen_program,
                   shader(GL_VERTEX_SHADER, "#version 330 core\nvoid main(){vec2 "
                                            "p=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2));gl_"
                                            "Position=vec4(2.*p-1.,0.,1.);}"));
    glAttachShader(screen_program, shader(GL_FRAGMENT_SHADER, source));
    glLinkProgram(screen_program);
    GLint ok;
    glGetProgramiv(screen_program, GL_LINK_STATUS, &ok);
    if (!ok)
        fatal("Startrail link");
    glGenVertexArrays(1, &quad);
    glGenTextures(1, &board);
    glBindTexture(GL_TEXTURE_2D, board);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    // Preserve a solution through the middle three lanes. Outside lanes may have holes.
    uint8_t cells[NY][NX][4];
    int first = (variant & 1) ? 1 : 3, last = (variant & 2) ? 1 : 3;
    for (int j = 0; j < NY; j++)
        for (int i = 0; i < NX; i++) {
            variant = variant * 1664525u + 1013904223u;
            int kind = Tile;
            if ((j == 0 || j == 4) && (variant >> 29) < 3)
                kind = Empty;
            if ((i == 1 && j == first) || (i == 3 && j == 2) || (i == 5 && j == last))
                kind = Star;
            if (i == 6 && j == 2)
                kind = Portal;
            cells[j][i][0] = kind;
            cells[j][i][1] = variant >> 24;
            cells[j][i][2] = variant >> 16;
            cells[j][i][3] = 255;
        }
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8UI, NX, NY, 0, GL_RGBA_INTEGER, GL_UNSIGNED_BYTE, cells);
    glGenFramebuffers(1, &reader);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, reader);
    glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, board, 0);
    if (glCheckFramebufferStatus(GL_READ_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE)
        fatal("board");
    explicit_bzero(cells, sizeof(cells));
    y = prev_y = 2;
}

static int cell(int i, int j) {
    if (i < 0 || i >= NX || j < 0 || j >= NY)
        return Empty;
    // Only the queried tile is required to decide if this step is legal.
    uint8_t pixel[4];
    glBindFramebuffer(GL_READ_FRAMEBUFFER, reader);
    glReadPixels(i, j, 1, 1, GL_RGBA_INTEGER, GL_UNSIGNED_BYTE, pixel);
    int kind = pixel[0];
    if (kind == Portal && score < 3)
        return Empty;
    return kind == Gone ? Empty : kind;
}

static void set_tile(int i, int j, int kind) {
    uint8_t color[4] = {kind, 128, 90, 255};
    glBindTexture(GL_TEXTURE_2D, board);
    glTexSubImage2D(GL_TEXTURE_2D, 0, i, j, 1, 1, GL_RGBA_INTEGER, GL_UNSIGNED_BYTE, color);
}

void moment_action(unsigned button) {
    prev_x = x;
    prev_y = y;
    if (phase != MOMENT_PLAYING || button < 1 || button > 4)
        return;
    int nx = x + delta[button - 1][0], ny = y + delta[button - 1][1];
    int kind = cell(nx, ny);
    if (kind == Empty)
        return;
    set_tile(x, y, Gone);
    x = nx;
    y = ny;
    if (kind == Star) {
        score++;
        set_tile(x, y, Tile);
    }
    if (kind == Portal) {
        phase = MOMENT_WON;
        return;
    }
    for (int i = 0; i < 4; i++)
        if (cell(x + delta[i][0], y + delta[i][1]))
            return;
    phase = MOMENT_OVER;
}

void moment_draw(float fraction) {
    glUseProgram(screen_program);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, board);
    glUniform1i(glGetUniformLocation(screen_program, "board"), 0);
    glUniform4i(glGetUniformLocation(screen_program, "pilot"), prev_x, prev_y, x, y);
    glUniform1i(glGetUniformLocation(screen_program, "score"), score);
    glUniform1i(glGetUniformLocation(screen_program, "phase"), phase);
    glUniform1f(glGetUniformLocation(screen_program, "travel"), fraction);
    glBindVertexArray(quad);
    glDrawArrays(GL_TRIANGLES, 0, 3);
}

MomentState moment_inspect(void) {
    uint8_t cells[NY][NX][4];
    glBindFramebuffer(GL_READ_FRAMEBUFFER, reader);
    glReadPixels(0, 0, NX, NY, GL_RGBA_INTEGER, GL_UNSIGNED_BYTE, cells);
    uint64_t h = digest(cells, sizeof(cells));
    explicit_bzero(cells, sizeof(cells));
    return (MomentState){h ^ (uint64_t)(x + NX * y), score, phase};
}
