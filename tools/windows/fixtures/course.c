// Files, input, sound, timing and exit for the compatibility fixtures.
#include "course.h"
#include <dinput.h>
#include <dsound.h>
#include <mmsystem.h>

int _fltused;

void say(const char *format, ...) {
    char line[512];
    DWORD n;
    va_list args;
    va_start(args, format);
    int length = wvsprintfA(line, format, args);
    va_end(args);
    line[length++] = '\n';
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), line, length, &n, NULL);
}

void fail(int code, const char *stage, const char *detail, long result) {
    say("FAIL %s: %s (0x%08lx)", stage, detail, result);
    ExitProcess(code);
}

static bool space, direct_space, clicked, moved, closing;
static HWND window;

static LRESULT CALLBACK events(HWND h, UINT msg, WPARAM w, LPARAM l) {
    switch (msg) {
    case WM_INPUT: {
        RAWINPUT raw;
        UINT n = sizeof raw;
        if (GetRawInputData((HRAWINPUT)l, RID_INPUT, &raw, &n, sizeof(RAWINPUTHEADER)) != (UINT)-1 &&
            raw.header.dwType == RIM_TYPEMOUSE && !(raw.data.mouse.usFlags & MOUSE_MOVE_ABSOLUTE) &&
            (raw.data.mouse.lLastX || raw.data.mouse.lLastY))
            moved = true;
        break;
    }
    case WM_KEYDOWN:
    case WM_KEYUP:
        if (w == VK_SPACE)
            space = msg == WM_KEYDOWN;
        if (w == VK_ESCAPE && msg == WM_KEYUP)
            closing = true;
        break;
    case WM_LBUTTONDOWN:
        clicked = !clicked;
        break;
    case WM_CLOSE:
        closing = true;
        return 0;
    }
    return DefWindowProcA(h, msg, w, l);
}

// The course is data. Every block's height comes from the selected asset.
static uint8_t course[64];

