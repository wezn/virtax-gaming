// Guest side of Gamecast for a disposable Virtax VM. The normal tunnels
// stay on guest loopback. A prepared VM can also send video over vsock.
#define _GNU_SOURCE
#include "range_surface.h"
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XShm.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xcomposite.h>
#include <X11/extensions/Xdamage.h>
#include <X11/extensions/Xfixes.h>
#include <errno.h>
#include <fcntl.h>
#include <libyuv/convert_from_argb.h>
#include <linux/vm_sockets.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/shm.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { Width = RangeWidth, Height = RangeHeight, Pixels = Width * Height, Port = 4731 };
static uint8_t nv12[Pixels * 3 / 2];

static int64_t monotonic_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static bool send_frame(int fd) {
    size_t offset = 0;
    while (offset < sizeof(nv12)) {
        ssize_t sent = send(fd, nv12 + offset, sizeof(nv12) - offset, MSG_NOSIGNAL);
        if (sent < 0 && errno == EINTR)
            continue;
        if (sent <= 0)
            return false;
        offset += sent;
    }
    return true;
}

static void wait_until(int64_t deadline) {
    if (deadline <= monotonic_ns())
        return;
    struct timespec until = {deadline / 1000000000, deadline % 1000000000};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &until, NULL) == EINTR) {
    }
}

static bool range_mode(void) {
    const char *flag = getenv("VIRTAX_RANGE_SURFACE");
    return flag && !strcmp(flag, "1");
}

static int range_file(int flags) {
    int file = open("/dev/shm/virtax-range.bgra", flags | O_CLOEXEC | O_NOFOLLOW);
    struct stat info;
    if (file < 0)
        return -1;
    if (fstat(file, &info) || !S_ISREG(info.st_mode) || info.st_size != sizeof(RangeSurface)) {
        close(file);
        return -1;
    }
    return file;
}

typedef struct {
    int64_t period, next, selected;
    bool live;
} RangeClock;

// The first frame can wait for a viewer in the primed encoder. Rebase
// only the first live request after that gap. A slow client must never
// reset the clock on every request and bypass its selected frame rate.
static int64_t first_live_frame(RangeClock *clock, int64_t now) {
    if (!clock->next || clock->live)
        return 0;
    clock->live = true;
    const int64_t tick = 1000000000 / 120;
    if (now - (clock->next - clock->period) < tick)
        return 0;
    clock->next = 0;
    return now + 2 * tick;
}

// A 60 fps read at a fixed phase can always miss a just-finished 120 Hz
// draw. Move the read earlier in small steps, by at most one render tick
// overall. Keep the original clock as the deadline, even on a slow guest.
static int64_t range_window(const RangeClock *clock, uint8_t fps, int64_t due) {
    if (fps != 60 || !clock->next)
        return due;
    const int64_t earliest = due - 1000000000 / 120;
    const int64_t step = clock->selected + clock->period - 750000;
    if (step < earliest)
        return earliest;
    return step < due ? step : due;
}

// A second publication earns an early read. At the original deadline a
// single new publication is enough. Subtraction handles serial rollover.
static int64_t range_retry(uint32_t previous, uint32_t serial, int64_t now, int64_t due) {
    if (now >= due || serial - previous >= 2)
        return 0;
    const int64_t poll = now + 500000;
    return poll < due ? poll : due;
}

