/* Optional Linux/NVIDIA presentation backend. Never used by the basic build. */
#pragma once
#include <SDL.h>
#include <libavutil/frame.h>
#include <stdint.h>

typedef struct Direct Direct;

Direct *direct_open(SDL_Window *window, int vsync);
void direct_reset(Direct *p);
void direct_close(Direct *p);
int direct_draw(Direct *p, const AVFrame *src, SDL_Rect rect, int64_t *wait_us, int64_t *copy_us);
