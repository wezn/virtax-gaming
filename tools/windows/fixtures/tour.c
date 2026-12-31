// A repeatable flight through a generated city, for frame times. The frame
// number alone decides the camera, the first use of every material and each
// asset load, so runs are comparable frame by frame. It has no input or sound.
//
// Every frame does what a mid-size game does: a job system moves objects, the
// main thread culls and issues about 1,500 draws, materials appear along the
// way and textures stream from disk. Saves\\tour.log then holds one Record per
// frame, and Saves\\tour.rgb samples of the picture at fixed frames.
#include "course.h"
#include <d3d11.h>
#include <d3dcompiler.h>
#include <mmsystem.h>

int _fltused;
// Close enough for a camera, identical on every machine and free of a CRT.
static float sine(float a) {
    a -= (float)(int)(a * .15915494f) * 6.2831853f;
    if (a > 3.1415927f)
        a -= 6.2831853f;
    if (a < -3.1415927f)
        a += 6.2831853f;
    a = a > 1.5707963f ? 3.1415927f - a : a < -1.5707963f ? -3.1415927f - a : a;
    float square = a * a;
    return a * (1 - square * (.16666667f - square * (.0083333f - square * .0001984f)));
}
static float cosine(float a) { return sine(a + 1.5707963f); }

enum {
    Frames = 2400,
    Side = 64,
    Objects = Side * Side,
    Materials = 48,
    Textures = 24,
    TextureSize = 512,
    Workers = 2,
    Samples = 8,
    ThumbW = 160,
    ThumbH = 90
};

typedef struct {
    uint32_t interval, work, present; // Microseconds.
    uint16_t materials, loads;        // First uses and textures loaded in this frame.
} Record;

typedef struct {
    float x, y, z, size, height, r, g, b, spin, phase, material, texture;
} Object;

static ID3D11Device *device;
static ID3D11DeviceContext *context;
static IDXGISwapChain *swap;
static Object objects[Objects];
static float moved[Objects][4];
static ID3D11PixelShader *shaders[Materials];
static ID3D11BlendState *blends[2];
static ID3D11Texture2D *textures[Textures];
static ID3D11ShaderResourceView *views[Textures];
static bool used[Materials], loaded[Textures];
static HANDLE stream, begin_work[Workers], end_work[Workers];
static volatile LONG next_row;
static float now_seconds;

void say(const char *format, ...) {
    char line[512];
    DWORD n;
    va_list args;
    va_start(args, format);
    int length = wvsprintfA(line, format, args);
    va_end(args);
    line[length++] = '\n';
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), line, length, &n, NULL);
}

void fail(int code, const char *stage, const char *detail, long result) {
    say("FAIL %s: %s (0x%08lx)", stage, detail, result);
    ExitProcess(code);
}

static const char source[] =
    "cbuffer Frame:register(b0){row_major float4x4 view;float4 eye;float4 time;};"
    "cbuffer Object:register(b1){float4 place;float4 size;float4 color;};"
    "Texture2D image:register(t0);SamplerState smooth:register(s0);"
    "struct Point{float4 p:SV_POSITION;float3 n:NORMAL;float2 uv:TEXCOORD0;float3 w:TEXCOORD1;};"
    "Point vert(float3 p:POSITION,float3 n:NORMAL,float2 uv:TEXCOORD0){"
    "Point o;float c=cos(place.w),s=sin(place.w);float3 q=p*size.xyz;"
    "float3 w=float3(q.x*c-q.z*s,q.y,q.x*s+q.z*c)+place.xyz;"
    "o.p=mul(float4(w,1),view);o.n=float3(n.x*c-n.z*s,n.y,n.x*s+n.z*c);o.uv=uv*size.w;o.w=w;return o;}"
    "float4 frag(Point i):SV_TARGET{"
    "float3 n=normalize(i.n);float3 l=normalize(float3(.4,.8,.3));float3 v=normalize(eye.xyz-i.w);"
    "float3 base=color.rgb*(.35+.65*image.Sample(smooth,i.uv).rgb);"
    "\n#if KIND&1\nbase*=.8+.2*sin(i.w.x*(1+KIND)+i.w.y);\n#endif\n"
    "\n#if KIND&2\nbase=lerp(base,image.Sample(smooth,i.uv*3.1).gbr,.3);\n#endif\n"
    "\n#if KIND&4\nfloat3 h=normalize(l+v);base+=pow(saturate(dot(n,h)),8+KIND)*.5;\n#endif\n"
    "\n#if KIND&8\nbase+=image.Sample(smooth,i.uv*.25+n.xy).rgb*.2;\n#endif\n"
    "\n#if KIND&16\nbase*=.7+.3*frac(i.w.y*.5);\n#endif\n"
    "\n#if KIND&32\nbase=base*.8+.2*abs(n);\n#endif\n"
    "float fog=saturate(distance(eye.xyz,i.w)/220);"
    "return float4(lerp(base*(.3+.7*saturate(dot(n,l))),float3(.5,.6,.75),fog),color.a);}";

