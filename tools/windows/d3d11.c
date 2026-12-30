// Windows x64 D3D11 smoke test. Require hardware feature level 11, a real
// swap chain, exact GPU pixel readback and successful presentation.
#define COBJMACROS
#include <d3d11.h>
#include <windows.h>

static void report(const char *message) {
    DWORD count;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), message, lstrlenA(message), &count, NULL);
}
#define CHECK(call)                                                                                    \
    do {                                                                                               \
        HRESULT hr = (call);                                                                           \
        if (FAILED(hr)) {                                                                              \
            report(#call " failed\n");                                                                 \
            ExitProcess(1);                                                                            \
        }                                                                                              \
    } while (0)

void start(void) {
    HWND window = CreateWindowExA(0, "STATIC", "D3D11 check", WS_OVERLAPPEDWINDOW | WS_VISIBLE, 50, 50,
                                  800, 600, NULL, NULL, NULL, NULL);
    if (!window) {
        report("window failed\n");
        ExitProcess(1);
    }
    DXGI_SWAP_CHAIN_DESC desc = {
        .BufferDesc = {.Width = 640, .Height = 360, .Format = DXGI_FORMAT_R8G8B8A8_UNORM},
        .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
        .BufferCount = 2,
        .OutputWindow = window,
        .SampleDesc = {.Count = 1},
        .Windowed = TRUE};
    ID3D11Device *dev;
    ID3D11DeviceContext *ctx;
    IDXGISwapChain *swap;
    D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK(D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, &level, 1,
                                        D3D11_SDK_VERSION, &desc, &swap, &dev, NULL, &ctx));
    ID3D11Texture2D *image, *copy;
    ID3D11RenderTargetView *target;
    CHECK(IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D11Texture2D, (void **)&image));
    CHECK(ID3D11Device_CreateRenderTargetView(dev, (ID3D11Resource *)image, NULL, &target));
    D3D11_TEXTURE2D_DESC shape;
    ID3D11Texture2D_GetDesc(image, &shape);
    shape.Usage = D3D11_USAGE_STAGING;
    shape.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    shape.BindFlags = shape.MiscFlags = 0;
    CHECK(ID3D11Device_CreateTexture2D(dev, &shape, NULL, &copy));
    for (unsigned i = 0; i < 3; i++) {
        float color[4] = {0, 0, 0, 1};
        color[i] = 1;
        ID3D11DeviceContext_ClearRenderTargetView(ctx, target, color);
        ID3D11DeviceContext_CopyResource(ctx, (ID3D11Resource *)copy, (ID3D11Resource *)image);
        D3D11_MAPPED_SUBRESOURCE map;
        CHECK(ID3D11DeviceContext_Map(ctx, (ID3D11Resource *)copy, 0, D3D11_MAP_READ, 0, &map));
        for (unsigned y = 0; y < shape.Height; y++) {
            DWORD *row = (DWORD *)((BYTE *)map.pData + y * map.RowPitch);
            for (unsigned x = 0; x < shape.Width; x++) {
                if (row[x] != (0xff000000u | (255u << (8 * i)))) {
                    report("wrong pixel\n");
                    ExitProcess(2);
                }
            }
        }
        ID3D11DeviceContext_Unmap(ctx, (ID3D11Resource *)copy, 0);
        CHECK(IDXGISwapChain_Present(swap, 0, 0));
    }
    report("D3D11 feature level 11.0: three 640x360 frames verified and presented\n");
    ExitProcess(0);
}
