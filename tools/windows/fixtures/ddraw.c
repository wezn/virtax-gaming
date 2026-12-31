// DirectDraw 7 color fills and flips, for games older than Direct3D 8.
#include "course.h"
#include <ddraw.h>

static IDirectDraw7 *draw;
static IDirectDrawSurface7 *front, *back;

static void open(HWND window) {
    CHECK("device", DirectDrawCreateEx(NULL, (void **)&draw, &IID_IDirectDraw7, NULL));
    CHECK("device", IDirectDraw7_SetCooperativeLevel(draw, window, DDSCL_NORMAL));
    DDSURFACEDESC2 desc = {
        .dwSize = sizeof desc, .dwFlags = DDSD_CAPS, .ddsCaps = {.dwCaps = DDSCAPS_PRIMARYSURFACE}};
    CHECK("device", IDirectDraw7_CreateSurface(draw, &desc, &front, NULL));
    desc.dwFlags = DDSD_CAPS | DDSD_WIDTH | DDSD_HEIGHT;
    desc.ddsCaps.dwCaps = DDSCAPS_OFFSCREENPLAIN;
    desc.dwWidth = Width;
    desc.dwHeight = Height;
    CHECK("device", IDirectDraw7_CreateSurface(draw, &desc, &back, NULL));
}

static void fill(int x, int y, int w, int h, float r, float g, float b) {
    DDBLTFX color = {.dwSize = sizeof color};
    color.dwFillColor =
        (DWORD)(r * 255 + .5f) << 16 | (DWORD)(g * 255 + .5f) << 8 | (DWORD)(b * 255 + .5f);
    RECT area = {x, y, x + w, y + h};
    CHECK("frame",
          IDirectDrawSurface7_Blt(back, &area, NULL, NULL, DDBLT_COLORFILL | DDBLT_WAIT, &color));
}

static void begin(float r, float g, float b) { fill(0, 0, Width, Height, r, g, b); }

static void patch(int x, int y, int w, int h) { fill(x, y, w, h, .2f, .6f, 1); }

static void present(void) {
    CHECK("frame", IDirectDrawSurface7_Blt(front, NULL, back, NULL, DDBLT_WAIT, NULL));
}

static void finish(void) { IDirectDraw7_Release(draw); }

const Backend backend = {"DirectDraw 7", open, begin, fill, patch, present, finish};
