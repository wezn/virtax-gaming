#pragma once

// One input boundary per move. Everything runs on the same OpenGL 3.3 thread.
// Do not retain a browser connection or host credential in the guest.
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { MOMENT_PLAYING, MOMENT_WON, MOMENT_OVER } MomentPhase;
typedef struct {
    uint64_t fingerprint; // An observation for verification, never used to restore the game.
    int score;
    MomentPhase phase;
} MomentState;

void moment_start(uint32_t variant); // Random on hardware, fixed in preview or supplied by a replay.
void moment_action(unsigned button); // One-based index in moment.json.
void moment_draw(float fraction);    // Render into the bound 1280x720 FBO. No simulation updates.
MomentState moment_inspect(void);    // Observe the current position without advancing it.

#ifdef __cplusplus
}
#endif
