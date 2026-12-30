// Windows x64 D3D11 smoke test. Require hardware feature level 11, a real
// swap chain, exact GPU pixel readback and successful presentation.
#define COBJMACROS
#include <d3d11.h>
#include <dxgi1_4.h>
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

// A DXGI adapter description and a local-memory budget are distinct queries.
// Neither tells us how much RAM the host can safely spare for this process.
static void memory_info(ID3D11Device *dev) {
    IDXGIDevice *dxgi;
    IDXGIAdapter *adapter;
    DXGI_ADAPTER_DESC desc;
    CHECK(ID3D11Device_QueryInterface(dev, &IID_IDXGIDevice, (void **)&dxgi));
    CHECK(IDXGIDevice_GetAdapter(dxgi, &adapter));
    CHECK(IDXGIAdapter_GetDesc(adapter, &desc));
    char line[128];
    wsprintfA(line, "DXGI adapter MiB: dedicated %u shared %u\n",
              (UINT)(desc.DedicatedVideoMemory >> 20), (UINT)(desc.SharedSystemMemory >> 20));
    report(line);
    IDXGIAdapter3 *newer;
    if (SUCCEEDED(IDXGIAdapter_QueryInterface(adapter, &IID_IDXGIAdapter3, (void **)&newer))) {
        DXGI_QUERY_VIDEO_MEMORY_INFO local;
        if (SUCCEEDED(IDXGIAdapter3_QueryVideoMemoryInfo(newer, 0, DXGI_MEMORY_SEGMENT_GROUP_LOCAL,
                                                         &local))) {
            wsprintfA(line, "DXGI local budget MiB: %u\n", (UINT)(local.Budget >> 20));
            report(line);
        }
        IDXGIAdapter3_Release(newer);
    }
    IDXGIAdapter_Release(adapter);
    IDXGIDevice_Release(dxgi);
}

// Hold more than 1 GiB of device resources while reusing one 64 MiB staging
// texture. Each word identifies a unique layer and position in the set.
static void textures(ID3D11Device *dev, ID3D11DeviceContext *ctx) {
    enum { Side = 4096, Count = 18 };
    D3D11_TEXTURE2D_DESC shape = {.Width = Side,
                                  .Height = Side,
                                  .MipLevels = 1,
                                  .ArraySize = 1,
                                  .Format = DXGI_FORMAT_R8G8B8A8_UNORM,
                                  .SampleDesc = {.Count = 1},
                                  .Usage = D3D11_USAGE_STAGING,
                                  .CPUAccessFlags = D3D11_CPU_ACCESS_WRITE | D3D11_CPU_ACCESS_READ};
    ID3D11Texture2D *staging, *images[Count];
    CHECK(ID3D11Device_CreateTexture2D(dev, &shape, NULL, &staging));
    shape.Usage = D3D11_USAGE_DEFAULT;
    shape.CPUAccessFlags = 0;
    shape.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
    ID3D11Resource *buffer = (ID3D11Resource *)staging;
    D3D11_MAPPED_SUBRESOURCE map;
    for (UINT i = 0; i < Count; ++i) {
        CHECK(ID3D11Device_CreateTexture2D(dev, &shape, NULL, &images[i]));
        CHECK(ID3D11DeviceContext_Map(ctx, buffer, 0, D3D11_MAP_WRITE, 0, &map));
        for (UINT y = 0; y < Side; ++y) {
            UINT *row = (UINT *)((BYTE *)map.pData + y * map.RowPitch);
            for (UINT x = 0; x < Side; ++x)
                row[x] = ((i + 1) << 24) | (y << 12) | x;
        }
        ID3D11DeviceContext_Unmap(ctx, buffer, 0);
        ID3D11DeviceContext_CopyResource(ctx, (ID3D11Resource *)images[i], buffer);
    }
    // Poison the last upload so that a missing first download also fails.
    CHECK(ID3D11DeviceContext_Map(ctx, buffer, 0, D3D11_MAP_WRITE, 0, &map));
    *(UINT *)map.pData = 0;
    ID3D11DeviceContext_Unmap(ctx, buffer, 0);
    for (UINT i = Count; i-- > 0;) {
        ID3D11DeviceContext_CopyResource(ctx, buffer, (ID3D11Resource *)images[i]);
        CHECK(ID3D11DeviceContext_Map(ctx, buffer, 0, D3D11_MAP_READ, 0, &map));
        for (UINT y = 0; y < Side; ++y) {
            const UINT *row = (const UINT *)((const BYTE *)map.pData + y * map.RowPitch);
            for (UINT x = 0; x < Side; ++x) {
                if (row[x] != (((i + 1) << 24) | (y << 12) | x)) {
                    char error[128];
                    wsprintfA(error, "Texture %u mismatch at %u,%u\n", i, x, y);
                    report(error);
                    ExitProcess(3);
                }
            }
        }
        ID3D11DeviceContext_Unmap(ctx, buffer, 0);
        ID3D11Texture2D_Release(images[i]);
    }
    ID3D11Texture2D_Release(staging);
    report("D3D11 textures verified: 18 x 4096x4096, 1152 MiB, 301989888 pixels\n");
}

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
    memory_info(dev);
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
    char check[2];
    if (GetEnvironmentVariableA("VIRTAX_CHECK_TEXTURES", check, sizeof(check)) == 1 && check[0] == '1')
        textures(dev, ctx);
    ExitProcess(0);
}
