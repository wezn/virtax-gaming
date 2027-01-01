// Direct3D 9 with a vs_3_0/ps_3_0 patch, or fixed-function Direct3D 8 (-DUSE_D3D8).
#include "course.h"
#ifdef USE_D3D8
#include <d3d8.h>
#define DEVICE IDirect3DDevice8
#define METHOD(name) IDirect3DDevice8_##name
#else
#include <d3d9.h>
#include <d3dcompiler.h>
#define DEVICE IDirect3DDevice9
#define METHOD(name) IDirect3DDevice9_##name
#endif

static DEVICE *device;
#ifndef USE_D3D8
static IDirect3DVertexShader9 *vs;
static IDirect3DPixelShader9 *ps;
static const char source[] = "float4 color:register(c0);"
                             "float4 vert(float4 p:POSITION):POSITION{return p;}"
                             "float4 frag():COLOR{return color;}";
static ID3DBlob *compile(const char *entry, const char *profile) {
    ID3DBlob *out, *errors = NULL;
    CHECK("shader",
          D3DCompile(source, sizeof source - 1, NULL, NULL, NULL, entry, profile, 0, 0, &out, &errors));
    return out;
}
#endif

static void open(HWND window) {
    D3DPRESENT_PARAMETERS mode = {.BackBufferWidth = Width,
                                  .BackBufferHeight = Height,
                                  .BackBufferFormat = D3DFMT_X8R8G8B8,
                                  .BackBufferCount = 1,
                                  .SwapEffect = D3DSWAPEFFECT_DISCARD,
                                  .hDeviceWindow = window,
                                  .Windowed = TRUE};
#ifdef USE_D3D8
    IDirect3D8 *d3d = Direct3DCreate8(D3D_SDK_VERSION);
    if (!d3d)
        fail(30, "device", "Direct3DCreate8", 0);
    CHECK("device", IDirect3D8_CreateDevice(d3d, 0, D3DDEVTYPE_HAL, window,
                                            D3DCREATE_HARDWARE_VERTEXPROCESSING, &mode, &device));
#else
    mode.PresentationInterval = Vsync ? D3DPRESENT_INTERVAL_ONE : D3DPRESENT_INTERVAL_IMMEDIATE;
    IDirect3D9 *d3d = Direct3DCreate9(D3D_SDK_VERSION);
    if (!d3d)
        fail(30, "device", "Direct3DCreate9", 0);
    CHECK("device", IDirect3D9_CreateDevice(d3d, 0, D3DDEVTYPE_HAL, window,
                                            D3DCREATE_HARDWARE_VERTEXPROCESSING, &mode, &device));
    ID3DBlob *a = compile("vert", "vs_3_0"), *b = compile("frag", "ps_3_0");
    CHECK("shader", METHOD(CreateVertexShader)(device, ID3D10Blob_GetBufferPointer(a), &vs));
    CHECK("shader", METHOD(CreatePixelShader)(device, ID3D10Blob_GetBufferPointer(b), &ps));
#endif
    METHOD(SetRenderState)(device, D3DRS_CULLMODE, D3DCULL_NONE);
    METHOD(SetRenderState)(device, D3DRS_LIGHTING, FALSE);
    METHOD(SetRenderState)(device, D3DRS_ZENABLE, FALSE);
}

static D3DCOLOR pack(float r, float g, float b) {
    return D3DCOLOR_XRGB((int)(r * 255 + .5f), (int)(g * 255 + .5f), (int)(b * 255 + .5f));
}

static void begin(float r, float g, float b) {
    CHECK("frame", METHOD(BeginScene)(device));
    CHECK("frame", METHOD(Clear)(device, 0, NULL, D3DCLEAR_TARGET, pack(r, g, b), 1, 0));
}

static void fill(int x, int y, int w, int h, float r, float g, float b) {
    D3DRECT area = {x, y, x + w, y + h};
    CHECK("frame", METHOD(Clear)(device, 1, &area, D3DCLEAR_TARGET, pack(r, g, b), 1, 0));
}

static void patch(int x, int y, int w, int h) {
#ifdef USE_D3D8
    struct {
        float x, y, z, rhw;
        D3DCOLOR color;
    } v[4];
    for (int i = 0; i < 4; ++i) {
        v[i].x = x + (i & 1) * w - .5f;
        v[i].y = y + (i >> 1) * h - .5f;
        v[i].z = 0;
        v[i].rhw = 1;
        v[i].color = pack(.2f, .6f, 1);
    }
    CHECK("frame", METHOD(SetVertexShader)(device, D3DFVF_XYZRHW | D3DFVF_DIFFUSE));
#else
    float v[4][4];
    for (int i = 0; i < 4; ++i) {
        v[i][0] = (x + (i & 1) * w - .5f) * 2 / Width - 1;
        v[i][1] = 1 - (y + (i >> 1) * h - .5f) * 2 / Height;
        v[i][2] = 0;
        v[i][3] = 1;
    }
    static const D3DVERTEXELEMENT9 layout[] = {{0, 0, D3DDECLTYPE_FLOAT4, 0, D3DDECLUSAGE_POSITION, 0},
                                               D3DDECL_END()};
    static IDirect3DVertexDeclaration9 *format;
    static const float color[] = {.2f, .6f, 1, 1};
    if (!format)
        CHECK("shader", METHOD(CreateVertexDeclaration)(device, layout, &format));
    METHOD(SetVertexDeclaration)(device, format);
    METHOD(SetVertexShader)(device, vs);
    METHOD(SetPixelShader)(device, ps);
    METHOD(SetPixelShaderConstantF)(device, 0, color, 1);
#endif
    CHECK("frame", METHOD(DrawPrimitiveUP)(device, D3DPT_TRIANGLESTRIP, 2, v, sizeof v[0]));
}

static void present(void) {
    CHECK("frame", METHOD(EndScene)(device));
    CHECK("frame", METHOD(Present)(device, NULL, NULL, NULL, NULL));
}

static void finish(void) { METHOD(Release)(device); }

#ifdef USE_D3D8
const Backend backend = {"Direct3D 8", open, begin, fill, patch, present, finish};
#else
const Backend backend = {"Direct3D 9", open, begin, fill, patch, present, finish};
#endif
