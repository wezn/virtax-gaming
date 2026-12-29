// The hot patch loaded by the test runner in a fresh clone. The locked gate
// spans [366,386] after accounting for the player's hitbox.
int gate_blocks(int from, int to) { return from <= 386 && to >= 366; }
