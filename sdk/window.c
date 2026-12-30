// A dedicated X server and game process inside each guest. Never connect to
// the operator's display. The presented monitor is still the kit's GL target.
#define _GNU_SOURCE
#include "moment.h"
#include "platform.h"
#include <X11/Xlib.h>
#include <X11/Xproto.h>
#include <X11/Xutil.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

// The extension's stable ABI only requires the runtime library.
extern int XTestFakeKeyEvent(Display *, unsigned int, Bool, unsigned long);
extern int XTestFakeButtonEvent(Display *, unsigned int, Bool, unsigned long);

static Display *display;
static Window client;
static pid_t server, game;
static unsigned count, press_ms, step_ms, startup_ms, settle_ms;
static KeyCode controls[6];
static int width, height;
static GLuint target, source, texture;
static XImage *previous;
static uint64_t fingerprint, uploads;
static bool virgl;

static int64_t clock_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static void wait_until(int64_t us) {
    struct timespec time = {us / 1000000, us % 1000000 * 1000};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &time, NULL) == EINTR)
        ;
}

static int join(pid_t child, int flags) {
    int status;
    pid_t result;
    do {
        result = waitpid(child, &status, flags);
    } while (result < 0 && errno == EINTR);
    return result == child ? status : -1;
}

static void cleanup(void) {
    if (game > 0) {
        // A stopped application cannot process SIGTERM. It has its own group.
        kill(-game, SIGKILL);
        join(game, 0);
    }
    if (server > 0) {
        kill(server, SIGTERM);
        join(server, 0);
    }
    unlink("window.auth");
}

static pid_t spawn(char *const argv[], bool app, int log) {
    pid_t parent = getpid(), pid = fork();
    if (pid < 0)
        fatal("cannot start a window process");
    if (!pid) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent)
            _exit(125);
        if (log >= 0 && dup2(log, STDERR_FILENO) < 0)
            _exit(125);
        if (app && (setpgid(0, 0) || chdir("payload")))
            _exit(126);
        // Keep the operator CLI's machine-readable stdout free of game logs.
        if (app && dup2(STDERR_FILENO, STDOUT_FILENO) < 0)
            _exit(126);
        if (app || log >= 0) {
            setenv("LIBGL_ALWAYS_SOFTWARE", "1", 1);
            // LLVM's host-vector JIT can emit illegal instructions for an ARM
            // virtual CPU. Softpipe runs the window's shaders without that JIT.
            setenv("GALLIUM_DRIVER", "softpipe", 1);
            setenv("__GLX_VENDOR_LIBRARY_NAME", "mesa", 1);
            setenv("LP_NUM_THREADS", "2", 1);
        }
        execvp(argv[0], argv);
        perror(argv[0]);
        _exit(127);
    }
    if (app && setpgid(pid, pid) && errno != EACCES)
        fatal("cannot create private game process group");
    return pid;
}

static _Noreturn void display_error(const char *why) {
    FILE *log = fopen("window-server.log", "r");
    if (log) {
        if (fseek(log, -720, SEEK_END))
            rewind(log);
        char line[256];
        while (fgets(line, sizeof(line), log))
            fputs(line, stderr);
        fclose(log);
    }
    fatal(why);
}

// Xvfb writes its display number and newline separately. The first wakeup
// only promises one byte, especially when the guest and server share a CPU.
static void read_display(int fd, char *line, size_t capacity) {
    struct pollfd ready = {.fd = fd, .events = POLLIN};
    int64_t deadline = clock_us() + 4000000;
    size_t used = 0;
    while (used < capacity - 1) {
        int64_t left = deadline - clock_us();
        if (left <= 0)
            display_error("Xvfb startup timed out");
        int rc = poll(&ready, 1, (int)((left + 999) / 1000));
        if (rc < 0 && errno == EINTR)
            continue;
        if (rc <= 0)
            display_error(rc ? "cannot poll Xvfb" : "Xvfb startup timed out");
        char byte;
        ssize_t n = read(fd, &byte, 1);
        if (n < 0 && errno == EINTR)
            continue;
        if (n != 1)
            display_error("Xvfb stopped before reporting a display");
        if (byte == '\n' && used) {
            line[used] = '\0';
            return;
        }
        if (byte < '0' || byte > '9')
            display_error("invalid Xvfb display number");
        line[used++] = byte;
    }
    display_error("oversize Xvfb display number");
}

