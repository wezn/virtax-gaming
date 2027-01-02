/* Draw one YUV picture and one RGBA panel with OpenGL 3.2.
 *
 * SDL's renderers only take 8-bit YUV. This path keeps 10-bit samples until the
 * shader has applied the signaled matrix and range, then dithers once to the
 * depth of the window. It loads every function through SDL, so the build and
 * the package need no OpenGL library. */
#include "media.h"
#include <SDL_opengl.h>
#include <stdlib.h>
#include <string.h>

#define FUNCTIONS(X)                                                                                   \
    X(PFNGLCREATESHADERPROC, CreateShader)                                                             \
    X(PFNGLSHADERSOURCEPROC, ShaderSource)                                                             \
    X(PFNGLCOMPILESHADERPROC, CompileShader)                                                           \
    X(PFNGLDELETESHADERPROC, DeleteShader)                                                             \
    X(PFNGLCREATEPROGRAMPROC, CreateProgram)                                                           \
    X(PFNGLATTACHSHADERPROC, AttachShader)                                                             \
    X(PFNGLLINKPROGRAMPROC, LinkProgram)                                                               \
    X(PFNGLGETPROGRAMIVPROC, GetProgramiv)                                                             \
    X(PFNGLUSEPROGRAMPROC, UseProgram)                                                                 \
    X(PFNGLGETUNIFORMLOCATIONPROC, GetUniformLocation)                                                 \
    X(PFNGLUNIFORM1IPROC, Uniform1i)                                                                   \
    X(PFNGLUNIFORM1FPROC, Uniform1f)                                                                   \
    X(PFNGLUNIFORM2FPROC, Uniform2f)                                                                   \
    X(PFNGLUNIFORM3FPROC, Uniform3f)                                                                   \
    X(PFNGLUNIFORMMATRIX3FVPROC, UniformMatrix3fv)                                                     \
    X(PFNGLGENVERTEXARRAYSPROC, GenVertexArrays)                                                       \
    X(PFNGLBINDVERTEXARRAYPROC, BindVertexArray)                                                       \
    X(PFNGLACTIVETEXTUREPROC, ActiveTexture)                                                           \
    X(void(APIENTRY *)(GLenum, GLint *), GetIntegerv)                                                  \
    X(const GLubyte *(APIENTRY *)(GLenum), GetString)                                                  \
    X(GLenum(APIENTRY *)(void), GetError)                                                              \
    X(void(APIENTRY *)(GLsizei, GLuint *), GenTextures)                                                \
    X(void(APIENTRY *)(GLenum, GLuint), BindTexture)                                                   \
    X(void(APIENTRY *)(GLenum, GLenum, GLint), TexParameteri)                                          \
    X(void(APIENTRY *)(GLenum, GLint), PixelStorei)                                                    \
    X(void(APIENTRY *)(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void *),   \
      TexImage2D)                                                                                      \
    X(void(APIENTRY *)(GLenum, GLint, GLint, GLint, GLsizei, GLsizei, GLenum, GLenum, const void *),   \
      TexSubImage2D)                                                                                   \
    X(void(APIENTRY *)(GLint, GLint, GLsizei, GLsizei), Viewport)                                      \
    X(void(APIENTRY *)(GLfloat, GLfloat, GLfloat, GLfloat), ClearColor)                                \
    X(void(APIENTRY *)(GLbitfield), Clear)                                                             \
    X(void(APIENTRY *)(GLenum), Enable)                                                                \
    X(void(APIENTRY *)(GLenum), Disable)                                                               \
    X(void(APIENTRY *)(GLenum, GLenum), BlendFunc)                                                     \
    X(void(APIENTRY *)(GLenum, GLint, GLsizei), DrawArrays)                                            \
    X(void(APIENTRY *)(GLint, GLint, GLsizei, GLsizei, GLenum, GLenum, void *), ReadPixels)

#define FIELD(type, name) member_##name name;
#define MEMBER(type, name) typedef __typeof__(type) member_##name;
FUNCTIONS(MEMBER)

typedef struct {
    GLuint program;
    GLint matrix, offset, scale, paired, chroma, size, dither, sharp, bias;
} Video;

