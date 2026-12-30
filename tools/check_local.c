// Use the same headless OpenGL context as the two local games.
#include "platform.h"
#include <stdio.h>

int main(void) {
    printf("Software renderer: %s\n", open_graphics(true));
    close_graphics();
    return 0;
}