static ID3DBlob *compile(const char *entry, const char *profile, int kind) {
    char number[12];
    wsprintfA(number, "%d", kind);
    D3D_SHADER_MACRO macros[] = {{"KIND", number}, {0}};
    ID3DBlob *out = NULL, *errors = NULL;
    HRESULT hr =
        D3DCompile(source, sizeof source - 1, NULL, macros, NULL, entry, profile, 0, 0, &out, &errors);
    if (FAILED(hr))
        fail(30, "shader", errors ? (char *)ID3D10Blob_GetBufferPointer(errors) : "D3DCompile", hr);
    return out;
}

static uint32_t dice = 4731;
static float roll(void) {
    dice = dice * 1664525 + 1013904223;
    return (float)(dice >> 8) / (1 << 24);
}

static ID3D11Buffer *buffer(UINT size, UINT bind, const void *data) {
    D3D11_BUFFER_DESC desc = {size, data ? D3D11_USAGE_IMMUTABLE : D3D11_USAGE_DYNAMIC, bind,
                              data ? 0 : D3D11_CPU_ACCESS_WRITE};
    D3D11_SUBRESOURCE_DATA from = {data};
    ID3D11Buffer *out;
    CHECK("device", ID3D11Device_CreateBuffer(device, &desc, data ? &from : NULL, &out));
    return out;
}

static void update(ID3D11Buffer *target, const void *data, unsigned size) {
    D3D11_MAPPED_SUBRESOURCE map;
    CHECK("frame", ID3D11DeviceContext_Map(context, (ID3D11Resource *)target, 0,
                                           D3D11_MAP_WRITE_DISCARD, 0, &map));
    const float *from = data;
    float *to = map.pData;
    for (unsigned i = 0; i < size / 4; ++i)
        to[i] = from[i];
    ID3D11DeviceContext_Unmap(context, (ID3D11Resource *)target, 0);
}

// One job is a row of objects. Its cost is plain floating-point game code.
static void move_rows(void) {
    LONG row;
    while ((row = InterlockedIncrement(&next_row) - 1) < Side) {
        for (int i = row * Side; i < (row + 1) * Side; ++i) {
            const Object *o = &objects[i];
            float x = 0, y = 0;
            for (int k = 1; k <= 24; ++k) {
                float a = o->phase * k + now_seconds * o->spin;
                a -= (float)(int)(a * .15915494f) * 6.2831853f;
                float square = a * a;
                x += a * (1 - square * (.16666667f - square * .0083333f)) / k;
                y += (1 - square * (.5f - square * .0416667f)) / k;
            }
            moved[i][0] = o->x + x * .01f;
            moved[i][1] = o->y;
            moved[i][2] = o->z + y * .01f;
            moved[i][3] = o->spin * now_seconds;
        }
    }
}

static DWORD WINAPI worker(void *index) {
    for (;;) {
        WaitForSingleObject(begin_work[(uintptr_t)index], INFINITE);
        move_rows();
        SetEvent(end_work[(uintptr_t)index]);
    }
}

