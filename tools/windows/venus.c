// Guest side of Gamecast for a disposable Virtax VM. Only listen on the
// guest loopback. Each vx tunnel has one role for its entire lifetime.
#define _GNU_SOURCE
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XShm.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xcomposite.h>
#include <X11/extensions/Xdamage.h>
#include <errno.h>
#include <libyuv/convert_from_argb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/shm.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { Width = 1920, Height = 1080, Pixels = Width * Height, Port = 4731 };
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

static int video(Display *d, int fd) {
    uint8_t fps;
    if (recv(fd, &fps, 1, 0) != 1 || (fps != 60 && fps != 120))
        return 1;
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
    int64_t next = 0;
    char request;
    // A credit from the host permits one new frame. Never build a queue of
    // stale pictures while the encoder is blocked or the browser disconnects.
    while (recv(fd, &request, 1, 0) == 1 && request == 'f') {
        int64_t now = monotonic_ns();
        if (next > now) {
            struct timespec until = {next / 1000000000, next % 1000000000};
            while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &until, NULL) == EINTR) {
            }
        }
        if (now > next + 1000000000 / fps)
            next = now;
        next += 1000000000 / fps;
        // The game's present clock can drift relative to ours. Wait for a
        // redraw after the deadline, with a refresh for a completely idle
        // screen. Clear damage before the read so we can't miss the next one.
        if (!XPending(d) && poll(&display, 1, 100) < 0 && errno != EINTR)
            break;
        while (XPending(d)) {
            XEvent ev;
            XNextEvent(d, &ev);
        }
        XDamageSubtract(d, damage, None, None);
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
            XTestFakeMotionEvent(d, 0, x, y, 0);
        } else if (op == 5) {
            release(d, keys, buttons);
        }
        XFlush(d);
    }
    release(d, keys, buttons);
    XSync(d, False);
    kill(recorder, SIGTERM);
    waitpid(recorder, NULL, 0);
    return 0;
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
        if (argc != 2 || strcmp(argv[1], "--composite"))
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
    }
    signal(SIGCHLD, SIG_IGN);
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_in address = {
        .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK), .sin_port = htons(Port)};
    if (listener < 0 || bind(listener, (void *)&address, sizeof(address)) || listen(listener, 4)) {
        perror("Gamecast guest socket");
        return 1;
    }
    puts("Guest relay ready");
    fflush(stdout);
    for (;;) {
        int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR)
                continue;
            return 1;
        }
        pid_t child = fork();
        if (child == 0) {
            close(listener);
            if (desktop)
                close(ConnectionNumber(desktop));
            signal(SIGCHLD, SIG_DFL);
            int one = 1;
            setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
            char role;
            if (recv(fd, &role, 1, 0) != 1 || (role != 'v' && role != 'a'))
                return 1;
            Display *d = XOpenDisplay(NULL);
            if (!d)
                return 1;
            int result = role == 'v' ? video(d, fd) : controls(d, fd);
            XCloseDisplay(d);
            return result;
        }
        close(fd);
        if (child == -1)
            return 1;
    }
}
