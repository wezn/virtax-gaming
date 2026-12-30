// Same input and pixels as sdl2.c, via GLX and an ordinary GLFW event loop.
#include <GLFW/glfw3.h>

static int x = 308, y = 168;

static void move(GLFWwindow *window, int key, int code, int action, int mods) {
    (void)window;
    (void)code;
    (void)mods;
    if (action == GLFW_PRESS) {
        x += 32 * ((key == GLFW_KEY_RIGHT) - (key == GLFW_KEY_LEFT));
        y += 32 * ((key == GLFW_KEY_UP) - (key == GLFW_KEY_DOWN));
    }
}

int main(void) {
    if (!glfwInit())
        return 1;
    GLFWwindow *window = glfwCreateWindow(640, 360, "GLFW probe", NULL, NULL);
    if (!window)
        return 1;
    glfwMakeContextCurrent(window);
    glfwSetKeyCallback(window, move);
    while (!glfwWindowShouldClose(window)) {
        glDisable(GL_SCISSOR_TEST);
        glClearColor(16.f / 255, 32.f / 255, 48.f / 255, 1);
        glClear(GL_COLOR_BUFFER_BIT);
        glEnable(GL_SCISSOR_TEST);
        glScissor(x, y, 24, 24);
        glClearColor(240.f / 255, 192.f / 255, 64.f / 255, 1);
        glClear(GL_COLOR_BUFFER_BIT);
        glfwSwapBuffers(window);
        glfwWaitEvents();
    }
    glfwTerminate();
    return 0;
}
