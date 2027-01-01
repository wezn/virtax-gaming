// Direct3D 11, or Direct3D 10 with the same shaders (-DUSE_D3D10).
#include "course.h"
#ifdef USE_D3D10
#include <d3d10.h>
#define D3D(name) ID3D10##name
#define CALL(name, ...) ID3D10Device_##name(device, __VA_ARGS__)
#define DRAW(name, ...) ID3D10Device_##name(device, __VA_ARGS__)
#define DRAW0(name) ID3D10Device_##name(device)
#define FLAG(name) D3D10_##name
#define STAGES(version) version "_4_0"
#else
#include <d3d11.h>
#define D3D(name) ID3D11##name
#define CALL(name, ...) ID3D11Device_##name(device, __VA_ARGS__)
#define DRAW(name, ...) ID3D11DeviceContext_##name(context, __VA_ARGS__)
#define FLAG(name) D3D11_##name
#define STAGES(version) version "_5_0"
static ID3D11DeviceContext *context;
#endif
#include <d3dcompiler.h>

static D3D(Device) * device;
static D3D(RenderTargetView) * target;
static D3D(Buffer) * constants;
static IDXGISwapChain *swap;

static const char source[] = "cbuffer Data:register(b0){float4 area;float4 color;};"
                             "float4 vert(uint id:SV_VertexID):SV_POSITION{"
                             "float2 p=area.xy+float2(id&1,id>>1)*area.zw;"
                             "return float4(p*float2(2.0/1920,-2.0/1080)+float2(-1,1),0,1);}"
                             "float4 frag(float4 p:SV_POSITION):SV_TARGET{return color;}";

static ID3DBlob *compile(const char *entry, const char *profile) {
    ID3DBlob *out, *errors = NULL;
    CHECK("shader",
          D3DCompile(source, sizeof source - 1, NULL, NULL, NULL, entry, profile, 0, 0, &out, &errors));
    return out;
}

static void open(HWND window) {
    DXGI_SWAP_CHAIN_DESC desc = {
        .BufferDesc = {.Width = Width, .Height = Height, .Format = DXGI_FORMAT_R8G8B8A8_UNORM},
        .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
        .BufferCount = 2,
        .OutputWindow = window,
        .SampleDesc = {.Count = 1},
        .Windowed = TRUE};
#ifdef USE_D3D10
    CHECK("device", D3D10CreateDeviceAndSwapChain(NULL, D3D10_DRIVER_TYPE_HARDWARE, NULL, 0,
                                                  D3D10_SDK_VERSION, &desc, &swap, &device));
#else
    D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK("device",
          D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, &level, 1,
                                        D3D11_SDK_VERSION, &desc, &swap, &device, NULL, &context));
#endif
    D3D(Texture2D) * image;
#ifdef USE_D3D10
    CHECK("device", IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D10Texture2D, (void **)&image));
#else
    CHECK("device", IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D11Texture2D, (void **)&image));
#endif
    CHECK("device", CALL(CreateRenderTargetView, (D3D(Resource) *)image, NULL, &target));
    ID3DBlob *a = compile("vert", STAGES("vs")), *b = compile("frag", STAGES("ps"));
    D3D(VertexShader) * vs;
    D3D(PixelShader) * ps;
#ifdef USE_D3D10
    CHECK("shader",
          CALL(CreateVertexShader, ID3D10Blob_GetBufferPointer(a), ID3D10Blob_GetBufferSize(a), &vs));
    CHECK("shader",
          CALL(CreatePixelShader, ID3D10Blob_GetBufferPointer(b), ID3D10Blob_GetBufferSize(b), &ps));
    D3D10_BUFFER_DESC size = {.ByteWidth = 32, .BindFlags = D3D10_BIND_CONSTANT_BUFFER};
    D3D10_RASTERIZER_DESC raster = {.FillMode = D3D10_FILL_SOLID, .CullMode = D3D10_CULL_NONE};
    D3D10_VIEWPORT view = {0, 0, Width, Height, 0, 1};
    ID3D10Device_VSSetShader(device, vs);
    ID3D10Device_PSSetShader(device, ps);
#else
    CHECK("shader", CALL(CreateVertexShader, ID3D10Blob_GetBufferPointer(a),
                         ID3D10Blob_GetBufferSize(a), NULL, &vs));
    CHECK("shader", CALL(CreatePixelShader, ID3D10Blob_GetBufferPointer(b), ID3D10Blob_GetBufferSize(b),
                         NULL, &ps));
    D3D11_BUFFER_DESC size = {.ByteWidth = 32, .BindFlags = D3D11_BIND_CONSTANT_BUFFER};
    D3D11_RASTERIZER_DESC raster = {.FillMode = D3D11_FILL_SOLID, .CullMode = D3D11_CULL_NONE};
    D3D11_VIEWPORT view = {0, 0, Width, Height, 0, 1};
    ID3D11DeviceContext_VSSetShader(context, vs, NULL, 0);
    ID3D11DeviceContext_PSSetShader(context, ps, NULL, 0);
#endif
    D3D(RasterizerState) * cull;
    CHECK("device", CALL(CreateBuffer, &size, NULL, &constants));
    CHECK("device", CALL(CreateRasterizerState, &raster, &cull));
    DRAW(RSSetState, cull);
    DRAW(RSSetViewports, 1, &view);
    DRAW(VSSetConstantBuffers, 0, 1, &constants);
    DRAW(PSSetConstantBuffers, 0, 1, &constants);
    DRAW(IASetPrimitiveTopology, (int)FLAG(PRIMITIVE_TOPOLOGY_TRIANGLESTRIP));
}

static void begin(float r, float g, float b) {
    float color[] = {r, g, b, 1};
    DRAW(OMSetRenderTargets, 1, &target, NULL);
    DRAW(ClearRenderTargetView, target, color);
}

static void fill(int x, int y, int w, int h, float r, float g, float b) {
    float data[8] = {x, y, w, h, r, g, b, 1};
    DRAW(UpdateSubresource, (D3D(Resource) *)constants, 0, NULL, data, 0, 0);
    DRAW(Draw, 4, 0);
}

static void patch(int x, int y, int w, int h) { fill(x, y, w, h, .2f, .6f, 1); }

static void present(void) { CHECK("frame", IDXGISwapChain_Present(swap, Vsync, 0)); }

static void finish(void) {
    IDXGISwapChain_Release(swap);
#ifdef USE_D3D10
    ID3D10Device_ClearState(device);
#else
    ID3D11DeviceContext_ClearState(context);
    ID3D11DeviceContext_Flush(context);
    ID3D11DeviceContext_Release(context);
#endif
    D3D(Device_Release)(device);
}

#ifdef USE_D3D10
const Backend backend = {"Direct3D 10", open, begin, fill, patch, present, finish};
#else
const Backend backend = {"Direct3D 11", open, begin, fill, patch, present, finish};
#endif