// Use only the built-in game's RAM surface inside its private VM. A reader
// descheduled for a full rotation must retry before it sends any pixels.
static int range_video(int fd, uint8_t fps) {
    int file = range_file(O_RDONLY);
    if (file < 0)
        return 1;
    const RangeSurface *surface = mmap(NULL, sizeof(*surface), PROT_READ, MAP_SHARED, file, 0);
    close(file);
    if (surface == MAP_FAILED)
        return 1;
    RangeClock clock = {.period = 1000000000 / fps};
    uint32_t last = 0;
    char request;
    while (recv(fd, &request, 1, 0) == 1 && request == 'f') {
        // Wait at most two render ticks for the controls already queued.
        // Do not keep moving the target as new mouse events arrive.
        int64_t fresh_until = first_live_frame(&clock, monotonic_ns());
        uint32_t target = fresh_until ? __atomic_load_n(&surface->input.written, __ATOMIC_ACQUIRE) : 0;
        // At native rate the producer already paces the frames. For a
        // slower stream, sample the latest completed frame at its own rate.
        const int64_t due = clock.next - 1500000;
        if (fps < 120)
            wait_until(range_window(&clock, fps, due));
        const uint32_t previous = last;
        const int64_t deadline = monotonic_ns() + 2000000000;
        for (;;) {
            int64_t now = monotonic_ns();
            if (now > deadline)
                goto done;
            uint32_t serial = __atomic_load_n(&surface->serial, __ATOMIC_ACQUIRE);
            if (fps == 60) {
                int64_t retry = range_retry(previous, serial, now, due);
                if (retry) {
                    wait_until(retry);
                    continue;
                }
            }
            if (serial == last ||
                (now < fresh_until &&
                 range_pending(target, __atomic_load_n(&surface->consumed[range_slot(serial)],
                                                       __ATOMIC_RELAXED)))) {
                usleep(200);
                continue;
            }
            // Advance even on a retry. If this copy is overtaken across
            // rollover, frame zero is now a valid new publication.
            last = serial;
            if (ARGBToNV12(surface->frames[range_slot(serial)], RangeStride, nv12, Width, nv12 + Pixels,
                           Width, Width, Height))
                goto done;
            // The slot just after the published one may already be in use.
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
            if (!range_intact(serial, __atomic_load_n(&surface->serial, __ATOMIC_RELAXED)))
                continue;
            clock.selected = now;
            break;
        }
        int64_t now = monotonic_ns();
        if (now > clock.next + clock.period)
            clock.next = now;
        clock.next += clock.period;
        if (!send_frame(fd))
            break;
    }
done:
    munmap((void *)surface, sizeof(*surface));
    return 0;
}

// Prefer a fresh 120 Hz game update within the capture window. At full rate
// this also avoids waiting at a timer boundary when a new present is available.
// If the last update came early, still show it even if the screen stops changing.
static bool redraw(Display *d, struct pollfd *display, Damage damage, int64_t due, int64_t lead) {
    int timeout = 100;
    for (;;) {
        if (!XPending(d)) {
            int events = poll(display, 1, timeout);
            if (events < 0 && errno == EINTR)
                continue;
            if (events < 0 || (display->revents & (POLLHUP | POLLNVAL | POLLERR)))
                return false;
            if (!events)
                return true;
        }
        while (XPending(d)) {
            XEvent ev;
            XNextEvent(d, &ev);
        }
        XDamageSubtract(d, damage, None, None);
        int64_t remaining = due - monotonic_ns();
        if (remaining <= lead)
            return true;
        XFlush(d);
        timeout = (int)((remaining + lead + 999999) / 1000000);
    }
}