static void start_display(void) {
    // A wildcard display number lets Xvfb choose an unused socket. Only the
    // server and game in this private work directory receive the cookie.
    static const unsigned char header[] = {255, 255, 0, 0, 0, 0, 0, 18};
    unsigned char cookie[16];
    umask(0077);
    FILE *file = fopen("window.auth", "wx");
    if (!file || getrandom(cookie, sizeof(cookie), 0) != sizeof(cookie) ||
        fwrite(header, 1, sizeof(header), file) != sizeof(header) ||
        fwrite("MIT-MAGIC-COOKIE-1\0\020", 1, 20, file) != 20 ||
        fwrite(cookie, 1, sizeof(cookie), file) != sizeof(cookie) || fclose(file))
        fatal("cannot prepare private display");
    explicit_bzero(cookie, sizeof(cookie));
    char auth[PATH_MAX], home[PATH_MAX];
    if (!realpath("window.auth", auth) || mkdir("home", 0700) || !realpath("home", home))
        fatal("cannot create private home");
    unsetenv("DISPLAY");
    unsetenv("WAYLAND_DISPLAY");
    unsetenv("DBUS_SESSION_BUS_ADDRESS");
    setenv("XAUTHORITY", auth, 1);
    setenv("HOME", home, 1);
    setenv("XDG_RUNTIME_DIR", home, 1);
    setenv("XDG_CONFIG_HOME", home, 1);
    setenv("XDG_DATA_HOME", home, 1);
    setenv("XDG_CACHE_HOME", home, 1);
    setenv("SDL_VIDEODRIVER", "x11", 1);
    setenv("SDL_AUDIODRIVER", "dummy", 1);
    setenv("PYGAME_HIDE_SUPPORT_PROMPT", "1", 1);
    setenv("SDL_FRAMEBUFFER_ACCELERATION", "0", 1);
    setenv("ALSOFT_DRIVERS", "null", 1);
    // Default to software on the private display. Only an opted-in WebKit
    // child on a VirGL monitor may let Mesa pick a hardware device.
    const char *renderer = (const char *)glGetString(GL_RENDERER);
    virgl = renderer && !strncmp(renderer, "virgl", 5);
    setenv("PTM_VIRGL", virgl ? "1" : "0", 1);
    int pipefd[2];
    if (pipe(pipefd))
        fatal("cannot create display pipe");
    char fd[24], address[32];
    snprintf(fd, sizeof(fd), "%d", pipefd[1]);
    char *args[] = {"Xvfb",      "-displayfd", fd,    "-screen", "0",  "1280x720x24", "-noreset",
                    "-nocursor", "-nolisten",  "tcp", "-auth",   auth, NULL};
    // Keep non-fatal keyboard map warnings out of the operator's console.
    int log = open("window-server.log", O_WRONLY | O_CLOEXEC | O_CREAT | O_EXCL, 0600);
    if (log < 0)
        fatal("cannot open Xvfb log");
    server = spawn(args, false, log);
    close(log);
    close(pipefd[1]);
    char number[16];
    read_display(pipefd[0], number, sizeof(number));
    close(pipefd[0]);
    snprintf(address, sizeof(address), ":%s", number);
    setenv("DISPLAY", address, 1);
    display = XOpenDisplay(address);
    if (!display)
        display_error("cannot connect to private display");
}

static XErrorHandler original_handler;
static bool focus_lost;