struct Gl {
    SDL_GLContext context;
    FUNCTIONS(FIELD)
    GLenum(APIENTRY *Reset)(void); // Optional. Reports a lost device.
    Video copied, shared, *video;  // The last one that drew.
    GLuint panel, plane[3], surface[2], ui, array;
    int width, height, deep, pair, bits, unshared;
    AVFrame *held; // The GPU may still read this surface after the next picture is decoded.
};

static const char vertex[] =
    "#version 150\n"
    "out vec2 at;"
    "void main(){vec2 p=vec2(gl_VertexID&1,gl_VertexID>>1);at=vec2(p.x,1.-p.y);"
    "gl_Position=vec4(p*2.-1.,0.,1.);}";

/* Luma uses a Catmull-Rom filter when the window is larger than the picture,
 * like a browser's high quality scaling. At the same size every sample falls
 * on a texel center and passes through unchanged. */
static const char copied[] = "#version 150\n#define T(s,p) texture(s,p)\nuniform sampler2D a,b,c;";
/* A shared surface needs rectangle textures, which count in texels. */
static const char shared[] =
    "#version 150\n#define T(s,p) texture(s,(p)*vec2(textureSize(s)))\nuniform sampler2DRect a,b,c;";
static const char video[] =
    "uniform mat3 matrix;uniform vec3 offset,scale;uniform int paired,sharp;"
    "uniform vec2 chroma,size;uniform float dither,bias;in vec2 at;out vec4 color;"
    "float luma(vec2 t){if(sharp==0)return T(a,t).r;"
    "vec2 p=t*size,i=floor(p-.5)+.5,f=p-i;"
    "vec2 w0=f*(-.5+f*(1.-.5*f)),w1=1.+f*f*(-2.5+1.5*f),w2=f*(.5+f*(2.-1.5*f)),w3=f*f*(-.5+.5*f);"
    "vec2 w=w1+w2,l=(i-1.)/size,m=(i+w2/w)/size,h=(i+2.)/size;"
    "return "
    "T(a,l).r*w0.x*w0.y+T(a,vec2(m.x,l.y)).r*w.x*w0.y+T(a,vec2(h.x,l.y)).r*w3.x*w0.y"
    "+T(a,vec2(l.x,m.y)).r*w0.x*w.y+T(a,m).r*w.x*w.y+T(a,vec2(h.x,m.y)).r*w3.x*w.y"
    "+T(a,vec2(l.x,h.y)).r*w0.x*w3.y+T(a,vec2(m.x,h.y)).r*w.x*w3.y+T(a,h).r*w3.x*w3."
    "y;}"
    "float bayer(ivec2 p){int v=0;for(int i=0;i<3;i++){int x=(p.x>>i)&1,y=(p.y>>i)&1;"
    "v|=((x^y)<<(5-2*i))|(y<<(4-2*i));}return (float(v)+.5)/64.-.5;}"
    "void main(){vec2 q=at+chroma;vec2 "
    "uv=paired==1?T(b,q).rg:vec2(T(b,q).r,T(c,q).r);"
    "vec3 rgb=matrix*(vec3(luma(at),uv)*scale-offset);"
    "if(bias>0.)rgb+=bayer(ivec2(gl_FragCoord.xy))*dither;color=vec4(clamp(rgb,0.,1.),1.);}";

static const char panel[] =
    "#version 150\n"
    "uniform sampler2D a;in vec2 at;out vec4 color;void main(){color=texture(a,at);}";

static GLuint program(Gl *g, const char *head, const char *body) {
    GLuint result = g->CreateProgram();
    const char *sources[2][2] = {{vertex, ""}, {head, body}};
    for (int i = 0; i < 2; i++) {
        GLuint shader = g->CreateShader(i ? GL_FRAGMENT_SHADER : GL_VERTEX_SHADER);
        g->ShaderSource(shader, 2, sources[i], NULL);
        g->CompileShader(shader);
        g->AttachShader(result, shader);
        g->DeleteShader(shader);
    }
    g->LinkProgram(result);
    GLint ok = 0;
    g->GetProgramiv(result, GL_LINK_STATUS, &ok);
    return ok ? result : 0;
}