static void load(void) {
    HANDLE file = CreateFileA("Assets\\course.dat", GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                              FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        fail(22, "assets", "Assets\\course.dat is missing", (long)GetLastError());
    DWORD n = 0;
    if (!ReadFile(file, course, sizeof course, &n, NULL) || n != sizeof course)
        fail(22, "assets", "Assets\\course.dat is incomplete", (long)n);
    CloseHandle(file);
    unsigned sum = 0;
    for (unsigned i = 0; i < sizeof course; ++i)
        sum = sum * 31 + course[i];
    if (sum != EXPECTED_COURSE)
        fail(22, "assets", "Assets\\course.dat is damaged", (long)sum);
    if (GetFileAttributesA("excluded.txt") != INVALID_FILE_ATTRIBUTES)
        fail(23, "assets", "a neighbouring file entered the game", 0);
}

// A clean copy has no earlier save. The file stays open for the frame log.
static HANDLE save(void) {
    CreateDirectoryA("Saves", NULL);
    HANDLE file =
        CreateFileA("Saves\\run.log", GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        fail(24, "saves", "cannot create a fresh save", (long)GetLastError());
    return file;
}

static IDirectSoundBuffer *tone;
static void open_sound(void) {
    enum { Rate = 48000, Bytes = Rate * 4 / 5 };
    IDirectSound8 *sound;
    CHECK("audio", DirectSoundCreate8(NULL, &sound, NULL));
    CHECK("audio", IDirectSound8_SetCooperativeLevel(sound, window, DSSCL_PRIORITY));
    WAVEFORMATEX format = {WAVE_FORMAT_PCM, 2, Rate, Rate * 4, 4, 16, 0};
    DSBUFFERDESC desc = {.dwSize = sizeof desc, .dwBufferBytes = Bytes, .lpwfxFormat = &format};
    CHECK("audio", IDirectSound8_CreateSoundBuffer(sound, &desc, &tone, NULL));
    short *samples;
    DWORD length;
    CHECK("audio", IDirectSoundBuffer_Lock(tone, 0, Bytes, (void **)&samples, &length, NULL, NULL, 0));
    for (unsigned i = 0; i < length / 4; ++i)
        samples[i * 2] = samples[i * 2 + 1] = i / 60 % 2 ? 9000 : -9000;
    CHECK("audio", IDirectSoundBuffer_Unlock(tone, samples, length, NULL, 0));
}

static IDirectInputDevice8A *keyboard;
static void open_input(void) {
    // Some games look for devices first and ignore input without them.
    RAWINPUTDEVICELIST list[64];
    UINT room = 64, found[2] = {0, 0}, n = GetRawInputDeviceList(list, &room, sizeof *list);
    for (UINT i = 0; n != (UINT)-1 && i < n; ++i)
        if (list[i].dwType <= RIM_TYPEKEYBOARD)
            ++found[list[i].dwType];
    if (!found[RIM_TYPEMOUSE] || !found[RIM_TYPEKEYBOARD])
        fail(26, "input", "no mouse or keyboard is listed", (long)n);
    say("Listed %u mouse and %u keyboard devices", found[RIM_TYPEMOUSE], found[RIM_TYPEKEYBOARD]);
    IDirectInput8A *input;
    CHECK("input", DirectInput8Create(GetModuleHandleA(NULL), DIRECTINPUT_VERSION, &IID_IDirectInput8A,
                                      (void **)&input, NULL));
    CHECK("input", IDirectInput8_CreateDevice(input, &GUID_SysKeyboard, &keyboard, NULL));
    CHECK("input", IDirectInputDevice8_SetDataFormat(keyboard, &c_dfDIKeyboard));
    CHECK("input", IDirectInputDevice8_SetCooperativeLevel(keyboard, window,
                                                           DISCL_FOREGROUND | DISCL_NONEXCLUSIVE));
}

static void poll_input(void) {
    BYTE keys[256];
    if (FAILED(IDirectInputDevice8_GetDeviceState(keyboard, sizeof keys, keys))) {
        IDirectInputDevice8_Acquire(keyboard);
        direct_space = false;
    } else {
        direct_space = keys[DIK_SPACE] & 0x80;
    }
}

static void block(int i, float r, float g, float b) {
    backend.fill(i * Block, 0, Block, Block, r, g, b);
}

static void draw(unsigned frame) {
    static const float colors[8][3] = {{0, 0, 0}, {1, 1, 1}, {.5f, .5f, .5f}, {1, 0, 0},
                                       {0, 1, 0}, {0, 0, 1}, {1, .5f, 0},     {0, 1, 1}};
    backend.begin(.05f, .1f, .15f);
    // A fixed path over the terrain. Frame number decides the camera.
    for (int i = 0; i < 60; ++i) {
        int h = 60 + course[(i + frame / 8) % sizeof course] * 2;
        float shade = .25f + (i % 5) * .1f;
        int x = i * Block - (int)(frame % 8) * 4, w = Block - 4;
        if (x < 0) {
            w += x;
            x = 0;
        }
        if (w > 0)
            backend.fill(x, Height - h, w, h, .1f, shade, .3f);
    }
    float on[] = {space, direct_space, moved, clicked};
    for (int i = 0; i < 4; ++i)
        block(i, on[i], on[i], on[i]);
    for (int i = 0; i < 8; ++i) {
        float bit = frame >> i & 1;
        block(4 + i, bit, bit, bit);
    }
    for (int i = 0; i < 8; ++i)
        block(12 + i, colors[i][0], colors[i][1], colors[i][2]);
    backend.patch(20 * Block, 0, 2 * Block, Block);
}

void start(void) {
    say("STAGE process %s", backend.name);
    load();
    HANDLE log = save();
    say("STAGE assets");
    WNDCLASSA wc = {
        .lpfnWndProc = events, .lpszClassName = "VirtaxCourse", .hInstance = GetModuleHandleA(NULL)};
    RegisterClassA(&wc);
    window = CreateWindowA("VirtaxCourse", "Virtax course", WS_VISIBLE | WS_POPUP, 0, 0, Width, Height,
                           NULL, NULL, wc.hInstance, NULL);
    RAWINPUTDEVICE raw = {1, 2, 0, window};
    if (!window || !RegisterRawInputDevices(&raw, 1, sizeof raw))
        fail(25, "window", "cannot create the game window", (long)GetLastError());
    SetForegroundWindow(window);
    say("STAGE window");
    DEVMODEA mode = {.dmSize = sizeof mode};
    if (EnumDisplaySettingsA(NULL, ENUM_CURRENT_SETTINGS, &mode))
        say("Display %ux%u at %u Hz", (unsigned)mode.dmPelsWidth, (unsigned)mode.dmPelsHeight,
            (unsigned)mode.dmDisplayFrequency);
    open_sound();
    say("STAGE audio");
    open_input();
    backend.open(window);
    say("STAGE device");
    LARGE_INTEGER rate, now, last;
    QueryPerformanceFrequency(&rate);
    QueryPerformanceCounter(&last);
    timeBeginPeriod(1);
    // Doubles avoid the 64-bit division helpers of a 32-bit C runtime.
    const double tick = (double)rate.QuadPart;
    LONGLONG next = last.QuadPart;
    const LONGLONG period = (LONGLONG)(tick / 120);
    // Microseconds between completed presents, flushed only on exit. Disk
    // writes during play would add the stalls this log is meant to find.
    static uint32_t times[1 << 16];
    unsigned frame = 0;
    bool was_clicked = false;
    while (!closing) {
        MSG msg;
        while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageA(&msg);
        }
        poll_input();
        if (clicked != was_clicked) {
            was_clicked = clicked;
            IDirectSoundBuffer_SetCurrentPosition(tone, 0);
            CHECK("audio", IDirectSoundBuffer_Play(tone, 0, 0, 0));
        }
        draw(frame);
        backend.present();
        if (!frame)
            say("STAGE frame");
        QueryPerformanceCounter(&now);
        times[frame++ % (1 << 16)] = (int)((double)(now.QuadPart - last.QuadPart) * 1e6 / tick);
        last = now;
        if (Vsync)
            continue;
        // A steady 120 Hz update, without catching up after a stall.
        next += period;
        if (next < now.QuadPart)
            next = now.QuadPart;
        while (QueryPerformanceCounter(&now), now.QuadPart < next)
            Sleep((double)(next - now.QuadPart) > tick * .002 ? 1 : 0);
    }
    DWORD n, count = frame < 1 << 16 ? frame : 1 << 16;
    if (!WriteFile(log, times, count * sizeof *times, &n, NULL) || n != count * sizeof *times)
        fail(24, "saves", "cannot write the save", (long)GetLastError());
    CloseHandle(log);
    backend.close();
    say("STAGE exit %u frames", frame);
    ExitProcess(0);
}