static int window_error(Display *d, XErrorEvent *error) {
    // Godot can close a temporary GL probe after XQueryTree but before
    // XGetWindowAttributes. A disconnected client can do this even under
    // XGrabServer. Ignore only this startup race on our private display.
    if (d == display && error->error_code == BadWindow && error->request_code == X_GetWindowAttributes)
        return 0;
    if (d == display && (error->error_code == BadWindow || error->error_code == BadMatch) &&
        (error->request_code == X_ConfigureWindow || error->request_code == X_SetInputFocus)) {
        focus_lost = true;
        return 0;
    }
    return original_handler(d, error);
}

static Window focus_window(void) {
    Window root, parent, *children = NULL, candidate = None;
    unsigned n = 0;
    int best = 0;
    if (!XQueryTree(display, DefaultRootWindow(display), &root, &parent, &children, &n))
        fatal("cannot enumerate game windows");
    focus_lost = false;
    original_handler = XSetErrorHandler(window_error);
    for (unsigned i = 0; i < n; i++) {
        XWindowAttributes a;
        if (XGetWindowAttributes(display, children[i], &a) && a.map_state == IsViewable &&
            a.class == InputOutput && a.width >= 32 && a.height >= 32 && a.width * a.height >= best) {
            candidate = children[i];
            best = a.width * a.height;
            width = a.width;
            height = a.height;
        }
    }
    if (children)
        XFree(children);
    if (candidate) {
        XMoveWindow(display, candidate, 0, 0);
        XSetInputFocus(display, candidate, RevertToParent, CurrentTime);
    }
    XSync(display, False);
    XSetErrorHandler(original_handler);
    return focus_lost ? None : candidate;
}

static void pause_game(void) {
    if (kill(-game, SIGSTOP))
        fatal("game exited before the end of its turn");
    int status = join(game, WUNTRACED);
    if (status < 0 || !WIFSTOPPED(status)) {
        if (status < 0)
            perror("waitpid");
        else if (WIFSIGNALED(status))
            fprintf(stderr, "Game received signal %d\n", WTERMSIG(status));
        else if (WIFEXITED(status))
            fprintf(stderr, "Game exited with status %d\n", WEXITSTATUS(status));
        fatal("the game must keep its window open between turns");
    }
    XSync(display, False);
}

static bool same_tile(XImage *image, int x, int y, int w, int h) {
    for (int row = y; row < y + h; row++) {
        int offset = row * image->bytes_per_line + x * 4;
        if (memcmp(image->data + offset, previous->data + offset, (size_t)w * 4))
            return false;
    }
    return true;
}

// Journal only changed runs of tiles. Uploading 3.5 MiB on every refresh can
// exhaust a 512 MiB VirGL checkpoint in a few seconds of animation.
static bool update_texture(void) {
    XImage *image = XGetImage(display, client, 0, 0, width, height, AllPlanes, ZPixmap);
    if (!image || image->bits_per_pixel != 32 || image->byte_order != LSBFirst ||
        image->bytes_per_line != width * 4 || image->red_mask != 0xff0000 ||
        image->green_mask != 0xff00 || image->blue_mask != 0xff)
        fatal("expected a fixed-size 24-bit X11 game window");
    // Ignore XRGB padding in both tile comparisons and observations.
    uint32_t *pixels = (uint32_t *)image->data;
    for (int i = 0; i < width * height; i++)
        pixels[i] |= 0xff000000;
    glBindTexture(GL_TEXTURE_2D, texture);
    glPixelStorei(GL_UNPACK_ROW_LENGTH, width);
    bool changed = !previous;
    if (!previous) {
        uploads = (uint64_t)width * height * 4;
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, width, height, 0, GL_BGRA, GL_UNSIGNED_BYTE,
                     image->data);
    } else {
        for (int y = 0; y < height; y += 32) {
            int h = height - y < 32 ? height - y : 32;
            int start = -1;
            for (int x = 0; x < width; x += 32) {
                int w = width - x < 32 ? width - x : 32;
                bool dirty = !same_tile(image, x, y, w, h);
                if (dirty && start < 0)
                    start = x;
                if (start >= 0 && (!dirty || x + w == width)) {
                    int end = dirty ? x + w : x;
                    glTexSubImage2D(GL_TEXTURE_2D, 0, start, y, end - start, h, GL_BGRA,
                                    GL_UNSIGNED_BYTE, image->data + (y * width + start) * 4);
                    uploads += (uint64_t)(end - start) * h * 4;
                    changed = true;
                    start = -1;
                }
            }
        }
        XDestroyImage(previous);
    }
    previous = image;
    glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    return changed;
}

