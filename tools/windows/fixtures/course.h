// A tiny offline game shared by every graphics backend in the compatibility
// matrix. It has no engine, CRT or third-party content. Each backend fills
// solid rectangles, draws one patch through its own programmable or textured
// path and presents. The game reports its progress on standard output and
// shows its state as colored blocks, so a test can check the real picture.
#pragma once
#define COBJMACROS
#define DIRECTINPUT_VERSION 0x0800
#include <stdbool.h>
#include <stdint.h>
#include <windows.h>

// Sum of the 64 bytes that tools/launcher/compat.py writes to course.dat.
#define EXPECTED_COURSE 3599007648u

// Wait for the display in every present, as most games do.
#ifdef VSYNC
enum { Vsync = 1 };
#else
enum { Vsync = 0 };
#endif

enum { Block = 32, Blocks = 26, Width = 1920, Height = 1080 };

typedef struct {
    const char *name;
    // Stop with fail() if a required feature is missing.
    void (*open)(HWND window);
    void (*begin)(float r, float g, float b);
    void (*fill)(int x, int y, int w, int h, float r, float g, float b);
    // Draw solid (0.2, 0.6, 1) through a shader, texture or blit.
    void (*patch)(int x, int y, int w, int h);
    void (*present)(void);
    void (*close)(void);
} Backend;

extern const Backend backend;

void say(const char *format, ...);
__declspec(noreturn) void fail(int code, const char *stage, const char *detail, long result);

#define CHECK(stage, call)                                                                             \
    do {                                                                                               \
        HRESULT hr_ = (call);                                                                          \
        if (FAILED(hr_))                                                                               \
            fail(30, stage, #call, hr_);                                                               \
    } while (0)
