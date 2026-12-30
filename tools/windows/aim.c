// Full-screen Windows input-to-photon test. No CRT or game installation needed.
#define COBJMACROS
#include <d3d11.h>
#include <d3dcompiler.h>
#include <mmsystem.h>
#include <windows.h>

int _fltused;
static void report(const char *s) {
    DWORD n;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), s, lstrlenA(s), &n, NULL);
}
#define CHECK(call)                                                                                    \
    do {                                                                                               \
        if (FAILED(call)) {                                                                            \
            report(#call " failed\n");                                                                 \
            ExitProcess(1);                                                                            \
        }                                                                                              \
    } while (0)
static float state[12];
static unsigned seed = 177;
static float offset(void) {
    seed = seed * 1664525 + 1013904223;
    return ((int)(seed >> 16) - 32768) / 32768.f;
}
static struct {
    DWORD riff, size, wave, fmt, len;
    WORD pcm, channels;
    DWORD rate, bytes;
    WORD align, bits;
    DWORD data, length;
    short samples[4800];
} sound = {0x46464952, 9636, 0x45564157, 0x20746d66, 16, 1, 2, 48000, 192000, 4, 16, 0x61746164, 9600};
static void shoot(void) {
    float dx = state[2] - state[0], dy = state[3] - state[1];
    state[6] = 1;
    if (dx * dx + dy * dy < 45 * 45) {
        state[2] = state[0] + offset() * 640;
        state[3] = state[1] + offset() * 350;
        state[7] = 1;
        state[8] += 1;
        if (state[8] > 10)
            state[8] = 1;
        PlaySoundA((const char *)&sound, NULL, SND_MEMORY | SND_ASYNC | SND_NODEFAULT);
    }
}
static LRESULT CALLBACK events(HWND h, UINT msg, WPARAM w, LPARAM l) {
    if (msg == WM_INPUT) {
        RAWINPUT raw;
        UINT n = sizeof raw;
        if (GetRawInputData((HRAWINPUT)l, RID_INPUT, &raw, &n, sizeof(RAWINPUTHEADER)) == sizeof raw &&
            raw.header.dwType == RIM_TYPEMOUSE && !(raw.data.mouse.usFlags & MOUSE_MOVE_ABSOLUTE)) {
            state[0] += raw.data.mouse.lLastX;
            state[1] += raw.data.mouse.lLastY;
        }
    }
    if (msg == WM_KEYDOWN && w == 'R') {
        state[0] = state[1] = state[2] = state[3] = state[8] = 0;
    }
    if ((msg == WM_KEYDOWN || msg == WM_KEYUP) && w == VK_SPACE)
        state[5] = msg == WM_KEYDOWN;
    if (msg == WM_LBUTTONDOWN)
        shoot();
    if (msg == WM_DESTROY)
        ExitProcess(0);
    return DefWindowProcA(h, msg, w, l);
}
static const char source[] =
    "cbuffer Data:register(b0){float4 pos;float4 fx;float4 stats;};"
    "float4 vert(uint id:SV_VertexID):SV_POSITION {return float4(id==2?3:-1,id==1?3:-1,0,1);}"
    "float4 frag(float4 p:SV_POSITION):SV_TARGET{"
    "float2 q=p.xy-stats.zw;float2 u=q+pos.xy;"
    "float2 grid=abs(frac(u/96+.5)-.5)*96;"
    "float d=length(u-pos.zw);float r=length(q);"
    "float3 aqua=float3(.2,1,.85);float3 hot=float3(1,.35,.16);"
    "float3 c=float3(.025,.06,.105)+float3(.025,.075,.105)*saturate(1-r/1100);"
    "c+=float3(.02,.06,.075)*saturate(1.4-min(grid.x,grid.y));"
    "c+=aqua*.32*saturate(1.6-length(grid));"
    "c+=float3(.02,.095,.13)*saturate(1-abs(frac((r-fx.x*165)/520)-.5)*12);"
    "float2 limit=stats.zw-float2(80,75);float2 v=q-clamp(pos.zw-pos.xy,-limit,limit);"
    "if(d>50 && length(v)<12)c=hot;"
    "c+=hot*.27*saturate(1-d/110);"
    "if(d<45)c=hot*(.75+.25*saturate(1-d/45));"
    "if(abs(d-32)<2||d<6)c=float3(1,.94,.81);"
    "if(abs(d-52)<1.5)c=hot;"
    "if(abs(r-16)<1.4||r<2.5||(r<27&&r>10&&min(abs(q.x),abs(q.y))<1.5))c=1;"
    "if(abs(r-34)<3)c+=fx.z;"
    "if(abs(q.y+limit.y)<5&&abs(q.x)<295&&frac((q.x+295)/59)<.88)c=(q.x+295)/"
    "59<stats.x?aqua:float3(.13,.23,.29);"
    "c+=aqua*fx.w*.45*saturate(r/850);"
    "if(p.x<32&&p.y<32)c=fx.y;"
    "if(p.x>=32&&p.x<64&&p.y<32)c=pos.x>0?1:0;"
#ifdef FRAME_MARKERS
    // Eight 16-pixel blocks distinguish a fresh D3D draw from another
    // encoding of the same X11 picture. Read the center of each block.
    "if(p.x>=64&&p.x<192&&p.y<16)c=(uint(stats.y)>>((uint(p.x)-64)/16))&1;"
    // Solid RGB references catch range and color matrix errors in streaming.
    "if(p.x>=192&&p.x<320&&p.y<16){uint i=(uint(p.x)-192)/16;"
    "c=i==0?float3(0,0,0):i==1?float3(1,1,1):i==2?float3(.5,.5,.5):"
    "i==3?float3(1,0,0):i==4?float3(0,1,0):i==5?float3(0,0,1):i==6?hot:aqua;}"
#endif
    "return float4(c,1);}";
static ID3DBlob *compile(const char *entry, const char *profile) {
    ID3DBlob *out = NULL, *err = NULL;
    HRESULT hr =
        D3DCompile(source, sizeof source - 1, NULL, NULL, NULL, entry, profile, 0, 0, &out, &err);
    if (FAILED(hr)) {
        if (err)
            report(ID3D10Blob_GetBufferPointer(err));
        ExitProcess(1);
    }
    return out;
}
void start(void) {
    // Open the Wine audio device with silent samples before the first hit.
    PlaySoundA((const char *)&sound, NULL, SND_MEMORY | SND_SYNC | SND_NODEFAULT);
    for (int i = 0; i < 2400; i++) {
        int v = ((i * 17) % 1024 - 512) * (2400 - i) / 150;
        sound.samples[i * 2] = v;
        sound.samples[i * 2 + 1] = v / 2;
    }
    WNDCLASSA wc = {
        .lpfnWndProc = events, .lpszClassName = "VectorRange", .hInstance = GetModuleHandleA(NULL)};
    if (!RegisterClassA(&wc))
        ExitProcess(1);
    int width = GetSystemMetrics(SM_CXSCREEN), height = GetSystemMetrics(SM_CYSCREEN);
    state[10] = width * .5f;
    state[11] = height * .5f;
    HWND h = CreateWindowA("VectorRange", "Vector Range", WS_VISIBLE | WS_POPUP, 0, 0, width, height,
                           NULL, NULL, wc.hInstance, NULL);
    RAWINPUTDEVICE raw = {1, 2, 0, h};
    if (!h || !RegisterRawInputDevices(&raw, 1, sizeof raw))
        ExitProcess(2);
    SetForegroundWindow(h);
    ShowCursor(FALSE);
    DXGI_SWAP_CHAIN_DESC desc = {
        .BufferDesc = {.Width = width, .Height = height, .Format = DXGI_FORMAT_R8G8B8A8_UNORM},
        .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
        .BufferCount = 2,
        .OutputWindow = h,
        .SampleDesc = {.Count = 1},
        .Windowed = TRUE};
    ID3D11Device *dev;
    ID3D11DeviceContext *ctx;
    IDXGISwapChain *swap;
    D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK(D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, &level, 1,
                                        D3D11_SDK_VERSION, &desc, &swap, &dev, NULL, &ctx));
    ID3D11Texture2D *image;
    ID3D11RenderTargetView *target;
    CHECK(IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D11Texture2D, (void **)&image));
    CHECK(ID3D11Device_CreateRenderTargetView(dev, (ID3D11Resource *)image, NULL, &target));
    ID3DBlob *a = compile("vert", "vs_5_0"), *b = compile("frag", "ps_5_0");
    ID3D11VertexShader *vs;
    ID3D11PixelShader *ps;
    CHECK(ID3D11Device_CreateVertexShader(dev, ID3D10Blob_GetBufferPointer(a),
                                          ID3D10Blob_GetBufferSize(a), NULL, &vs));
    CHECK(ID3D11Device_CreatePixelShader(dev, ID3D10Blob_GetBufferPointer(b),
                                         ID3D10Blob_GetBufferSize(b), NULL, &ps));
    ID3D11Buffer *buf;
    D3D11_BUFFER_DESC bd = {.ByteWidth = sizeof state, .BindFlags = D3D11_BIND_CONSTANT_BUFFER};
    CHECK(ID3D11Device_CreateBuffer(dev, &bd, NULL, &buf));
    D3D11_VIEWPORT vp = {0, 0, (float)width, (float)height, 0, 1};
    ID3D11DeviceContext_RSSetViewports(ctx, 1, &vp);
    ID3D11DeviceContext_VSSetShader(ctx, vs, NULL, 0);
    ID3D11DeviceContext_PSSetShader(ctx, ps, NULL, 0);
    ID3D11DeviceContext_PSSetConstantBuffers(ctx, 0, 1, &buf);
    ID3D11DeviceContext_IASetPrimitiveTopology(ctx, D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    report("Ready\n");
    LARGE_INTEGER freq, t;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t);
    LONGLONG start = t.QuadPart, next = start;
    timeBeginPeriod(1);
    for (;;) {
        MSG msg;
        while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE))
            DispatchMessageA(&msg);
        QueryPerformanceCounter(&t);
        if (t.QuadPart < next) {
            Sleep(1);
            continue;
        }
        next += freq.QuadPart / 120;
        if (next < t.QuadPart)
            next = t.QuadPart;
        state[4] = (t.QuadPart - start) / (float)freq.QuadPart;
#ifdef FRAME_MARKERS
        state[9] = (float)(((unsigned)state[9] + 1) & 255);
#endif
        state[6] *= .85f;
        state[7] *= .94f;
        ID3D11DeviceContext_UpdateSubresource(ctx, (ID3D11Resource *)buf, 0, NULL, state, 0, 0);
        ID3D11DeviceContext_OMSetRenderTargets(ctx, 1, &target, NULL);
        ID3D11DeviceContext_Draw(ctx, 3, 0);
        CHECK(IDXGISwapChain_Present(swap, 0, 0));
    }
}
