// Only the compiled WebAssembly instance retains the square's position.
static int x = 616, y = 336;

__attribute__((export_name("left"))) int left(void) { return x; }

__attribute__((export_name("top"))) int top(void) { return y; }

__attribute__((export_name("move"))) void move(int key) {
    static const int dx[] = {-64, 0, 64, 0}, dy[] = {0, -64, 0, 64};
    if (key >= 0 && key < 4) {
        x += dx[key];
        y += dy[key];
    }
}