static int video(Display *d, int fd) {
    uint8_t fps;
    if (recv(fd, &fps, 1, 0) != 1 || (fps != 30 && fps != 60 && fps != 90 && fps != 120))
        return 1;
    if (range_mode())
        return range_video(fd, fps);
    int screen = DefaultScreen(d);
    int event, error;
    if (DisplayWidth(d, screen) != Width || DisplayHeight(d, screen) != Height ||
        !XShmQueryExtension(d) || !XDamageQueryExtension(d, &event, &error))
        return 1;
    XShmSegmentInfo shared = {0};
    XImage *img = XShmCreateImage(d, DefaultVisual(d, screen), DefaultDepth(d, screen), ZPixmap, NULL,
                                  &shared, Width, Height);
    if (!img || img->bits_per_pixel != 32 || img->byte_order != LSBFirst || img->red_mask != 0xff0000 ||
        img->green_mask != 0xff00 || img->blue_mask != 0xff)
        return 1;
    shared.shmid = shmget(IPC_PRIVATE, (size_t)img->bytes_per_line * Height, IPC_CREAT | 0600);
    if (shared.shmid < 0)
        return 1;
    shared.shmaddr = img->data = shmat(shared.shmid, NULL, 0);
    // Linux permits Xvfb to attach while this process still has a mapping.
    shmctl(shared.shmid, IPC_RMID, NULL);
    if (img->data == (char *)-1 || !XShmAttach(d, &shared))
        return 1;
    Window root = RootWindow(d, screen);
    Damage damage = XDamageCreate(d, root, XDamageReportNonEmpty);
    struct pollfd display = {.fd = ConnectionNumber(d), .events = POLLIN};
    bool align = getenv("VIRTAX_GAMECAST") && !getenv("VIRTAX_PORTABLE");
    const int64_t lead = fps == 120 ? 6000000 : fps == 90 ? 7800000 : 3500000;
    int64_t next = 0;
    char request;
    // A credit from the host permits one new frame. Never build a queue of
    // stale pictures while the encoder is blocked or the browser disconnects.
    while (recv(fd, &request, 1, 0) == 1 && request == 'f') {
        if (!align)
            wait_until(next);
        if (!redraw(d, &display, damage, align ? next : 0, lead))
            break;
        // Three 90 Hz captures span four game presents. Bound the early
        // side of that cadence to smooth the alternating frame intervals.
        if (align && fps == 90)
            wait_until(next - 3200000);
        int64_t now = monotonic_ns();
        if (now > next + 1000000000 / fps)
            next = now;
        next += 1000000000 / fps;
        if (!XShmGetImage(d, root, img, 0, 0, AllPlanes) ||
            ARGBToNV12((uint8_t *)img->data, img->bytes_per_line, nv12, Width, nv12 + Pixels, Width,
                       Width, Height) != 0 ||
            !send_frame(fd))
            break;
    }
    XDamageDestroy(d, damage);
    XShmDetach(d, &shared);
    XDestroyImage(img);
    shmdt(shared.shmaddr);
    return 0;
}

