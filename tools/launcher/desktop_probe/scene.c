// Native render and input markers for a disposable host desktop.
// Use the same shader again offline to recover a matched original by ID.
#define GL_GLEXT_PROTOTYPES
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GL/gl.h>
#include <X11/Xlib.h>
#include <X11/extensions/XShm.h>
#include <X11/keysym.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/shm.h>
#include <time.h>
#include <unistd.h>

static void check(int ok, const char *why) {
    if (!ok) {
        fprintf(stderr, "desktop probe: %s\n", why);
        exit(1);
    }
}

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static GLuint shader(GLenum type, const char *source) {
    GLuint id = glCreateShader(type);
    glShaderSource(id, 1, &source, NULL);
    glCompileShader(id);
    GLint compiled;
    glGetShaderiv(id, GL_COMPILE_STATUS, &compiled);
    if (!compiled) {
        char log[1024];
        glGetShaderInfoLog(id, sizeof(log), NULL, log);
        fprintf(stderr, "%s\n", log);
        exit(1);
    }
    return id;
}

static GLuint program(int width, int height) {
    // Device EGL does not use Xvfb's software OpenGL implementation.
    PFNEGLQUERYDEVICESEXTPROC devices = (void *)eglGetProcAddress("eglQueryDevicesEXT");
    PFNEGLGETPLATFORMDISPLAYEXTPROC display = (void *)eglGetProcAddress("eglGetPlatformDisplayEXT");
    EGLDeviceEXT device;
    EGLint count;
    check(devices && display && devices(1, &device, &count) && count, "missing EGL device");
    EGLDisplay gpu = display(EGL_PLATFORM_DEVICE_EXT, device, NULL);
    check(eglInitialize(gpu, NULL, NULL) && eglBindAPI(EGL_OPENGL_API), "EGL initialization");
    const EGLint config[] = {EGL_SURFACE_TYPE,
                             EGL_PBUFFER_BIT,
                             EGL_RENDERABLE_TYPE,
                             EGL_OPENGL_BIT,
                             EGL_RED_SIZE,
                             8,
                             EGL_GREEN_SIZE,
                             8,
                             EGL_BLUE_SIZE,
                             8,
                             EGL_ALPHA_SIZE,
                             8,
                             EGL_NONE};
    EGLConfig chosen;
    check(eglChooseConfig(gpu, config, &chosen, 1, &count) && count, "RGBA8");
    const EGLint dimensions[] = {EGL_WIDTH, width, EGL_HEIGHT, height, EGL_NONE};
    EGLSurface target = eglCreatePbufferSurface(gpu, chosen, dimensions);
    EGLContext context = eglCreateContext(gpu, chosen, EGL_NO_CONTEXT, NULL);
    check(eglMakeCurrent(gpu, target, target, context), "render target");
    check(strstr((const char *)glGetString(GL_VENDOR), "NVIDIA") != NULL, "expected NVIDIA renderer");
    GLint viewport[4], red, green, blue;
    glGetIntegerv(GL_VIEWPORT, viewport);
    glGetIntegerv(GL_RED_BITS, &red);
    glGetIntegerv(GL_GREEN_BITS, &green);
    glGetIntegerv(GL_BLUE_BITS, &blue);
    check(viewport[2] == width && viewport[3] == height && red == 8 && green == 8 && blue == 8,
          "unexpected viewport or component precision");
    char source[65536];
    FILE *file = fopen("scene.frag", "r");
    check(file != NULL, "fragment shader");
    size_t n = fread(source, 1, sizeof(source) - 1, file);
    check(feof(file), "fragment size");
    source[n] = 0;
    fclose(file);
    GLuint p = glCreateProgram();
    glAttachShader(p,
                   shader(GL_VERTEX_SHADER,
                          "#version 330 core\nvoid main(){"
                          "gl_Position=vec4((gl_VertexID==1)?3.:-1.,(gl_VertexID==2)?3.:-1.,0.,1.);}"));
    glAttachShader(p, shader(GL_FRAGMENT_SHADER, source));
    glLinkProgram(p);
    GLint linked;
    glGetProgramiv(p, GL_LINK_STATUS, &linked);
    check(linked, "shader link");
    glUseProgram(p);
    glUniform2f(glGetUniformLocation(p, "screen"), width, height);
    GLuint vao, texture;
    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    unsigned char hud[512 * 128 * 4];
    file = fopen("hud.rgba", "rb");
    check(file && fread(hud, 1, sizeof(hud), file) == sizeof(hud), "text overlay");
    fclose(file);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 512, 128, 0, GL_RGBA, GL_UNSIGNED_BYTE, hud);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    return p;
}

