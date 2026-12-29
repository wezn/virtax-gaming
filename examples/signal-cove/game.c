// The game owns the rules. The SDK owns the process, controls and screen.
#include "moment.h"
#include "screen.h"

// One bit per lamp, from left to right. A lit lamp contributes one point.
static unsigned lamps, previous, moves;
static MomentPhase phase;
static MomentScreen screen;

void moment_start(uint32_t variant) {
    // Every starting puzzle has a solution in two or three moves.
    static const unsigned puzzles[] = {5, 2, 3, 6};
    lamps = previous = puzzles[variant % 4];
    moves = 5;
    phase = MOMENT_PLAYING;
    screen = open_screen("board.frag");
}

void moment_action(unsigned button) {
    // Switch 1 toggles lamps 1 and 2, switch 2 all three, switch 3 lamps 2 and 3.
    static const unsigned toggle[] = {3, 7, 6};
    if (phase != MOMENT_PLAYING || button < 1 || button > 3)
        return;
    previous = lamps;
    lamps ^= toggle[button - 1];
    moves--;
    if (lamps == 7)
        phase = MOMENT_WON;
    else if (!moves)
        phase = MOMENT_OVER;
}

MomentState moment_inspect(void) {
    // Include every value that can change the outcome of the next move.
    uint64_t fingerprint = (moves << 3) | lamps;
    int score = (lamps & 1) + ((lamps >> 1) & 1) + ((lamps >> 2) & 1);
    return (MomentState){fingerprint, score, phase};
}

void moment_draw(float fraction) {
    glUseProgram(screen.program);
    glUniform4i(glGetUniformLocation(screen.program, "board"), previous, lamps, moves, phase);
    glUniform1f(glGetUniformLocation(screen.program, "progress"), fraction);
    glBindVertexArray(screen.triangle);
    glDrawArrays(GL_TRIANGLES, 0, 3);
}