// The host initiates this optional one-client video path. The conventional
// loopback video tunnel remains available to workers without the bridge.
static int video_listener(void) {
    int fd = socket(AF_VSOCK, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    struct sockaddr_vm addr = {.svm_family = AF_VSOCK, .svm_port = Port, .svm_cid = VMADDR_CID_ANY};
    if (bind(fd, (void *)&addr, sizeof(addr)) || listen(fd, 1)) {
        close(fd);
        return -1;
    }
    return fd;
}

static void release(Display *d, bool keys[256], bool buttons[6]) {
    for (int i = 1; i < 256; ++i)
        if (keys[i]) {
            XTestFakeKeyEvent(d, i, False, 0);
            keys[i] = false;
        }
    for (int i = 1; i < 6; ++i)
        if (buttons[i]) {
            XTestFakeButtonEvent(d, i, False, 0);
            buttons[i] = false;
        }
}

static bool enqueue(RangeInput *queue, RangeEvent event) {
    if (range_push(queue, event))
        return true;
    // Backpressure protects ordered input if the renderer falls behind.
    int64_t deadline = monotonic_ns() + 2000000000;
    do {
        usleep(500);
        if (range_push(queue, event))
            return true;
    } while (monotonic_ns() < deadline);
    return false;
}

static int range_controls(int fd) {
    int file = range_file(O_RDWR);
    if (file < 0)
        return 1;
    // A reconnect must wait for the old writer's release-all event.
    if (flock(file, LOCK_EX)) {
        close(file);
        return 1;
    }
    RangeSurface *surface = mmap(NULL, sizeof(*surface), PROT_READ | PROT_WRITE, MAP_SHARED, file, 0);
    if (surface == MAP_FAILED) {
        close(file);
        return 1;
    }
    RangeEvent event;
    bool ok = true;
    while (ok && recv(fd, &event, sizeof(event), MSG_WAITALL) == sizeof(event)) {
        if ((event.op == RangeMove && event.x >= -4096 && event.x <= 4096 && event.y >= -4096 &&
             event.y <= 4096) ||
            (event.op == RangeKey && event.x > 0 && event.x <= 0xffff &&
             (event.y == 0 || event.y == 1)) ||
            (event.op == RangeButton && event.x > 0 && event.x < 6 && (event.y == 0 || event.y == 1)) ||
            event.op == RangeRelease)
            ok = enqueue(&surface->input, event);
    }
    bool released = enqueue(&surface->input, (RangeEvent){.op = RangeRelease});
    munmap(surface, sizeof(*surface));
    close(file);
    return ok && released ? 0 : 1;
}

static int desktop_controls(Display *d, int fd) {
    bool keys[256] = {0}, buttons[6] = {0};
    int32_t packet[3]; // little-endian opcode, value, value
    while (recv(fd, packet, sizeof(packet), MSG_WAITALL) == sizeof(packet)) {
        int op = packet[0], x = packet[1], y = packet[2];
        if (op == 1 && x > 0 && x <= 0xffff && (y == 0 || y == 1)) {
            KeyCode code = XKeysymToKeycode(d, x);
            if (code && keys[code] != y) {
                XTestFakeKeyEvent(d, code, y, 0);
                keys[code] = y;
            }
        } else if (op == 2 && x > 0 && x < 6 && (y == 0 || y == 1) && buttons[x] != y) {
            XTestFakeButtonEvent(d, x, y, 0);
            buttons[x] = y;
        } else if (op == 3 && x >= -4096 && x <= 4096 && y >= -4096 && y <= 4096) {
            XTestFakeRelativeMotionEvent(d, x, y, 0);
        } else if (op == 4 && x >= 0 && x < Width && y >= 0 && y < Height) {
            // Absolute XTest motion would expose menu coordinates as raw aim deltas.
            XWarpPointer(d, None, DefaultRootWindow(d), 0, 0, 0, 0, x, y);
        } else if (op == 5) {
            release(d, keys, buttons);
        }
        XFlush(d);
    }
    release(d, keys, buttons);
    XSync(d, False);
    return 0;
}

// A second duplex tunnel keeps input and audio independent of video. The
// recorder writes stereo PCM directly into the returning half of the socket.
static int controls(Display *d, int fd) {
    pid_t recorder = fork();
    if (recorder == -1)
        return 1;
    if (!recorder) {
        if (dup2(fd, STDOUT_FILENO) == -1)
            _exit(1);
        execlp("parec", "parec", "--device=lab.monitor", "--raw", "--rate=48000", "--channels=2",
               "--format=s16le", "--latency-msec=10", (char *)NULL);
        _exit(1);
    }
    int result = range_mode() ? range_controls(fd) : desktop_controls(d, fd);
    kill(recorder, SIGTERM);
    waitpid(recorder, NULL, 0);
    return result;
}

static bool cursor_hidden(Display *d) {
    XFixesCursorImage *image = XFixesGetCursorImage(d);
    if (!image)
        return false;
    // Wine and native toolkits install a transparent cursor during mouse look.
    bool hidden = true;
    for (int i = 0; hidden && i < image->width * image->height; ++i)
        hidden = !(image->pixels[i] & 0xff000000);
    XFree(image);
    return hidden;
}

// A third tunnel reports when the game takes or frees the mouse. It sends
// one byte per change, starting with the current state.
static int cursor(Display *d, int fd) {
    int event, error, last = -1, sent = -1;
    if (!XFixesQueryExtension(d, &event, &error))
        return 1;
    struct pollfd host = {.fd = fd, .events = POLLIN};
    for (;;) {
        // The host never sends more. Anything readable is its hangup.
        int ready = poll(&host, 1, 20);
        if (ready > 0 || (ready < 0 && errno != EINTR))
            return 0;
        int hidden = cursor_hidden(d);
        // Two equal samples skip the blank frame between some cursors.
        if (hidden == last && hidden != sent) {
            uint8_t state = hidden;
            if (send(fd, &state, 1, MSG_NOSIGNAL) != 1)
                return 0;
            sent = hidden;
        }
        last = hidden;
    }
}

static int window_gone(Display *d, XErrorEvent *event) {
    (void)d;
    if (event->error_code != BadWindow)
        _exit(1);
    return 0;
}

// A new private X server starts empty. Wait until a portable game has
// actually mapped a window before the worker primes video and pauses it.
static bool game_visible(Display *d) {
    XErrorHandler previous = XSetErrorHandler(window_gone);
    Window visible = None;
    for (int i = 0; i < 500; ++i) {
        Window root, parent, *children = NULL, found = None;
        unsigned int count;
        if (!XQueryTree(d, DefaultRootWindow(d), &root, &parent, &children, &count))
            break;
        for (unsigned int j = 0; j < count; ++j) {
            XWindowAttributes attrs;
            if (XGetWindowAttributes(d, children[j], &attrs) && attrs.map_state == IsViewable &&
                attrs.class == InputOutput && attrs.width >= 200 && attrs.height >= 120) {
                found = children[j];
                break;
            }
        }
        XFree(children);
        if (found != None && found == visible) {
            XSetErrorHandler(previous);
            return true;
        }
        visible = found;
        usleep(50000);
    }
    XSetErrorHandler(previous);
    return false;
}

int main(int argc, char **argv) {
    if (!getenv("DISPLAY") || strcmp(getenv("DISPLAY"), ":1") || !getenv("PULSE_SINK") ||
        strcmp(getenv("PULSE_SINK"), "lab"))
        return 1;
    // Some Windows launchers fail to repaint parts of their embedded browser
    // after another window closes. Keep a backing pixmap for each top-level
    // window for the whole desktop session, even between player connections.
    Display *desktop = NULL;
    if (argc > 1) {
        bool game = !strcmp(argv[1], "--game");
        if (argc != 2 || (!game && strcmp(argv[1], "--composite")))
            return 1;
        int event, error, major, minor;
        desktop = XOpenDisplay(NULL);
        if (!desktop || !XCompositeQueryExtension(desktop, &event, &error) ||
            !XCompositeQueryVersion(desktop, &major, &minor)) {
            fputs("Guest display needs the Composite extension\n", stderr);
            return 1;
        }
        XCompositeRedirectSubwindows(desktop, DefaultRootWindow(desktop), CompositeRedirectAutomatic);
        XSync(desktop, False);
        if (game && !game_visible(desktop)) {
            fputs("The game did not display a window\n", stderr);
            return 1;
        }
        // A shader builder only checks the window. It must never accept
        // audio, input or video connections from a player.
        if (game && getenv("VIRTAX_BUILD_SHADERS")) {
            XCloseDisplay(desktop);
            return 0;
        }
    }
    signal(SIGCHLD, SIG_IGN);
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_in address = {
        .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK), .sin_port = htons(Port)};
    if (listener < 0 || bind(listener, (void *)&address, sizeof(address)) || listen(listener, 4)) {
        perror("Gamecast guest socket");
        return 1;
    }
    int local = getenv("VIRTAX_GAMECAST") ? video_listener() : -1;
    struct pollfd fds[] = {{.fd = listener, .events = POLLIN}, {.fd = local, .events = POLLIN}};
    puts(local >= 0 ? "Guest relay ready (vsock video)" : "Guest relay ready");
    fflush(stdout);
    for (;;) {
        if (poll(fds, 2, -1) < 0) {
            if (errno == EINTR)
                continue;
            return 1;
        }
        if (!((fds[0].revents | fds[1].revents) & POLLIN))
            return 1;
        bool direct = fds[1].revents & POLLIN;
        struct sockaddr_vm peer = {0};
        socklen_t n = sizeof(peer);
        int fd = direct ? accept4(local, (void *)&peer, &n, SOCK_CLOEXEC)
                        : accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR)
                continue;
            return 1;
        }
        if (direct &&
            (n != sizeof(peer) || peer.svm_family != AF_VSOCK || peer.svm_cid != VMADDR_CID_HOST)) {
            close(fd);
            continue;
        }
        pid_t child = fork();
        if (child == 0) {
            close(listener);
            if (local >= 0)
                close(local);
            if (desktop)
                close(ConnectionNumber(desktop));
            signal(SIGCHLD, SIG_DFL);
            int one = 1;
            if (!direct)
                setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
            char role;
            if (recv(fd, &role, 1, 0) != 1 || (role != 'v' && (direct || (role != 'a' && role != 'c'))))
                return 1;
            bool headless = range_mode();
            // The built-in range has no desktop and never shows a cursor.
            if (headless && role == 'c')
                return 1;
            Display *d = headless ? NULL : XOpenDisplay(NULL);
            if (!headless && !d)
                return 1;
            int result = role == 'v' ? video(d, fd) : role == 'c' ? cursor(d, fd) : controls(d, fd);
            if (d)
                XCloseDisplay(d);
            return result;
        }
        close(fd);
        if (child == -1)
            return 1;
    }
}