void moment_draw(float fraction) {
    (void)fraction;
    int w = W, h = H;
    if (W * height > H * width)
        w = H * width / height;
    else
        h = W * height / width;
    int left = (W - w) / 2, top = (H - h) / 2;
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, target);
    glClearColor(0.015f, 0.02f, 0.035f, 1.f);
    glClear(GL_COLOR_BUFFER_BIT);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, source);
    glBlitFramebuffer(0, 0, width, height, left, top, left + w, top + h, GL_COLOR_BUFFER_BIT,
                      w % width || h % height ? GL_LINEAR : GL_NEAREST);
}

static void observe(void) { fingerprint = digest(previous->data, (size_t)width * height * 4); }

static void create_surface(void) {
    glGenTextures(1, &texture);
    update_texture();
    glGenFramebuffers(1, &source);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, source);
    glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0);
    if (glCheckFramebufferStatus(GL_READ_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE)
        fatal("window framebuffer unavailable");
}

void moment_start(uint32_t variant) {
    (void)variant;
    GLint current;
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &current);
    target = (GLuint)current;
    char *extract[] = {"tar", "-xf", "app.tar", "-C", "payload", "--no-same-owner", NULL};
    if (mkdir("payload", 0700) || join(spawn(extract, false, -1), 0) != 0)
        fatal("cannot unpack game folder");
    if (atexit(cleanup))
        fatal("cannot register cleanup");
    start_display();
    FILE *cfg = fopen("window.cfg", "r");
    if (!cfg || fscanf(cfg, "%u %u %u %u", &count, &press_ms, &step_ms, &startup_ms) != 4 ||
        count > 6 || !press_ms || press_ms >= step_ms || step_ms > 2000 || startup_ms > 5000)
        fatal("invalid game window timing");
    // Older builders end the line here. Never parse a numeric key on the
    // following line as the optional quiet interval.
    int separator = fgetc(cfg);
    if (separator == ' ') {
        if (fscanf(cfg, "%u", &settle_ms) != 1 ||
            (settle_ms && (settle_ms < 50 || settle_ms > step_ms - press_ms)))
            fatal("invalid game window settle time");
        separator = fgetc(cfg);
    }
    if (separator != '\n')
        fatal("invalid game window timing");
#ifndef MOMENT_TAPS
    if (!count)
        fatal("expected at least one game key");
#endif
    for (unsigned i = 0; i < count; i++) {
        char name[32];
        if (fscanf(cfg, "%31s", name) != 1 ||
            !(controls[i] = XKeysymToKeycode(display, XStringToKeysym(name))))
            fatal("unavailable X11 key");
    }
    if (count && fgetc(cfg) != '\n')
        fatal("invalid game window configuration");
    char lines[12][1024], *args[13] = {0};
    int n = 0;
    while (n < 12 && fgets(lines[n], sizeof(lines[n]), cfg)) {
        char *newline = strchr(lines[n], '\n');
        if (!newline)
            fatal("oversize game argument");
        *newline = 0;
        args[n] = lines[n];
        n++;
    }
    if (!n || !feof(cfg))
        fatal("invalid game command");
    fclose(cfg);
    game = spawn(args, true, -1);
    // A WebAssembly game may compile its engine before showing a playable
    // window. The startup delay below still starts at the first visible frame.
    int64_t deadline = clock_us() + 16000000;
    while (!(client = focus_window())) {
        if (join(game, WNOHANG) != -1)
            fatal("game exited without opening a window");
        if (clock_us() > deadline)
            fatal("no Linux game window appeared within 16 seconds");
        usleep(10000);
    }
    wait_until(clock_us() + (int64_t)startup_ms * 1000);
    pause_game();
    client = focus_window();
    if (!client || width > W || height > H)
        fatal("choose a fixed-size game window up to 1280 by 720");
    create_surface();
    observe();
}