static void load_texture(int i) {
    // Read and upload on the main thread, like many older engines.
    static uint8_t pixels[TextureSize * TextureSize * 4];
    DWORD n = 0;
    SetFilePointer(stream, i * (LONG)sizeof pixels, NULL, FILE_BEGIN);
    if (!ReadFile(stream, pixels, sizeof pixels, &n, NULL) || n != sizeof pixels)
        fail(22, "assets", "Assets\\tour.dat is incomplete", (long)n);
    D3D11_TEXTURE2D_DESC desc = {TextureSize, TextureSize, 0, 1, DXGI_FORMAT_R8G8B8A8_UNORM, {1, 0}};
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
    desc.MiscFlags = D3D11_RESOURCE_MISC_GENERATE_MIPS;
    CHECK("frame", ID3D11Device_CreateTexture2D(device, &desc, NULL, &textures[i]));
    ID3D11Resource *image = (ID3D11Resource *)textures[i];
    ID3D11DeviceContext_UpdateSubresource(context, image, 0, NULL, pixels, TextureSize * 4, 0);
    CHECK("frame", ID3D11Device_CreateShaderResourceView(device, image, NULL, &views[i]));
    ID3D11DeviceContext_GenerateMips(context, views[i]);
    loaded[i] = true;
}

static LRESULT CALLBACK events(HWND h, UINT msg, WPARAM w, LPARAM l) {
    if (msg == WM_CLOSE)
        ExitProcess(3);
    return DefWindowProcA(h, msg, w, l);
}

static ID3D11Texture2D *back, *staging;
static ID3D11RenderTargetView *target;
static ID3D11DepthStencilView *depth;
static ID3D11Buffer *frame_data, *object_data;

static void open_device(HWND window) {
    DXGI_SWAP_CHAIN_DESC desc = {
        .BufferDesc = {.Width = Width, .Height = Height, .Format = DXGI_FORMAT_R8G8B8A8_UNORM},
        .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
        .BufferCount = 2,
        .OutputWindow = window,
        .SampleDesc = {.Count = 1},
        .Windowed = TRUE};
    D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK("device",
          D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, &level, 1,
                                        D3D11_SDK_VERSION, &desc, &swap, &device, NULL, &context));
    CHECK("device", IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D11Texture2D, (void **)&back));
    CHECK("device", ID3D11Device_CreateRenderTargetView(device, (ID3D11Resource *)back, NULL, &target));
    D3D11_TEXTURE2D_DESC image = {Width, Height, 1, 1, DXGI_FORMAT_D32_FLOAT, {1, 0}};
    image.BindFlags = D3D11_BIND_DEPTH_STENCIL;
    ID3D11Texture2D *z;
    CHECK("device", ID3D11Device_CreateTexture2D(device, &image, NULL, &z));
    CHECK("device", ID3D11Device_CreateDepthStencilView(device, (ID3D11Resource *)z, NULL, &depth));
    image.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    image.BindFlags = 0;
    image.Usage = D3D11_USAGE_STAGING;
    image.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK("device", ID3D11Device_CreateTexture2D(device, &image, NULL, &staging));
}