static int video_program(Gl *g, Video *v, const char *head) {
    v->program = program(g, head, video);
    if (!v->program)
        return -1;
    g->UseProgram(v->program);
    g->Uniform1i(g->GetUniformLocation(v->program, "a"), 0);
    g->Uniform1i(g->GetUniformLocation(v->program, "b"), 1);
    g->Uniform1i(g->GetUniformLocation(v->program, "c"), 2);
#define LOCATE(name) v->name = g->GetUniformLocation(v->program, #name)
    LOCATE(matrix), LOCATE(offset), LOCATE(scale), LOCATE(paired), LOCATE(chroma);
    LOCATE(size), LOCATE(dither), LOCATE(sharp), LOCATE(bias);
    return 0;
}

static GLuint texture(Gl *g, GLenum kind) {
    GLuint name = 0;
    g->GenTextures(1, &name);
    g->BindTexture(kind, name);
    g->TexParameteri(kind, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    g->TexParameteri(kind, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    g->TexParameteri(kind, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    g->TexParameteri(kind, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    return name;
}

Gl *gl_open(Player *p, int *software) {
    Gl *g = calloc(1, sizeof(*g));
    if (!g)
        return NULL;
    g->context = SDL_GL_CreateContext(p->window);
    if (!g->context)
        goto fail;
#define LOAD(type, name)                                                                               \
    *(void **)&g->name = SDL_GL_GetProcAddress("gl" #name);                                            \
    if (!g->name)                                                                                      \
        goto fail;
    FUNCTIONS(LOAD)
    if (SDL_GL_ExtensionSupported("GL_KHR_robustness"))
        *(void **)&g->Reset = SDL_GL_GetProcAddress("glGetGraphicsResetStatus");
    else if (SDL_GL_ExtensionSupported("GL_ARB_robustness"))
        *(void **)&g->Reset = SDL_GL_GetProcAddress("glGetGraphicsResetStatusARB");
    const char *name = (const char *)g->GetString(GL_RENDERER);
    *software = !name || strstr(name, "llvmpipe") || strstr(name, "softpipe") ||
                strstr(name, "Software") || strstr(name, "GDI Generic") || strstr(name, "Basic Render");
    g->held = av_frame_alloc();
    g->panel = program(g, panel, "");
    if (!g->held || !g->panel || video_program(g, &g->copied, copied))
        goto fail;
    g->video = &g->copied;
    g->GenVertexArrays(1, &g->array);
    g->BindVertexArray(g->array);
    for (int i = 0; i < 3; i++)
        g->plane[i] = texture(g, GL_TEXTURE_2D);
    g->ui = texture(g, GL_TEXTURE_2D);
    g->UseProgram(g->panel);
    g->Uniform1i(g->GetUniformLocation(g->panel, "a"), 3);
#ifdef __APPLE__
    // The variable keeps the copying path, to compare the two on the same computer.
    g->unshared = SDL_getenv("VIRTAX_COPY_VIDEO") || video_program(g, &g->shared, shared);
    for (int i = 0; i < 2; i++)
        g->surface[i] = texture(g, GL_TEXTURE_RECTANGLE);
#else
    (void)shared;
    g->unshared = 1;
#endif
    SDL_GL_GetAttribute(SDL_GL_RED_SIZE, &g->bits);
    if (g->bits < 8 || g->bits > 16)
        g->bits = 8;
    SDL_GL_SetSwapInterval(p->vsync ? 1 : 0);
    if (g->GetError() != GL_NO_ERROR)
        goto fail;
    return g;
fail:
    if (g->context)
        SDL_GL_DeleteContext(g->context);
    av_frame_free(&g->held);
    free(g);
    return NULL;
}

/* Textures belong to the context. Deleting it releases them, even after a reset. */
void gl_close(Player *p) {
    if (p->gl) {
        SDL_GL_DeleteContext(p->gl->context);
        av_frame_free(&p->gl->held);
    }
    free(p->gl);
    p->gl = NULL;
}

/* The next picture may have another size or format. */
void gl_forget(Player *p) {
    if (p->gl)
        p->gl->width = p->gl->height = 0;
}

static int healthy(Gl *g) {
    return g->GetError() == GL_NO_ERROR && (!g->Reset || g->Reset() == GL_NO_ERROR);
}

/* Whether this presenter can read a decoded picture where it is. */
int gl_shares(Player *p, const AVFrame *f) { return p->gl && !p->gl->unshared && surface_depth(f); }

/* Show the decoder's own surface. Returns one when this driver can't. */
static int share(Gl *g, const AVFrame *f) {
    for (int i = 0; i < 2; i++) {
        g->ActiveTexture(GL_TEXTURE0 + i);
        g->BindTexture(GL_TEXTURE_RECTANGLE, g->surface[i]);
        if (surface_bind(f, i))
            return g->unshared = 1;
    }
    if (g->GetError() != GL_NO_ERROR)
        return g->unshared = 1;
    av_frame_unref(g->held);
    if (av_frame_ref(g->held, f) < 0)
        return -1;
    g->width = f->width;
    g->height = f->height;
    g->deep = surface_depth(f) > 8;
    g->pair = 1;
    g->video = &g->shared;
    return 0;
}

static void upload(Gl *g, const AVFrame *f) {
    int deep = is_deep(f), pair = is_paired(f), bytes = deep ? 2 : 1;
    int whole = g->video != &g->copied || g->width != f->width || g->height != f->height ||
                g->deep != deep || g->pair != pair;
    GLenum kind = deep ? GL_UNSIGNED_SHORT : GL_UNSIGNED_BYTE;
    g->PixelStorei(GL_UNPACK_ALIGNMENT, 1);
    for (int i = 0; i < (pair ? 2 : 3); i++) {
        int two = pair && i;
        int w = i ? (f->width + 1) / 2 : f->width, h = i ? (f->height + 1) / 2 : f->height;
        GLenum layout = two ? GL_RG : GL_RED;
        g->ActiveTexture(GL_TEXTURE0 + i);
        g->BindTexture(GL_TEXTURE_2D, g->plane[i]);
        g->PixelStorei(GL_UNPACK_ROW_LENGTH, f->linesize[i] / (bytes * (1 + two)));
        if (whole) {
            GLint store = two ? (deep ? GL_RG16 : GL_RG8) : (deep ? GL_R16 : GL_R8);
            g->TexImage2D(GL_TEXTURE_2D, 0, store, w, h, 0, layout, kind, f->data[i]);
        } else
            g->TexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, w, h, layout, kind, f->data[i]);
    }
    g->PixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    g->width = f->width;
    g->height = f->height;
    g->deep = deep;
    g->pair = pair;
    g->video = &g->copied;
    av_frame_unref(g->held);
}

static void color(Gl *g, const AVFrame *f) {
    const Video *v = g->video;
    g->UseProgram(v->program);
    float kr = f->colorspace == AVCOL_SPC_BT709 ? .2126f : .299f;
    float kb = f->colorspace == AVCOL_SPC_BT709 ? .0722f : .114f, kg = 1 - kr - kb;
    float m[] = {
        1, 1, 1, 0, -2 * (1 - kb) * kb / kg, 2 * (1 - kb), 2 * (1 - kr), -2 * (1 - kr) * kr / kg, 0};
    g->UniformMatrix3fv(v->matrix, 1, GL_FALSE, m);
    int full = f->color_range == AVCOL_RANGE_JPEG;
    float step = g->deep ? 4 : 1, top = g->deep ? 1023 : 255;
    // The texture returns a fraction of its storage. Recover the coded value.
    float code = !g->deep ? 255.f : g->pair ? 65535.f / 64 : 65535.f;
    float y = full ? top : 219 * step, c = full ? top : 224 * step;
    g->Uniform3f(v->scale, code / y, code / c, code / c);
    g->Uniform3f(v->offset, full ? 0 : 16 * step / y, 128 * step / c, 128 * step / c);
    g->Uniform1i(v->paired, g->pair);
    // The server averages four pixels for each chroma sample, which puts it at their
    // center, and never labels this. FFmpeg then reports left for H.264 and nothing
    // for AV1. Only a top left position is certain to come from the stream.
    int corner = f->chroma_location == AVCHROMA_LOC_TOPLEFT;
    g->Uniform2f(v->chroma, corner ? .5f / f->width : 0, corner ? .5f / f->height : 0);
    g->Uniform2f(v->size, f->width, f->height);
    g->Uniform1f(v->dither, 1.f / ((1 << g->bits) - 1));
    g->Uniform1f(v->bias, g->deep && g->bits < 10);
}

int gl_draw(Player *p, const AVFrame *frame, Timing *t) {
    Gl *g = p->gl;
    if (SDL_GL_MakeCurrent(p->window, g->context))
        return -1;
    int64_t start = SDL_GetPerformanceCounter(), rate = SDL_GetPerformanceFrequency();
    int w, h;
    SDL_GL_GetDrawableSize(p->window, &w, &h);
    g->Disable(GL_BLEND);
    g->Viewport(0, 0, w, h);
    g->ClearColor(0, 0, 0, 1);
    g->Clear(GL_COLOR_BUFFER_BIT);
    if (frame && p->show_video) {
        SDL_Rect r = fit(w, h, frame->width, frame->height);
        if (t || !g->width) {
            int direct = gl_shares(p, frame), result = direct ? share(g, frame) : 0;
            if (result)
                return result;
            if (!direct)
                upload(g, frame);
            color(g, frame);
            if (t) {
                t->uploaded_bytes =
                    direct ? 0 : frame->width * frame->height * 3 / (is_deep(frame) ? 1 : 2);
                t->upload_us = (SDL_GetPerformanceCounter() - start) * 1000000 / rate;
            }
        } else
            // The textures stay bound. Only the panel has changed the program.
            g->UseProgram(g->video->program);
        g->Uniform1i(g->video->sharp, r.h > frame->height);
        g->Viewport(r.x, h - r.y - r.h, r.w, r.h);
        g->DrawArrays(GL_TRIANGLE_STRIP, 0, 4);
    }
    if (p->show_ui && p->ui) {
        g->Viewport(0, 0, w, h);
        g->Enable(GL_BLEND);
        g->BlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
        g->UseProgram(g->panel);
        g->ActiveTexture(GL_TEXTURE3);
        g->BindTexture(GL_TEXTURE_2D, g->ui);
        g->DrawArrays(GL_TRIANGLE_STRIP, 0, 4);
    }
    if (t)
        t->draw_us = (SDL_GetPerformanceCounter() - start) * 1000000 / rate - t->upload_us;
    return healthy(g) ? 0 : -1;
}

/* Copy part of p->ui. An empty rectangle allocates a new panel. */
int gl_panel(Player *p, int x, int y, int w, int h) {
    Gl *g = p->gl;
    if (SDL_GL_MakeCurrent(p->window, g->context))
        return -1;
    g->ActiveTexture(GL_TEXTURE3);
    g->BindTexture(GL_TEXTURE_2D, g->ui);
    g->PixelStorei(GL_UNPACK_ALIGNMENT, 1);
    g->PixelStorei(GL_UNPACK_ROW_LENGTH, p->ui_width);
    if (!w || !h)
        g->TexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, p->ui_width, p->ui_height, 0, GL_RGBA,
                      GL_UNSIGNED_BYTE, p->ui);
    else
        g->TexSubImage2D(GL_TEXTURE_2D, 0, x, y, w, h, GL_RGBA, GL_UNSIGNED_BYTE,
                         p->ui + ((size_t)y * p->ui_width + x) * 4);
    g->PixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    return healthy(g) ? 0 : -1;
}

/* Read drawn pixels before presenting them. Only tests and screenshots use this. */
int gl_read(Player *p, int x, int y, int w, int h, uint8_t *rgba) {
    Gl *g = p->gl;
    int width, height;
    if (SDL_GL_MakeCurrent(p->window, g->context))
        return -1;
    SDL_GL_GetDrawableSize(p->window, &width, &height);
    g->PixelStorei(GL_PACK_ALIGNMENT, 1);
    for (int row = 0; row < h; row++)
        g->ReadPixels(x, height - 1 - y - row, w, 1, GL_RGBA, GL_UNSIGNED_BYTE,
                      rgba + (size_t)row * w * 4);
    return healthy(g) ? 0 : -1;
}
