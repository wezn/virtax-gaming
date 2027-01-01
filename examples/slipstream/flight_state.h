// The entire save format. No input, sockets, paths, user data or graphics objects.
// The library host checks the same limits before storing or sending a flight.
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/time.h>

struct flight {
    float x, y, z, vx, vy, flash, speed;
    uint32_t gates, hits, hit_mask;
    double elapsed;
    unsigned char marker[16];
};

_Static_assert(sizeof(struct flight) == 64 && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__,
               "Slipstream save layout");

static const struct flight start = {.y = 5};
static const unsigned char empty_marker[16];

static int valid_flight(const struct flight *s) {
    return s->gates <= 24 && s->hits == (unsigned)__builtin_popcount(s->hit_mask) &&
           !(s->hit_mask >> s->gates) && s->elapsed > 0 && s->elapsed < 60 && s->x >= -8 && s->x <= 8 &&
           s->y >= 1.5 && s->y <= 10 && s->z > 0 && s->z >= 55 * s->gates &&
           s->z < 55 * (s->gates + 1) && s->z < 1323 && fabsf(s->vx) <= 13 && fabsf(s->vy) <= 9 &&
           fabsf(s->flash) <= 1 && s->speed > 0 && s->speed <= 48 &&
           memcmp(s->marker, empty_marker, sizeof s->marker);
}

// Only the library host can send this record. The ordinary keyboard protocol
// has a six-bit mask. A read or import ends this connection with time frozen.
#define FLIGHT_STATE 0x80000040u
enum { PARK = 0, PLAY = 1, FIRST_PICTURE = 2, IMPORT = sizeof(struct flight) };

static int exchange_flight(int fd, struct flight *s, uint32_t op) {
    if (op == IMPORT) {
        // Never rewind a played VM. Only a verified clean machine can import.
        struct flight next;
        struct timeval timeout = {.tv_sec = 1};
        if (s->elapsed || setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout) ||
            recv(fd, &next, sizeof next, MSG_WAITALL) != sizeof next || !valid_flight(&next))
            return -1;
        *s = next;
    } else if (op != PARK && op != PLAY) {
        return -1;
    }
    // Mint the private marker in the played guest, never the clean checkpoint.
    char reply[5 + 2 * sizeof *s + 1] = "VXF1 ";
    size_t n = 5;
    if (s->elapsed > 0) {
        if (!memcmp(s->marker, empty_marker, sizeof s->marker) &&
            getrandom(s->marker, sizeof s->marker, 0) != sizeof s->marker)
            return -1;
        if (!valid_flight(s))
            return -1;
        const unsigned char *bytes = (const unsigned char *)s;
        const char hex[] = "0123456789abcdef";
        for (size_t i = 0; i < sizeof *s; i++) {
            reply[n++] = hex[bytes[i] >> 4];
            reply[n++] = hex[bytes[i] & 15];
        }
    }
    reply[n++] = '\n';
    return send(fd, reply, n, MSG_NOSIGNAL) == (ssize_t)n ? 0 : -1;
}