static void open_scene(void) {
    static float vertices[24][8];
    static uint16_t indices[36];
    for (int face = 0, v = 0; face < 6; ++face) {
        int axis = face / 2;
        float sign = face % 2 ? 1 : -1;
        for (int k = 0; k < 4; ++k, ++v) {
            float a = k & 1 ? .5f : -.5f, b = k & 2 ? .5f : -.5f;
            vertices[v][axis] = sign * .5f;
            vertices[v][(axis + 1) % 3] = a;
            vertices[v][(axis + 2) % 3] = b;
            vertices[v][3 + axis] = sign;
            vertices[v][6] = a + .5f;
            vertices[v][7] = b + .5f;
        }
        static const uint8_t quad[] = {0, 1, 2, 2, 1, 3};
        for (int k = 0; k < 6; ++k)
            indices[face * 6 + k] = face * 4 + quad[k];
    }
    ID3D11Buffer *points = buffer(sizeof vertices, D3D11_BIND_VERTEX_BUFFER, vertices);
    ID3D11Buffer *order = buffer(sizeof indices, D3D11_BIND_INDEX_BUFFER, indices);
    frame_data = buffer(96, D3D11_BIND_CONSTANT_BUFFER, NULL);
    object_data = buffer(48, D3D11_BIND_CONSTANT_BUFFER, NULL);
    ID3DBlob *code = compile("vert", "vs_5_0", 0);
    ID3D11VertexShader *vs;
    CHECK("shader", ID3D11Device_CreateVertexShader(device, ID3D10Blob_GetBufferPointer(code),
                                                    ID3D10Blob_GetBufferSize(code), NULL, &vs));
    static const D3D11_INPUT_ELEMENT_DESC elements[] = {
        {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0},
        {"NORMAL", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 12},
        {"TEXCOORD", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 24}};
    ID3D11InputLayout *layout;
    CHECK("shader",
          ID3D11Device_CreateInputLayout(device, elements, 3, ID3D10Blob_GetBufferPointer(code),
                                         ID3D10Blob_GetBufferSize(code), &layout));
    // Games create shaders while loading. The driver first sees how they are
    // combined when something using them comes into view.
    for (int i = 0; i < Materials; ++i) {
        code = compile("frag", "ps_5_0", i);
        CHECK("shader",
              ID3D11Device_CreatePixelShader(device, ID3D10Blob_GetBufferPointer(code),
                                             ID3D10Blob_GetBufferSize(code), NULL, &shaders[i]));
    }
    D3D11_BLEND_DESC blend = {0};
    blend.RenderTarget[0].RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
    CHECK("device", ID3D11Device_CreateBlendState(device, &blend, &blends[0]));
    blend.RenderTarget[0] = (D3D11_RENDER_TARGET_BLEND_DESC){TRUE,
                                                             D3D11_BLEND_SRC_ALPHA,
                                                             D3D11_BLEND_INV_SRC_ALPHA,
                                                             D3D11_BLEND_OP_ADD,
                                                             D3D11_BLEND_ONE,
                                                             D3D11_BLEND_ZERO,
                                                             D3D11_BLEND_OP_ADD,
                                                             D3D11_COLOR_WRITE_ENABLE_ALL};
    CHECK("device", ID3D11Device_CreateBlendState(device, &blend, &blends[1]));
    D3D11_RASTERIZER_DESC raster = {
        .FillMode = D3D11_FILL_SOLID, .CullMode = D3D11_CULL_NONE, .DepthClipEnable = TRUE};
    ID3D11RasterizerState *solid;
    CHECK("device", ID3D11Device_CreateRasterizerState(device, &raster, &solid));
    D3D11_SAMPLER_DESC sample = {.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR, .MaxLOD = 16};
    sample.AddressU = sample.AddressV = sample.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
    ID3D11SamplerState *smooth;
    CHECK("device", ID3D11Device_CreateSamplerState(device, &sample, &smooth));
    D3D11_VIEWPORT view = {0, 0, Width, Height, 0, 1};
    UINT stride = 32, offset = 0;
    ID3D11Buffer *data[] = {frame_data, object_data};
    ID3D11DeviceContext_IASetInputLayout(context, layout);
    ID3D11DeviceContext_IASetVertexBuffers(context, 0, 1, &points, &stride, &offset);
    ID3D11DeviceContext_IASetIndexBuffer(context, order, DXGI_FORMAT_R16_UINT, 0);
    ID3D11DeviceContext_IASetPrimitiveTopology(context, D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ID3D11DeviceContext_VSSetShader(context, vs, NULL, 0);
    ID3D11DeviceContext_VSSetConstantBuffers(context, 0, 2, data);
    ID3D11DeviceContext_PSSetConstantBuffers(context, 0, 2, data);
    ID3D11DeviceContext_PSSetSamplers(context, 0, 1, &smooth);
    ID3D11DeviceContext_RSSetState(context, solid);
    ID3D11DeviceContext_RSSetViewports(context, 1, &view);
    for (int i = 0; i < Objects; ++i) {
        int row = i / Side;
        // Later rows introduce later materials and textures.
        int newest = row * Materials / Side, texture = row * Textures / Side;
        objects[i] = (Object){.x = (i % Side - Side / 2) * 6.f,
                              .z = row * 9.f,
                              .size = 2 + roll() * 3,
                              .height = 2 + roll() * roll() * 26,
                              .r = .4f + roll() * .6f,
                              .g = .4f + roll() * .6f,
                              .b = .4f + roll() * .6f,
                              .spin = i % 7 ? 0 : roll(),
                              .phase = roll() * 3,
                              .material = (float)(i % 3 ? newest : (int)(roll() * (newest + 1))),
                              .texture = (float)(i % 2 ? texture : (int)(roll() * (texture + 1)))};
        objects[i].y = objects[i].height / 2;
    }
}

static unsigned draw(unsigned frame, Record *record) {
    const float t = (float)frame / Frames;
    now_seconds = (float)frame / 120;
    next_row = 0;
    for (int i = 0; i < Workers; ++i)
        SetEvent(begin_work[i]);
    move_rows();
    WaitForMultipleObjects(Workers, end_work, TRUE, INFINITE);
    const float eye[3] = {sine(t * 9) * 40, 16 + sine(t * 13) * 6, t * 9 * Side * .72f - 20};
    const float yaw = sine(t * 7) * .5f, pitch = -.12f;
    const float cy = cosine(yaw), sy = sine(yaw), cp = cosine(pitch), sp = sine(pitch);
    const float right[3] = {cy, 0, -sy}, up[3] = {-sy * sp, cp, -cy * sp},
                ahead[3] = {sy * cp, sp, cy * cp};
    const float nearest = .5f, farthest = 260, sx = 9.f / 16 * 1.3f, sv = 1.3f;
    struct {
        float view[4][4], eye[4], time[4];
    } shared = {.eye = {eye[0], eye[1], eye[2]}, .time = {now_seconds}};
    float dr = 0, du = 0, da = 0;
    for (int i = 0; i < 3; ++i) {
        shared.view[i][0] = right[i] * sx;
        shared.view[i][1] = up[i] * sv;
        shared.view[i][2] = ahead[i] * farthest / (farthest - nearest);
        shared.view[i][3] = ahead[i];
        dr -= right[i] * eye[i];
        du -= up[i] * eye[i];
        da -= ahead[i] * eye[i];
    }
    shared.view[3][0] = dr * sx;
    shared.view[3][1] = du * sv;
    shared.view[3][2] = (da - nearest) * farthest / (farthest - nearest);
    shared.view[3][3] = da;
    update(frame_data, &shared, sizeof shared);
    static const float sky[] = {.5f, .6f, .75f, 1};
    ID3D11DeviceContext_OMSetRenderTargets(context, 1, &target, depth);
    ID3D11DeviceContext_ClearRenderTargetView(context, target, sky);
    ID3D11DeviceContext_ClearDepthStencilView(context, depth, D3D11_CLEAR_DEPTH, 1, 0);
    unsigned draws = 0;
    int bound = -1, image = -1, blended = -1;
    for (int i = 0; i < Objects; ++i) {
        const Object *o = &objects[i];
        float d[3] = {moved[i][0] - eye[0], moved[i][1] - eye[1], moved[i][2] - eye[2]};
        float a = d[0] * ahead[0] + d[1] * ahead[1] + d[2] * ahead[2];
        float side = d[0] * right[0] + d[1] * right[1] + d[2] * right[2];
        if (a < -4 || a > farthest || side * sx > a + 8 || side * sx < -a - 8)
            continue;
        int m = (int)o->material, x = (int)o->texture, glass = i % 11 == 0;
        if (!loaded[x]) {
            load_texture(x);
            ++record->loads;
        }
        if (!used[m]) {
            used[m] = true;
            ++record->materials;
        }
        if (m != bound)
            ID3D11DeviceContext_PSSetShader(context, shaders[bound = m], NULL, 0);
        if (x != image)
            ID3D11DeviceContext_PSSetShaderResources(context, 0, 1, &views[image = x]);
        if (glass != blended)
            ID3D11DeviceContext_OMSetBlendState(context, blends[blended = glass], NULL, ~0u);
        const float data[12] = {moved[i][0], moved[i][1], moved[i][2], moved[i][3],
                                o->size,     o->height,   o->size,     o->size / 2,
                                o->r,        o->g,        o->b,        glass ? .6f : 1};
        update(object_data, data, sizeof data);
        ID3D11DeviceContext_DrawIndexed(context, 36, 0, 0);
        ++draws;
    }
    return draws;
}

static uint8_t thumbs[Samples][ThumbH][ThumbW][3];
static void sample_picture(int index) {
    D3D11_MAPPED_SUBRESOURCE map;
    ID3D11DeviceContext_CopyResource(context, (ID3D11Resource *)staging, (ID3D11Resource *)back);
    CHECK("frame",
          ID3D11DeviceContext_Map(context, (ID3D11Resource *)staging, 0, D3D11_MAP_READ, 0, &map));
    for (int y = 0; y < ThumbH; ++y) {
        const uint8_t *row = (uint8_t *)map.pData + (y * Height / ThumbH + 6) * map.RowPitch;
        for (int x = 0; x < ThumbW; ++x)
            for (int c = 0; c < 3; ++c)
                thumbs[index][y][x][c] = row[(x * Width / ThumbW + 6) * 4 + c];
    }
    ID3D11DeviceContext_Unmap(context, (ID3D11Resource *)staging, 0);
}

static void save(const char *name, const void *data, DWORD size) {
    DWORD n;
    HANDLE file = CreateFileA(name, GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE || !WriteFile(file, data, size, &n, NULL) || n != size)
        fail(24, "saves", name, (long)GetLastError());
    CloseHandle(file);
}

void start(void) {
    say("STAGE process tour");
    CreateDirectoryA("Saves", NULL);
    stream =
        CreateFileA("Assets\\tour.dat", GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (stream == INVALID_HANDLE_VALUE)
        fail(22, "assets", "Assets\\tour.dat is missing", (long)GetLastError());
    WNDCLASSA wc = {
        .lpfnWndProc = events, .lpszClassName = "VirtaxTour", .hInstance = GetModuleHandleA(NULL)};
    RegisterClassA(&wc);
    HWND window = CreateWindowA("VirtaxTour", "Virtax tour", WS_VISIBLE | WS_POPUP, 0, 0, Width, Height,
                                NULL, NULL, wc.hInstance, NULL);
    if (!window)
        fail(25, "window", "cannot create the game window", (long)GetLastError());
    SetForegroundWindow(window);
    open_device(window);
    say("STAGE device");
    open_scene();
    for (uintptr_t i = 0; i < Workers; ++i) {
        begin_work[i] = CreateEventA(NULL, FALSE, FALSE, NULL);
        end_work[i] = CreateEventA(NULL, FALSE, FALSE, NULL);
        CloseHandle(CreateThread(NULL, 0, worker, (void *)i, 0, NULL));
    }
    say("STAGE loaded");
    static Record records[Frames];
    LARGE_INTEGER rate, now, last, begun, drawn;
    QueryPerformanceFrequency(&rate);
    timeBeginPeriod(1);
    const double tick = (double)rate.QuadPart, us = 1e6 / tick;
    const LONGLONG period = (LONGLONG)(tick / 120);
    double draws = 0;
    // Let the picture reach the capture before measuring.
    Sleep(1000);
    QueryPerformanceCounter(&last);
    LONGLONG next = last.QuadPart;
    for (unsigned frame = 0; frame < Frames; ++frame) {
        MSG msg;
        while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE))
            DispatchMessageA(&msg);
        Record *record = &records[frame];
        QueryPerformanceCounter(&begun);
        draws += draw(frame, record);
        QueryPerformanceCounter(&drawn);
        // Reading the picture back stalls. Leave it out of these intervals.
        bool sample = frame % (Frames / Samples) == Frames / Samples - 1;
        if (sample)
            sample_picture(frame / (Frames / Samples));
        CHECK("frame", IDXGISwapChain_Present(swap, 0, 0));
        QueryPerformanceCounter(&now);
        record->work = (uint32_t)((double)(drawn.QuadPart - begun.QuadPart) * us);
        record->present = sample ? 0 : (uint32_t)((double)(now.QuadPart - drawn.QuadPart) * us);
        record->interval = sample ? 0 : (uint32_t)((double)(now.QuadPart - last.QuadPart) * us);
        next += period;
        if (next < now.QuadPart || sample)
            next = now.QuadPart;
        last = now;
        while (QueryPerformanceCounter(&now), now.QuadPart < next)
            Sleep((double)(next - now.QuadPart) > tick * .002 ? 1 : 0);
    }
    save("Saves\\tour.log", records, sizeof records);
    save("Saves\\tour.rgb", thumbs, sizeof thumbs);
    say("STAGE exit %d draws per frame", (int)(draws / Frames));
    ExitProcess(0);
}
