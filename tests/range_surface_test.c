// Run the real capture loop on private RAM with a deterministic writer.
// Force publications halfway through NV12 conversion, including UINT32_MAX
// rollover. No X server, game, video encoder or GPU is involved.
#define _GNU_SOURCE
#include "range_surface.h"
#include <assert.h>
#include <fcntl.h>
#include <libyuv/convert_from_argb.h>
#include <pthread.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static RangeSurface *producer;
static int ram, advance, conversions;
static uint8_t rate;

static int open_surface(const char *path, int flags) {
    assert(!strcmp(path, "/dev/shm/virtax-range.bgra") && (flags & O_NOFOLLOW));
    return dup(ram);
}

static void publish(uint32_t id, int gray) {
    memset(producer->frames[range_slot(id)], gray, RangeHeight * RangeStride);
    __atomic_exchange_n(&producer->serial, id, __ATOMIC_SEQ_CST);
}

static int interrupted_conversion(const uint8_t *src, int stride, uint8_t *y, int ys, uint8_t *uv,
                                  int uvs, int w, int h) {
    conversions++;
    if (conversions > 1)
        return ARGBToNV12(src, stride, y, ys, uv, uvs, w, h);

    int half = h / 2;
    assert(!ARGBToNV12(src, stride, y, ys, uv, uvs, w, half));
    uint32_t id = __atomic_load_n(&producer->serial, __ATOMIC_ACQUIRE);
    for (int i = 0; i < advance; ++i)
        publish(++id, 255);
    // The writer is free to begin the next slot without publishing it.
    memset(producer->frames[range_slot(id + 1)] + half * stride, 63, half * stride);
    return ARGBToNV12(src + half * stride, stride, y + half * ys, ys, uv + (half / 2) * uvs, uvs, w,
                      half);
}

// Substitute only the input file and the point at which the writer advances.
#define open open_surface
#define ARGBToNV12 interrupted_conversion
#define main guest_main
#include "venus.c"
#undef main
#undef ARGBToNV12
#undef open

static void *capture(void *peer) {
    int fd = *(int *)peer;
    assert(!range_video(fd, rate));
    close(fd);
    return NULL;
}

static void verify(uint32_t start) {
    static uint8_t image[sizeof nv12];
    int pair[2];
    pthread_t reader;
    conversions = 0;
    publish(start, 0);
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    assert(!pthread_create(&reader, NULL, capture, &pair[1]));
    assert(write(pair[0], "f", 1) == 1);
    assert(recv(pair[0], image, sizeof image, MSG_WAITALL) == sizeof image);
    close(pair[0]);
    assert(!pthread_join(reader, NULL));

    bool retry = advance >= RangeSlots - 1;
    assert(conversions == (retry ? 2 : 1));
    // Y must be solid black or white in limited range. Chroma stays neutral.
    for (size_t i = 0; i < Pixels; ++i)
        assert(image[i] == (retry ? 235 : 16));
    for (size_t i = Pixels; i < sizeof image; ++i)
        assert(image[i] == 128);
}

static void *forward(void *peer) {
    int fd = *(int *)peer;
    assert(!range_controls(fd));
    close(fd);
    return NULL;
}

static void verify_controls(void) {
    RangeInput *q = &producer->input;
    q->read = q->written = UINT32_MAX - 3;
    // Several full turns of the queue cross a counter rollover. Check
    // signed deltas, event order and release on a short final message.
    static RangeEvent moves[RangeCapacity * 4];
    for (int i = 0; i < RangeCapacity * 4; ++i)
        moves[i] = (RangeEvent){RangeMove, i, -i};
    RangeEvent events[] = {
        {RangeButton, 1, 1}, {RangeButton, 1, 0},  {RangeKey, 'r', 1},
        {RangeKey, 'r', 0},  {RangeRelease, 0, 0}, {RangeKey, ' ', 1},
    };
    RangeEvent ignored[] = {
        {RangeMove, 4097, 0}, {RangeMove, 0, -4097}, {4, 20, 10},        {RangeKey, 0, 1},
        {RangeButton, 6, 1},  {RangeButton, 1, 2},   {RangeKey, 'r', 1},
    };
    int pair[2];
    pthread_t writer;
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    assert(!pthread_create(&writer, NULL, forward, &pair[1]));
    assert(write(pair[0], moves, sizeof moves) == sizeof moves);
    assert(write(pair[0], events, sizeof events) == sizeof events);
    assert(write(pair[0], ignored, sizeof ignored - 1) == sizeof ignored - 1);
    close(pair[0]);
    RangeEvent actual;
    for (int i = 0; i < RangeCapacity * 4; ++i) {
        while (!range_pop(q, &actual))
            usleep(100);
        assert(!memcmp(&actual, &moves[i], sizeof actual));
    }
    assert(!pthread_join(writer, NULL));
    for (unsigned i = 0; i < sizeof events / sizeof events[0]; ++i) {
        assert(range_pop(q, &actual));
        assert(!memcmp(&actual, &events[i], sizeof actual));
    }
    assert(range_pop(q, &actual) && actual.op == RangeRelease);
    assert(!range_pop(q, &actual));
}