static void send_input(KeyCode code, Bool pressed) {
    int ok = code ? XTestFakeKeyEvent(display, code, pressed, 0)
                  : XTestFakeButtonEvent(display, 1, pressed, 0);
    if (!ok)
        fatal("cannot deliver game input");
    XSync(display, False);
}

typedef struct {
    int x, y, to_x, to_y;
} Drag;

static void play_turn(KeyCode code, const Drag *drag) {
    const int steps = 8;
    int segment = 0;
    send_input(code, True);
    if (kill(-game, SIGCONT))
        fatal("game unavailable");
    int64_t start = clock_us(), release = start + press_ms * 1000, end = start + step_ms * 1000;
    int64_t quiet_since = 0, previous_sample = start;
    bool held = true, responded = false;
    for (int64_t next = start + 8000;;) {
        int64_t due = held && release < next ? release : next;
        if (drag && held) {
            int64_t motion = start + (release - start) * (segment + 1) / steps;
            if (motion < due)
                due = motion;
        }
        wait_until(due < end ? due : end);
        int64_t now = clock_us();
        if (drag && held) {
            // Emit the same path even if a slow paint spans multiple samples.
            // The last event must reach the destination before button-up.
            while (segment < steps && now >= start + (release - start) * (segment + 1) / steps) {
                ++segment;
                int x = drag->x + (drag->to_x - drag->x) * segment / steps;
                int y = drag->y + (drag->to_y - drag->y) * segment / steps;
                XWarpPointer(display, None, client, 0, 0, 0, 0, x, y);
            }
            XFlush(display);
        }
        if (held && now >= release) {
            send_input(code, False);
            held = false;
        }
        if (now >= end)
            break;
        if (now >= next) {
            bool changed = update_texture();
            if (changed) {
                responded = true;
                moment_draw(1);
                present(target);
            }
            if (settle_ms && responded && !held) {
                // A slow first paint or a scheduling gap is not evidence of
                // stillness. Count only consecutive samples after a response.
                int64_t sampled = clock_us();
                if (changed || !quiet_since || sampled - previous_sample > 50000)
                    quiet_since = sampled;
                if (sampled - quiet_since >= settle_ms * 1000)
                    break;
                previous_sample = sampled;
            }
            do {
                next += 16667;
            } while (next <= now);
        }
    }
    pause_game();
    // A 720p camera pan can upload hundreds of MiB in a single turn.
    // Retire the adapter's old VirGL history at a boundary, while the
    // paused game and its private display retain the authoritative pixels.
    if (virgl && uploads >= (32u << 20)) {
        target = renew_window_target();
        XDestroyImage(previous);
        previous = NULL;
        create_surface();
    } else {
        update_texture();
    }
    observe();
}

void moment_action(unsigned button) {
    if (!button || button > count)
        fatal("unmapped button");
    play_turn(controls[button - 1], NULL);
}

#ifdef MOMENT_TAPS
void moment_window_size(int *w, int *h) {
    *w = width;
    *h = height;
}

void moment_tap(unsigned x, unsigned y) {
    if (x >= (unsigned)width || y >= (unsigned)height)
        fatal("tap outside game window");
    XWarpPointer(display, None, client, 0, 0, 0, 0, (int)x, (int)y);
    play_turn(0, NULL);
}

void moment_drag(unsigned x, unsigned y, unsigned to_x, unsigned to_y) {
    if (x >= (unsigned)width || y >= (unsigned)height || to_x >= (unsigned)width ||
        to_y >= (unsigned)height || (x == to_x && y == to_y))
        fatal("invalid drag coordinates");
    Drag drag = {(int)x, (int)y, (int)to_x, (int)to_y};
    XWarpPointer(display, None, client, 0, 0, 0, 0, drag.x, drag.y);
    play_turn(0, &drag);
}
#endif

MomentState moment_inspect(void) { return (MomentState){fingerprint, 0, MOMENT_PLAYING}; }
