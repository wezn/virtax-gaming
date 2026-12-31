// The offline Range and its capture process share this guest RAM only.
// One producer publishes complete BGRA frames. A slow reader can always
// skip to the latest frame without holding up the game's message pump.
#ifndef RANGE_SURFACE_H
#define RANGE_SURFACE_H

#include <stdbool.h>
#include <stdint.h>

enum { RangeWidth = 1920, RangeHeight = 1080, RangeStride = RangeWidth * 4, RangeSlots = 4 };

// The same three little-endian words as the guest control socket. The
// relay writes in arrival order. Only the game advances the read index.
enum { RangeKey = 1, RangeButton = 2, RangeMove = 3, RangeRelease = 5, RangeCapacity = 1024 };
typedef struct {
    int32_t op, x, y;
} RangeEvent;
_Static_assert(sizeof(RangeEvent) == 12, "Unexpected guest input layout");

typedef struct {
    uint32_t read, written;
    RangeEvent events[RangeCapacity];
} RangeInput;

static inline bool range_push(RangeInput *q, RangeEvent event) {
    uint32_t end = __atomic_load_n(&q->written, __ATOMIC_RELAXED);
    // Leave space to release every held control even if the player
    // disconnects while the guest is too busy to drain more input.
    uint32_t limit = event.op == RangeRelease ? RangeCapacity : RangeCapacity - 1;
    if (end - __atomic_load_n(&q->read, __ATOMIC_ACQUIRE) >= limit)
        return false;
    q->events[end % RangeCapacity] = event;
    __atomic_store_n(&q->written, end + 1, __ATOMIC_RELEASE);
    return true;
}

static inline bool range_pop(RangeInput *q, RangeEvent *event) {
    uint32_t start = __atomic_load_n(&q->read, __ATOMIC_RELAXED);
    if (start == __atomic_load_n(&q->written, __ATOMIC_ACQUIRE))
        return false;
    *event = q->events[start % RangeCapacity];
    __atomic_store_n(&q->read, start + 1, __ATOMIC_RELEASE);
    return true;
}

typedef struct {
    uint32_t serial;
    // The last control included in each completed frame.
    uint32_t consumed[RangeSlots];
    uint8_t padding[64 - (RangeSlots + 1) * sizeof(uint32_t)];
    uint8_t frames[RangeSlots][RangeHeight * RangeStride];
    RangeInput input;
} RangeSurface;

static inline unsigned range_slot(uint32_t serial) { return serial % RangeSlots; }

// Capture compares the queue's write position with a recently rendered
// frame. They are less than half a counter apart, including at rollover.
static inline bool range_pending(uint32_t target, uint32_t consumed) {
    return target != consumed && target - consumed < UINT32_C(0x80000000);
}

// The producer may already be writing the slot after its last publication.
// Unsigned subtraction also works across the 32-bit frame counter rollover.
static inline bool range_intact(uint32_t serial, uint32_t published) {
    return published - serial < RangeSlots - 1;
}

#endif
