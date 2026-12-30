#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#define GL_GLEXT_PROTOTYPES
#include <GL/glcorearb.h>

enum { W = 1280, H = 720 };
_Noreturn void fatal(const char *why);
const char *open_graphics(bool headless);
void present(GLuint framebuffer);
uint32_t display_crc32(void);
void close_graphics(void);
#ifdef MOMENT_WINDOW
const char *renew_graphics(void);
GLuint renew_window_target(void);
#endif
uint64_t digest(const void *data, size_t bytes);
