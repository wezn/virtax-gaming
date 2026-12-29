#pragma once
// Optional helper for games drawn with a single OpenGL 3.3 fragment shader.
#include "platform.h"
#include <stdio.h>

typedef struct {
    GLuint program, triangle;
} MomentScreen;

static void add_shader(GLuint program, GLenum stage, const char *source) {
    GLuint shader = glCreateShader(stage);
    glShaderSource(shader, 1, &source, NULL);
    glCompileShader(shader);
    GLint ok;
    glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[4096] = {0};
        glGetShaderInfoLog(shader, sizeof(log), NULL, log);
        fatal(log);
    }
    glAttachShader(program, shader);
    glDeleteShader(shader);
}

static MomentScreen open_screen(const char *path) {
    char fragment[32768] = {0};
    FILE *file = fopen(path, "rb");
    if (!file || !fread(fragment, 1, sizeof(fragment) - 1, file) || !feof(file) || ferror(file))
        fatal(path);
    fclose(file);
    MomentScreen screen = {glCreateProgram(), 0};
    add_shader(screen.program, GL_VERTEX_SHADER,
               "#version 330 core\n"
               "void main() { vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);"
               "gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0); }");
    add_shader(screen.program, GL_FRAGMENT_SHADER, fragment);
    glLinkProgram(screen.program);
    GLint ok;
    glGetProgramiv(screen.program, GL_LINK_STATUS, &ok);
    if (!ok) {
        char log[4096] = {0};
        glGetProgramInfoLog(screen.program, sizeof(log), NULL, log);
        fatal(log);
    }
    glGenVertexArrays(1, &screen.triangle);
    return screen;
}
