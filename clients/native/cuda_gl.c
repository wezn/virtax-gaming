/* Keep NVDEC's two NV12 planes on the device. The textures are owned by
 * OpenGL except while mapped by CUDA. There is one frame of storage and
 * one completion fence. No window-system or CUDA state is global. */
#define GL_GLEXT_PROTOTYPES
#include "cuda_gl.h"
#include <GL/gl.h>
#include <cuda.h>
#include <cudaGL.h>
#include <libavutil/hwcontext.h>
#include <libavutil/hwcontext_cuda.h>
#include <libavutil/time.h>
#include <stdlib.h>

struct Direct {
    SDL_GLContext gl;
    GLuint program, array, texture[2];
    GLint full, bt709;
    GLsync fence;
    CUcontext cuda;
    CUgraphicsResource resource[2];
};

static const char vertex[] = "#version 330 core\n"
                             "out vec2 uv;\n"
                             "void main() {\n"
                             "  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);\n"
                             "  uv = vec2(p.x, 1.0 - p.y);\n"
                             "  gl_Position = vec4(2.0 * p - 1.0, 0.0, 1.0);\n"
                             "}\n";

static const char fragment[] = "#version 330 core\n"
                               "uniform sampler2D luma, chroma;\n"
                               "uniform bool full, bt709;\n"
                               "in vec2 uv;\n"
                               "out vec4 pixel;\n"
                               "void main() {\n"
                               "  float y = texture(luma, uv).r;\n"
                               "  vec2 c = texture(chroma, uv).rg - vec2(128.0 / 255.0);\n"
                               "  if (!full) { y = (y * 255.0 - 16.0) / 219.0; c *= 255.0 / 224.0; }\n"
                               "  vec4 k = bt709 ? vec4(1.5748, -0.187324, -0.468124, 1.8556)\n"
                               "                 : vec4(1.402, -0.344136, -0.714136, 1.772);\n"
                               "  pixel = vec4(y + k.x * c.y, y + dot(k.yz, c), y + k.w * c.x, 1.0);\n"
                               "}\n";

static int attach(GLuint program, GLenum type, const char *source) {
    GLuint shader = glCreateShader(type);
    GLint ok = GL_FALSE;
    if (!shader)
        return -1;
    glShaderSource(shader, 1, &source, NULL);
    glCompileShader(shader);
    glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (ok)
        glAttachShader(program, shader);
    glDeleteShader(shader);
    return ok ? 0 : -1;
}

Direct *direct_open(SDL_Window *window, int vsync) {
    Direct *p = calloc(1, sizeof(*p));
    if (!p)
        return NULL;
    p->gl = SDL_GL_CreateContext(window);
    if (!p->gl)
        goto fail;
    SDL_GL_SetSwapInterval(vsync ? 1 : 0);
    p->program = glCreateProgram();
    if (!p->program || attach(p->program, GL_VERTEX_SHADER, vertex) ||
        attach(p->program, GL_FRAGMENT_SHADER, fragment))
        goto fail;
    glLinkProgram(p->program);
    GLint ok = GL_FALSE;
    glGetProgramiv(p->program, GL_LINK_STATUS, &ok);
    if (!ok)
        goto fail;
    glUseProgram(p->program);
    glUniform1i(glGetUniformLocation(p->program, "luma"), 0);
    glUniform1i(glGetUniformLocation(p->program, "chroma"), 1);
    p->full = glGetUniformLocation(p->program, "full");
    p->bt709 = glGetUniformLocation(p->program, "bt709");
    glGenVertexArrays(1, &p->array);
    glBindVertexArray(p->array);
    glClearColor(0, 0, 0, 1);
    glDisable(GL_DITHER);
    if (glGetError() != GL_NO_ERROR)
        goto fail;
    return p;
fail:
    direct_close(p);
    return NULL;
}

void direct_reset(Direct *p) {
    if (!p || !p->gl)
        return;
    if (p->fence) {
        glFinish();
        glDeleteSync(p->fence);
        p->fence = NULL;
    }
    if (p->cuda && cuCtxPushCurrent(p->cuda) == CUDA_SUCCESS) {
        for (int i = 0; i < 2; i++) {
            if (p->resource[i])
                cuGraphicsUnregisterResource(p->resource[i]);
            p->resource[i] = NULL;
        }
        CUcontext popped;
        cuCtxPopCurrent(&popped);
    }
    p->cuda = NULL;
    glDeleteTextures(2, p->texture);
    p->texture[0] = p->texture[1] = 0;
}

