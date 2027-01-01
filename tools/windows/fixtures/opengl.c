// OpenGL 3.3 core. Report the renderer so software drawing is visible.
#include "course.h"
#include <GL/gl.h>
#include <GL/glext.h>
#include <GL/wglext.h>

static HDC dc;
static HGLRC context;
static PFNGLUNIFORM4FPROC uniform;
static GLint area, color;

static void *load(const char *name) {
    void *f = (void *)wglGetProcAddress(name);
    if (!f)
        fail(30, "device", name, (long)GetLastError());
    return f;
}

static void open(HWND window) {
    PIXELFORMATDESCRIPTOR format = {.nSize = sizeof format,
                                    .nVersion = 1,
                                    .dwFlags =
                                        PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER,
                                    .iPixelType = PFD_TYPE_RGBA,
                                    .cColorBits = 24};
    dc = GetDC(window);
    int chosen = ChoosePixelFormat(dc, &format);
    if (!chosen || !SetPixelFormat(dc, chosen, &format))
        fail(30, "device", "no OpenGL pixel format", (long)GetLastError());
    HGLRC old = wglCreateContext(dc);
    if (!old || !wglMakeCurrent(dc, old))
        fail(30, "device", "no OpenGL context", (long)GetLastError());
    PFNWGLCREATECONTEXTATTRIBSARBPROC create = load("wglCreateContextAttribsARB");
    static const int attributes[] = {WGL_CONTEXT_MAJOR_VERSION_ARB,
                                     3,
                                     WGL_CONTEXT_MINOR_VERSION_ARB,
                                     3,
                                     WGL_CONTEXT_PROFILE_MASK_ARB,
                                     WGL_CONTEXT_CORE_PROFILE_BIT_ARB,
                                     0};
    context = create(dc, NULL, attributes);
    if (!context || !wglMakeCurrent(dc, context))
        fail(30, "device", "no OpenGL 3.3 core context", (long)GetLastError());
    wglDeleteContext(old);
    say("OpenGL %s on %s", (const char *)glGetString(GL_VERSION),
        (const char *)glGetString(GL_RENDERER));
    PFNWGLSWAPINTERVALEXTPROC interval = (void *)wglGetProcAddress("wglSwapIntervalEXT");
    if (interval)
        interval(Vsync);
    PFNGLCREATESHADERPROC create_shader = load("glCreateShader");
    PFNGLSHADERSOURCEPROC shader_source = load("glShaderSource");
    PFNGLCOMPILESHADERPROC compile = load("glCompileShader");
    PFNGLATTACHSHADERPROC attach = load("glAttachShader");
    PFNGLGETPROGRAMIVPROC status = load("glGetProgramiv");
    GLuint program = ((PFNGLCREATEPROGRAMPROC)load("glCreateProgram"))();
    static const char *sources[] = {
        "#version 330 core\nuniform vec4 area;void main(){"
        "vec2 p=area.xy+vec2(gl_VertexID&1,gl_VertexID>>1)*area.zw;"
        "gl_Position=vec4(p*vec2(2./1920.,-2./1080.)+vec2(-1,1),0,1);}",
        "#version 330 core\nuniform vec4 color;out vec4 o;void main(){o=color;}"};
    static const GLenum kinds[] = {GL_VERTEX_SHADER, GL_FRAGMENT_SHADER};
    for (int i = 0; i < 2; ++i) {
        GLuint shader = create_shader(kinds[i]);
        shader_source(shader, 1, &sources[i], NULL);
        compile(shader);
        attach(program, shader);
    }
    ((PFNGLLINKPROGRAMPROC)load("glLinkProgram"))(program);
    GLint linked = 0;
    status(program, GL_LINK_STATUS, &linked);
    if (!linked)
        fail(30, "shader", "glLinkProgram", 0);
    ((PFNGLUSEPROGRAMPROC)load("glUseProgram"))(program);
    PFNGLGETUNIFORMLOCATIONPROC locate = load("glGetUniformLocation");
    uniform = load("glUniform4f");
    area = locate(program, "area");
    color = locate(program, "color");
    GLuint array;
    ((PFNGLGENVERTEXARRAYSPROC)load("glGenVertexArrays"))(1, &array);
    ((PFNGLBINDVERTEXARRAYPROC)load("glBindVertexArray"))(array);
    glViewport(0, 0, Width, Height);
}

static void begin(float r, float g, float b) {
    glClearColor(r, g, b, 1);
    glClear(GL_COLOR_BUFFER_BIT);
}

static void fill(int x, int y, int w, int h, float r, float g, float b) {
    uniform(area, (float)x, (float)y, (float)w, (float)h);
    uniform(color, r, g, b, 1);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
}

static void patch(int x, int y, int w, int h) { fill(x, y, w, h, .2f, .6f, 1); }

static void present(void) {
    GLenum error = glGetError();
    if (error)
        fail(30, "frame", "OpenGL error", (long)error);
    if (!SwapBuffers(dc))
        fail(30, "frame", "SwapBuffers", (long)GetLastError());
}

static void finish(void) {
    wglMakeCurrent(NULL, NULL);
    wglDeleteContext(context);
}

const Backend backend = {"OpenGL 3.3", open, begin, fill, patch, present, finish};