int main(int argc, char **argv) {
    if (argc != 4)
        return 2;
    const int height = atoi(argv[1]), width = height * 16 / 9, hz = atoi(argv[2]);
    const int replay = !strcmp(argv[3], "raw");
    check((height == 1080 || height == 1440 || height == 2160) && hz > 0 && hz <= 240, "invalid mode");
    GLuint p = program(width, height);
    GLint flight = glGetUniformLocation(p, "flight"), state = glGetUniformLocation(p, "state");
    Display *x = NULL;
    Window target = 0;
    GC gc = NULL;
    int key = 0;
    XImage *image = NULL;
    XShmSegmentInfo shm = {0};
    const size_t bytes = (size_t)width * height * 4;
    unsigned char *pixels;
    if (replay) {
        pixels = malloc(bytes);
        check(pixels != NULL, "frame memory");
    } else {
        check(argv[3][0] == ':' && (x = XOpenDisplay(argv[3])) && DisplayWidth(x, 0) == width &&
                  DisplayHeight(x, 0) == height && DefaultDepth(x, 0) == 24,
              "private display dimensions");
        target = DefaultRootWindow(x);
        gc = DefaultGC(x, 0);
        key = XKeysymToKeycode(x, XK_space);
        image = XShmCreateImage(x, DefaultVisual(x, 0), 24, ZPixmap, NULL, &shm, width, height);
        check(image && image->bits_per_pixel == 32 && image->bytes_per_line == width * 4,
              "XShm format");
        shm.shmid = shmget(IPC_PRIVATE, bytes, IPC_CREAT | 0600);
        check(shm.shmid >= 0, "shared picture");
        shm.shmaddr = shmat(shm.shmid, NULL, 0);
        shmctl(shm.shmid, IPC_RMID, NULL);
        check(shm.shmaddr != (void *)-1 && XShmAttach(x, &shm), "XShm attach");
        image->data = shm.shmaddr;
        pixels = (unsigned char *)image->data;
        XSync(x, False);
        printf("%d %d %s\n", width, height, glGetString(GL_RENDERER));
        fflush(stdout);
    }
    double start = now();
    int id = 0, pressed = 0;
    while (replay ? scanf("%d %d", &id, &pressed) == 2 : now() - start < 120) {
        if (!replay) {
            char keys[32];
            XQueryKeymap(x, keys);
            pressed = (keys[key / 8] >> (key % 8)) & 1;
        }
        double t = (double)id / hz;
        glUniform4f(flight, sin(t * .91) * 4, 6 + sin(t * 1.67) * 2, fmod(t * 53, 1200),
                    .18 * sin(t * 1.3));
        glUniform4f(state, 0, 0, id, pressed);
        glDrawArrays(GL_TRIANGLES, 0, 3);
        glReadPixels(0, 0, width, height, GL_BGRA, GL_UNSIGNED_BYTE, pixels);
        check(glGetError() == GL_NO_ERROR, "render or readback");
        if (replay) {
            check(fwrite(pixels, 1, bytes, stdout) == bytes, "raw output");
            continue;
        }
        XShmPutImage(x, target, gc, image, 0, 0, 0, 0, width, height, False);
        XSync(x, False);
        const double at = now();
        printf("%d %.6f\n", id++, at);
        fflush(stdout);
        const double remaining = start + (double)id / hz - at;
        if (remaining > 0)
            usleep(remaining * 1e6);
        else if (remaining < -.02)
            start = at - (double)id / hz;
    }
    return 0;
}