void direct_close(Direct *p) {
    if (!p)
        return;
    if (p->gl) {
        direct_reset(p);
        glDeleteVertexArrays(1, &p->array);
        glDeleteProgram(p->program);
        SDL_GL_DeleteContext(p->gl);
    }
    free(p);
}

static int storage(Direct *p, int width, int height) {
    glGenTextures(2, p->texture);
    for (int i = 0; i < 2; i++) {
        glActiveTexture(GL_TEXTURE0 + i);
        glBindTexture(GL_TEXTURE_2D, p->texture[i]);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexImage2D(GL_TEXTURE_2D, 0, i ? GL_RG8 : GL_R8, width >> i, height >> i, 0,
                     i ? GL_RG : GL_RED, GL_UNSIGNED_BYTE, NULL);
        if (glGetError() != GL_NO_ERROR ||
            cuGraphicsGLRegisterImage(&p->resource[i], p->texture[i], GL_TEXTURE_2D,
                                      CU_GRAPHICS_REGISTER_FLAGS_WRITE_DISCARD) != CUDA_SUCCESS)
            return -1;
    }
    return 0;
}

static int transfer(Direct *p, const AVFrame *src) {
    if (cuGraphicsMapResources(2, p->resource, 0) != CUDA_SUCCESS)
        return -1;
    int result = -1;
    for (int i = 0; i < 2; i++) {
        CUDA_MEMCPY2D copy = {
            .srcMemoryType = CU_MEMORYTYPE_DEVICE,
            .srcDevice = (CUdeviceptr)(uintptr_t)src->data[i],
            .srcPitch = src->linesize[i],
            .dstMemoryType = CU_MEMORYTYPE_ARRAY,
            .WidthInBytes = src->width,
            .Height = src->height >> i,
        };
        if (!src->data[i] || src->linesize[i] < src->width ||
            cuGraphicsSubResourceGetMappedArray(&copy.dstArray, p->resource[i], 0, 0) != CUDA_SUCCESS ||
            cuMemcpy2D(&copy) != CUDA_SUCCESS)
            goto done;
    }
    // A copy within the device can return early. The next decode may unmap
    // these source planes, so wait for both copies while the frame is held.
    if (cuStreamSynchronize(NULL) != CUDA_SUCCESS)
        goto done;
    result = 0;
done:
    if (cuGraphicsUnmapResources(2, p->resource, 0) != CUDA_SUCCESS)
        return -1;
    return result;
}

int direct_draw(Direct *p, const AVFrame *src, SDL_Rect rect, int64_t *wait_us, int64_t *copy_us) {
    if (!src->hw_frames_ctx || src->format != AV_PIX_FMT_CUDA)
        return -1;
    AVHWFramesContext *frames = (AVHWFramesContext *)src->hw_frames_ctx->data;
    if (frames->sw_format != AV_PIX_FMT_NV12 || frames->device_ctx->type != AV_HWDEVICE_TYPE_CUDA)
        return -1;
    AVCUDADeviceContext *device = frames->device_ctx->hwctx;
    int64_t start = av_gettime_relative();
    if (p->fence) {
        GLenum wait = glClientWaitSync(p->fence, GL_SYNC_FLUSH_COMMANDS_BIT, 250000000);
        if (wait != GL_ALREADY_SIGNALED && wait != GL_CONDITION_SATISFIED)
            return -1;
        glDeleteSync(p->fence);
        p->fence = NULL;
    }
    int64_t begin = av_gettime_relative();
    *wait_us = begin - start;
    if ((p->cuda && p->cuda != device->cuda_ctx) || cuCtxPushCurrent(device->cuda_ctx) != CUDA_SUCCESS)
        return -1;
    p->cuda = device->cuda_ctx;
    int result = 0;
    if (!p->texture[0])
        result = storage(p, src->width, src->height);
    if (!result)
        result = transfer(p, src);
    CUcontext popped;
    if (cuCtxPopCurrent(&popped) != CUDA_SUCCESS || result)
        return -1;
    *copy_us = av_gettime_relative() - begin;
    glViewport(rect.x, rect.y, rect.w, rect.h);
    glClear(GL_COLOR_BUFFER_BIT);
    glUniform1i(p->full, src->color_range == AVCOL_RANGE_JPEG);
    glUniform1i(p->bt709, src->colorspace == AVCOL_SPC_BT709);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    p->fence = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
    glFlush();
    return p->fence && glGetError() == GL_NO_ERROR ? 0 : -1;
}