static void verify_opening(void) {
    assert(!range_pending(7, 7));
    assert(range_pending(7, 6));
    assert(!range_pending(7, 8));
    assert(range_pending(0, UINT32_MAX));
    assert(!range_pending(UINT32_MAX, 0));

    const int64_t tick = 1000000000 / 120;
    const int64_t now = 1000000000;
    for (int fps = 30; fps <= 120; fps += 30) {
        RangeClock clock = {.period = 1000000000 / fps};
        assert(!first_live_frame(&clock, now));
        clock.next = now + clock.period;
        RangeClock continuous = clock;
        // Back-to-back credits are already playing. Later gaps must not
        // turn them into a fresh opening, even at 30 fps.
        assert(!first_live_frame(&continuous, now + 1));
        assert(!first_live_frame(&continuous, now + 2 * tick));
        assert(continuous.next == clock.next);
        // A delayed second credit may rebase exactly once.
        assert(first_live_frame(&clock, now + tick) == now + 3 * tick);
        assert(!clock.next);
        clock.next = now + tick + clock.period;
        assert(!first_live_frame(&clock, now + 4 * tick));
        assert(clock.next == now + tick + clock.period);
    }
}

static void verify_capture_window(void) {
    const int64_t tick = 1000000000 / 120;
    const int64_t start = 1000000000;
    RangeClock clock = {.period = 1000000000 / 60};
    assert(range_window(&clock, 60, -1500000) == -1500000);
    clock.next = start;
    clock.selected = start - clock.period;
    assert(range_window(&clock, 60, start) == start - 750000);
    for (int fps = 30; fps <= 120; fps += 30)
        if (fps != 60)
            assert(range_window(&clock, fps, start) == start);
    // Never move the deadline back after a late read.
    clock.selected = start - clock.period + 1000000;
    assert(range_window(&clock, 60, start) == start);
    assert(range_retry(42, 42, start, start + tick) == start + 500000);
    assert(range_retry(UINT32_MAX, 0, start, start + 100) == start + 100);
    assert(!range_retry(UINT32_MAX, 1, start, start + tick));
    assert(!range_retry(42, 43, start, start));
    assert(!range_retry(42, 43, start + 1, start));

    // Even a fast producer cannot advance the clock each frame. Once
    // aligned, two new draws arrive per read over a full scoring interval.
    clock.selected = start - clock.period;
    for (int i = 0; i < 1200; ++i) {
        const int64_t due = start + i * clock.period;
        int64_t read_at = range_window(&clock, 60, due);
        assert(read_at >= due - tick && read_at <= due);
        assert(read_at >= clock.selected + clock.period - 750000);
        assert(!range_retry(1, 3, read_at, due));
        clock.selected = read_at;
        clock.next += clock.period;
    }
    assert(clock.selected == start + 1199 * clock.period - tick);
    assert(clock.next == start + 1200 * clock.period);
}

int main(void) {
    verify_opening();
    verify_capture_window();
    ram = memfd_create("test-range", MFD_CLOEXEC);
    assert(ram >= 0);
    assert(range_video(-1, 60) == 1); // short file
    assert(!ftruncate(ram, sizeof(RangeSurface)));
    producer = mmap(NULL, sizeof(RangeSurface), PROT_READ | PROT_WRITE, MAP_SHARED, ram, 0);
    assert(producer != MAP_FAILED);
    verify_controls();
    for (rate = 30; rate <= 120; rate += 30)
        for (advance = 1; advance <= 2 * RangeSlots; ++advance)
            for (unsigned i = 0; i < RangeSlots; ++i)
                verify(UINT32_MAX - i);
    munmap(producer, sizeof(RangeSurface));
    close(ram);
}
