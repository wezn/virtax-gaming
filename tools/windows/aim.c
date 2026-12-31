// Full-screen Windows game with a visible input marker. No CRT or game installation needed.
#define COBJMACROS
#include "range_surface.h"
#include <d3d11.h>
#include <d3dcompiler.h>
#include <mmsystem.h>
#include <stdbool.h>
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
static bool closing, restarted;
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
#ifdef MENU_KEY
// The integration test opens a menu with a normal cursor, like an inventory.
static bool menu;
static void toggle_menu(HWND h) {
    menu = !menu;
    HCURSOR arrow = menu ? LoadCursorA(NULL, (LPCSTR)IDC_ARROW) : NULL;
    SetClassLongPtrA(h, GCLP_HCURSOR, (LONG_PTR)arrow);
    ShowCursor(menu);
    SetCursor(arrow);
}
#endif
static void key(unsigned code, bool down) {
    restarted |= down && code == 'R';
    if (down && code == 'R')
        state[0] = state[1] = state[2] = state[3] = state[8] = 0;
    if (code == VK_SPACE)
        state[5] = down;
}

// The headless relay already receives relative deltas. Feeding those
// through the desktop loses raw motion on some Wine X11 drivers. Consume
// moves, shots and resets in order before submitting the next render.
static void controls(RangeInput *q) {
    static bool pressed, reset;
    RangeEvent event;
    for (int i = 0; i < RangeCapacity && range_pop(q, &event); ++i) {
        bool down = event.y == 1;
        if (event.op == RangeMove) {
            state[0] += event.x;
            state[1] += event.y;
        } else if (event.op == RangeButton && event.x == 1) {
            if (down && !pressed)
                shoot();
            pressed = down;
        } else if (event.op == RangeKey) {
            if (event.x == 'r' || event.x == 'R') {
                if (down && !reset)
                    key('R', true);
                reset = down;
            } else if (event.x == VK_SPACE) {
                key(VK_SPACE, down);
            }
        } else if (event.op == RangeRelease) {
            pressed = reset = false;
            key(VK_SPACE, false);
        }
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
#ifdef MENU_KEY
    if (msg == WM_KEYDOWN && w == 'E' && !(l & (1 << 30)))
        toggle_menu(h);
#endif
    if (msg == WM_KEYDOWN || msg == WM_KEYUP)
        key((unsigned)w, msg == WM_KEYDOWN);
    if (msg == WM_LBUTTONDOWN)
        shoot();
    if (msg == WM_CLOSE) {
        // Give DXVK the same chance to flush on a normal window close
        // as it gets when the offline shader builder finishes.
        closing = true;
        return 0;
    }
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
    // A pair of lights on the score bar gives immediate feedback on Space.
    // The player can time an actual round trip without firing or losing aim.
    "float lamp=length(float2(abs(q.x)-320,q.y+limit.y));"
    "if(lamp<10)c=lamp>=8?aqua*.65:(fx.y>0?float3(1,1,1):float3(.03,.08,.11));"
    "if(stats.y>=0){"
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
    "}return float4(c,1);}";
// Optional backgrounds which appear as the player scores. Their order matches
// the bits in VIRTAX_EFFECTS and tools/launcher/range_shared.py. The targets,
// crosshair and score stay on top. They are a separate source so that the
// opening shaders, and their DXVK cache keys, never change.
static const char effects_source[] =
    "cbuffer data:register(b0){float4 pos;float4 fx;float4 stats;};"
    "float hash(float2 p){float3 q=frac(p.xyx*float3(.1031,.1030,.0973));"
    "q+=dot(q,q.yzx+33.33);return frac((q.x+q.y)*q.z);}"
    "float noise(float2 p){float2 i=floor(p);float2 f=frac(p);f=f*f*(3-2*f);"
    "return lerp(lerp(hash(i),hash(i+float2(1,0)),f.x),"
    "lerp(hash(i+float2(0,1)),hash(i+1),f.x),f.y);}"
    "float layers(float2 p){float sum=0;float gain=.5;"
    "[unroll]for(int i=0;i<5;i++){sum+=gain*noise(p);"
    "p=float2(p.x*1.6+p.y*1.2,p.y*1.6-p.x*1.2)+float2(3.1,1.7);gain*=.5;}return sum;}"
    "float3 hud(float2 q,float3 c){"
    "float3 aqua=float3(.2,1,.85);float3 hot=float3(1,.35,.16);"
    "float d=length(q+pos.xy-pos.zw);float r=length(q);"
    "c+=hot*.27*saturate(1-d/110);"
    "if(d<45)c=hot*(.75+.25*saturate(1-d/45));"
    "if(abs(d-32)<2||d<6)c=float3(1,.94,.81);if(abs(d-52)<1.5)c=hot;"
    "if(abs(r-16)<1.4||r<2.5||(r<27&&r>10&&min(abs(q.x),abs(q.y))<1.5))c=1;"
    "if(abs(r-34)<3)c+=fx.z;"
    "float2 limit=stats.zw-float2(80,75);"
    "if(abs(q.y+limit.y)<5&&abs(q.x)<295&&frac((q.x+295)/59)<.88)"
    "c=(q.x+295)/59<stats.x?aqua:float3(.13,.23,.29);"
    "c+=aqua*fx.w*.45*saturate(r/850);"
    "float lamp=length(float2(abs(q.x)-320,q.y+limit.y));"
    "if(lamp<10)c=lamp>=8?aqua*.65:(fx.y>0?float3(1,1,1):float3(.03,.08,.11));return c;}"
    // Slow, folded sheets of light.
    "float4 nebula(float4 p:SV_POSITION):SV_TARGET{"
    "float2 q=p.xy-stats.zw;float2 u=(q+pos.xy*.35)/900;float3 c=float3(.012,.02,.06);"
    "[unroll]for(int i=0;i<6;i++){float z=1+i*.32;"
    "float2 v=u*z+float2(i*3.7,i*1.9);float fold=layers(v*1.7+fx.x*.02);"
    "float ribbon=1-abs(sin(v.x*3+fold*7+v.y));"
    "c+=pow(saturate(ribbon),6)*lerp(float3(.1,.9,.6),float3(.6,.15,1),i/6.)*.3*(.5+layers(v*4));}"
    "c+=step(.997,hash(floor(q+pos.xy)/3))*.6;return float4(hud(q,c),1);}"
    // A lit cloud deck below a grid of sparks.
    "float4 ember(float4 p:SV_POSITION):SV_TARGET{"
    "float2 q=p.xy-stats.zw;float2 u=(q+pos.xy*.35)/700;float3 c=float3(.05,.015,.02);float through=1;"
    "[unroll]for(int i=0;i<7;i++){float2 v=u*(1.2+i*.21)+float2(i*.8,-i*.5-fx.x*.03);"
    "float d=smoothstep(.42,.72,layers(v*2));float shade=smoothstep(.3,.8,layers(v*2+float2(.14,.21)));"
    "c+=through*d*lerp(float3(.95,.38,.1),float3(.16,.04,.07),shade)*.42;through*=1-d*.42;}"
    "[unroll]for(int k=1;k<4;k++){float2 v=(q+pos.xy*.5)/(60*k)+float2(0,fx.x*k*.4);"
    "float2 cell=frac(v)-.5-(float2(hash(floor(v)),hash(floor(v)+7))-.5)*.7;"
    "c+=float3(1,.6,.2)*saturate(.03/(dot(cell,cell)*40+.01)-.05)*.5;}return float4(hud(q,c),1);}";
enum { EffectCount = 2 };
static const struct {
    const char *entry;
    int from, until;
} effects[EffectCount] = {{"nebula", 3, 5}, {"ember", 7, 9}};
static ID3DBlob *compile(const char *text, SIZE_T length, const char *entry, const char *profile) {
    ID3DBlob *out = NULL, *err = NULL;
    HRESULT hr = D3DCompile(text, length, NULL, NULL, NULL, entry, profile, 0, 0, &out, &err);
    if (FAILED(hr)) {
        if (err)
            report(ID3D10Blob_GetBufferPointer(err));
        ExitProcess(1);
    }
    return out;
}
// On the private headless guest the encoder is the only display. Read the
// finished D3D11 target once, without queueing a second GPU presentation
// through the X server. The ordinary desktop still uses its swap chain.
static RangeSurface *open_surface(void) {
    HANDLE file = CreateFileA("Z:\\dev\\shm\\virtax-range.bgra", GENERIC_READ | GENERIC_WRITE,
                              FILE_SHARE_READ, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        ExitProcess(3);
    HANDLE mapping = CreateFileMappingA(file, NULL, PAGE_READWRITE, 0, sizeof(RangeSurface), NULL);
    CloseHandle(file);
    if (!mapping)
        ExitProcess(4);
    RangeSurface *surface = MapViewOfFile(mapping, FILE_MAP_WRITE, 0, 0, sizeof(RangeSurface));
    CloseHandle(mapping);
    if (!surface)
        ExitProcess(5);
    return surface;
}

static void publish(ID3D11DeviceContext *ctx, ID3D11Texture2D *image, ID3D11Texture2D *readback,
                    RangeSurface *surface, uint32_t serial) {
    D3D11_MAPPED_SUBRESOURCE pixels;
    ID3D11DeviceContext_CopyResource(ctx, (ID3D11Resource *)readback, (ID3D11Resource *)image);
    CHECK(ID3D11DeviceContext_Map(ctx, (ID3D11Resource *)readback, 0, D3D11_MAP_READ, 0, &pixels));
    BYTE *frame = surface->frames[range_slot(serial)];
    const BYTE *data = pixels.pData;
    if (pixels.RowPitch == RangeStride) {
        __movsb(frame, data, RangeHeight * RangeStride);
    } else {
        for (int row = 0; row < RangeHeight; ++row)
            __movsb(frame + row * RangeStride, data + row * pixels.RowPitch, RangeStride);
    }
    ID3D11DeviceContext_Unmap(ctx, (ID3D11Resource *)readback, 0);
    uint32_t consumed = __atomic_load_n(&surface->input.read, __ATOMIC_RELAXED);
    __atomic_store_n(&surface->consumed[range_slot(serial)], consumed, __ATOMIC_RELAXED);
    // A full barrier separates the completed copy from the next slot.
    InterlockedExchange((LONG *)&surface->serial, (LONG)serial);
}

// The finished bytecode is an ordinary game file, as in a shipped game. The
// offline builder writes it once. It says nothing about the GPU or its driver.
static BYTE bytecode[256 << 10];
static DWORD load_bytecode(unsigned i) {
    char path[64];
    DWORD size = 0, written = 0;
    wsprintfA(path, "C:\\VirtaxShaders\\%s.dxbc", effects[i].entry);
    HANDLE file = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (file != INVALID_HANDLE_VALUE) {
        bool complete = ReadFile(file, bytecode, sizeof bytecode, &size, NULL);
        CloseHandle(file);
        if (complete && size && size < sizeof bytecode)
            return size;
    }
    ID3DBlob *built = compile(effects_source, sizeof effects_source - 1, effects[i].entry, "ps_5_0");
    size = ID3D10Blob_GetBufferSize(built);
    if (size >= sizeof bytecode)
        ExitProcess(8);
    __movsb(bytecode, ID3D10Blob_GetBufferPointer(built), size);
    ID3D10Blob_Release(built);
    file = CreateFileA(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (file != INVALID_HANDLE_VALUE) {
        WriteFile(file, bytecode, size, &written, NULL);
        CloseHandle(file);
    }
    return size;
}
static int effect_mask(const char *name) {
    char text[4];
    bool given = GetEnvironmentVariableA(name, text, sizeof text) == 1;
    return given && text[0] >= '0' && text[0] < '0' + (1 << EffectCount) ? text[0] - '0' : -1;
}
static ID3D11PixelShader *effect_shader(ID3D11Device *dev, unsigned i) {
    ID3D11PixelShader *shader;
    DWORD size = load_bytecode(i);
    CHECK(ID3D11Device_CreatePixelShader(dev, bytecode, size, NULL, &shader));
    return shader;
}

// Frame intervals since the last reset, in tenths of a millisecond. Only a
// game with effects keeps them, and only R prints them.
static struct {
    unsigned bins[1000], frames, slow33, slow50;
    LONGLONG worst, last;
} pace;
static void pace_frame(LONGLONG now, LONGLONG frequency) {
    if (pace.last) {
        LONGLONG us = (now - pace.last) * 1000000 / frequency;
        ++pace.bins[us / 100 < 999 ? us / 100 : 999];
        ++pace.frames;
        pace.slow33 += us > 33000;
        pace.slow50 += us > 50000;
        if (us > pace.worst)
            pace.worst = us;
    }
    pace.last = now;
}
static void pace_report(void) {
    unsigned seen = 0, bin = 0;
    while (bin < 999 && (seen += pace.bins[bin]) * 100ull < pace.frames * 99ull)
        ++bin;
    char line[128];
    wsprintfA(line, "Pace frames %u p99 %u worst %u over33 %u over50 %u\n", pace.frames,
              (bin + 1) * 100, (unsigned)pace.worst, pace.slow33, pace.slow50);
    report(line);
    LONGLONG last = pace.last;
    __stosb((BYTE *)&pace, 0, sizeof pace);
    pace.last = last;
}

// The host compares these pictures between clean VMs only.
static void picture_report(unsigned picture, const RangeSurface *surface, unsigned serial) {
    const uint64_t *data = (const uint64_t *)surface->frames[range_slot(serial)];
    uint64_t hash = 0xcbf29ce484222325;
    for (unsigned i = 0; i < RangeHeight * RangeStride / sizeof *data; ++i)
        hash = (hash ^ data[i]) * 0x100000001b3, hash ^= hash >> 32;
    char line[64];
    wsprintfA(line, "Picture %u %08x%08x\n", picture, (unsigned)(hash >> 32), (unsigned)hash);
    report(line);
}

static DWORD WINAPI prepare_output(void *mapping) {
    // Fault in all the shared pages while the GPU initializes. A first
    // write fault on every page would stall the first four render ticks.
    volatile BYTE *pages = mapping;
    if (pages) {
        for (SIZE_T i = 0; i < sizeof(RangeSurface); i += 4096)
            pages[i] = 0;
    }
    // Open the Wine audio device with silent samples before the first hit.
    PlaySoundA((const char *)&sound, NULL, SND_MEMORY | SND_SYNC | SND_NODEFAULT);
    return 0;
}

void start(void) {
    char flag[2];
    bool direct =
        GetEnvironmentVariableA("VIRTAX_RANGE_SURFACE", flag, sizeof flag) == 1 && flag[0] == '1';
    RangeSurface *surface = direct ? open_surface() : NULL;
    HANDLE output = direct ? CreateThread(NULL, 0, prepare_output, surface, 0, NULL) : NULL;
    if (!output)
        prepare_output(surface);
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
    if (!h || (!direct && !RegisterRawInputDevices(&raw, 1, sizeof raw)))
        ExitProcess(2);
    SetForegroundWindow(h);
    ShowCursor(FALSE);
    ID3D11Device *dev;
    ID3D11DeviceContext *ctx;
    IDXGISwapChain *swap = NULL;
    D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Texture2D *image, *readback = NULL;
    if (direct) {
        if (width != RangeWidth || height != RangeHeight)
            ExitProcess(6);
        CHECK(D3D11CreateDevice(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, &level, 1, D3D11_SDK_VERSION,
                                &dev, NULL, &ctx));
        D3D11_TEXTURE2D_DESC desc = {.Width = width,
                                     .Height = height,
                                     .MipLevels = 1,
                                     .ArraySize = 1,
                                     .Format = DXGI_FORMAT_B8G8R8A8_UNORM,
                                     .SampleDesc = {.Count = 1},
                                     .BindFlags = D3D11_BIND_RENDER_TARGET};
        CHECK(ID3D11Device_CreateTexture2D(dev, &desc, NULL, &image));
        desc.BindFlags = 0;
        desc.Usage = D3D11_USAGE_STAGING;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        CHECK(ID3D11Device_CreateTexture2D(dev, &desc, NULL, &readback));
    } else {
        DXGI_SWAP_CHAIN_DESC desc = {
            .BufferDesc = {.Width = width, .Height = height, .Format = DXGI_FORMAT_R8G8B8A8_UNORM},
            .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
            .BufferCount = 2,
            .OutputWindow = h,
            .SampleDesc = {.Count = 1},
            .Windowed = TRUE};
        CHECK(D3D11CreateDeviceAndSwapChain(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, 0, &level, 1,
                                            D3D11_SDK_VERSION, &desc, &swap, &dev, NULL, &ctx));
        CHECK(IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D11Texture2D, (void **)&image));
    }
    ID3D11RenderTargetView *target;
    CHECK(ID3D11Device_CreateRenderTargetView(dev, (ID3D11Resource *)image, NULL, &target));
    ID3DBlob *a = compile(source, sizeof source - 1, "vert", "vs_5_0");
    ID3DBlob *b = compile(source, sizeof source - 1, "frag", "ps_5_0");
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
    // Absent for the ordinary game. Otherwise a set of variants to prepare.
    int ready = effect_mask("VIRTAX_EFFECTS"), review = effect_mask("VIRTAX_REVIEW");
    bool weather = ready >= 0;
    static ID3D11PixelShader *variants[EffectCount];
    for (unsigned i = 0; weather && i < EffectCount; ++i) {
        if (!(ready >> i & 1))
            continue;
        // Draw and read back once, so the driver has finished this pipeline.
        // The opening frame replaces the picture before anyone can see it.
        variants[i] = effect_shader(dev, i);
        ID3D11DeviceContext_PSSetShader(ctx, variants[i], NULL, 0);
        ID3D11DeviceContext_OMSetRenderTargets(ctx, 1, &target, NULL);
        ID3D11DeviceContext_Draw(ctx, 3, 0);
        if (direct) {
            D3D11_MAPPED_SUBRESOURCE pixels;
            ID3D11DeviceContext_CopyResource(ctx, (ID3D11Resource *)readback, (ID3D11Resource *)image);
            CHECK(ID3D11DeviceContext_Map(ctx, (ID3D11Resource *)readback, 0, D3D11_MAP_READ, 0,
                                          &pixels));
            ID3D11DeviceContext_Unmap(ctx, (ID3D11Resource *)readback, 0);
        }
    }
    ID3D11DeviceContext_PSSetShader(ctx, ps, NULL, 0);
    if (output) {
        if (WaitForSingleObject(output, 5000) != WAIT_OBJECT_0)
            ExitProcess(7);
        CloseHandle(output);
    }
    for (int i = 0; i < 2400; i++) {
        int v = ((i * 17) % 1024 - 512) * (2400 - i) / 150;
        sound.samples[i * 2] = v;
        sound.samples[i * 2 + 1] = v / 2;
    }
    report("Ready\n");
    LARGE_INTEGER freq, t;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t);
    LONGLONG start = t.QuadPart, next = start;
    timeBeginPeriod(1);
    // A clean, offline template run exercises both shaders and exits before
    // any player connects. Release the D3D objects so DXVK flushes its cache.
    bool prepare = GetEnvironmentVariableA("VIRTAX_PREPARE", flag, sizeof flag) == 1 && flag[0] == '1';
    for (unsigned i = 0; prepare && i < EffectCount; ++i)
        load_bytecode(i);
    // Keep the lab's timing and color strip out of the library stream.
    if (GetEnvironmentVariableA("VIRTAX_PLAYER", flag, sizeof flag) == 1 && flag[0] == '1')
        state[9] = -1;
    unsigned frames = 0;
    bool awaiting_input = direct;
    for (;;) {
        MSG msg;
        while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE))
            DispatchMessageA(&msg);
        if (closing)
            break;
        QueryPerformanceCounter(&t);
        // Align the first interactive frame to the first queued control.
        // Then stay on the 120 Hz clock even under continuous mouse motion.
        if (awaiting_input && __atomic_load_n(&surface->input.written, __ATOMIC_ACQUIRE)) {
            awaiting_input = false;
            next = t.QuadPart;
        }
        if (t.QuadPart < next) {
            Sleep(1);
            continue;
        }
        next += freq.QuadPart / 120;
        if (next < t.QuadPart)
            next = t.QuadPart;
        if (direct)
            controls(&surface->input);
        state[4] = (t.QuadPart - start) / (float)freq.QuadPart;
#ifdef FRAME_MARKERS
        if (state[9] >= 0)
            state[9] = (float)(((unsigned)state[9] + 1) & 255);
#endif
        state[6] *= .85f;
        state[7] *= .94f;
        // Draw the opening scene and each requested variant once at a fixed
        // place and time. No player machine ever does this.
        bool reviewing = direct && weather && review >= 0 && frames <= EffectCount;
        if (reviewing) {
            state[0] = 120, state[1] = -60, state[2] = 420, state[3] = 130;
            state[4] = 1, state[6] = state[7] = 0;
        }
        ID3D11DeviceContext_UpdateSubresource(ctx, (ID3D11Resource *)buf, 0, NULL, state, 0, 0);
        unsigned active = 0, met = 0;
        LONGLONG before = 0, created = 0;
        if (weather) {
            for (unsigned i = 0; i < EffectCount; ++i)
                if (state[8] >= effects[i].from && state[8] <= effects[i].until)
                    active = i + 1;
            if (reviewing)
                active = frames && review >> (frames - 1) & 1 ? frames : 0;
            if (active && !variants[active - 1]) {
                QueryPerformanceCounter(&t);
                before = t.QuadPart;
                variants[active - 1] = effect_shader(dev, active - 1);
                QueryPerformanceCounter(&t);
                created = t.QuadPart;
                met = active;
            }
            ID3D11DeviceContext_PSSetShader(ctx, active ? variants[active - 1] : ps, NULL, 0);
        }
        ID3D11DeviceContext_OMSetRenderTargets(ctx, 1, &target, NULL);
        ID3D11DeviceContext_Draw(ctx, 3, 0);
        ++frames;
        if (direct)
            publish(ctx, image, readback, surface, frames);
        else
            CHECK(IDXGISwapChain_Present(swap, 0, 0));
        if (weather) {
            static bool reset;
            QueryPerformanceCounter(&t);
            if (met) {
                // The readback above waited for this first draw to finish.
                char line[96];
                wsprintfA(line, "Found effect %u create %u draw %u\n", met,
                          (unsigned)((created - before) * 1000000 / freq.QuadPart),
                          (unsigned)((t.QuadPart - created) * 1000000 / freq.QuadPart));
                report(line);
            }
            if (reviewing) {
                picture_report(active, surface, frames);
                if (frames > EffectCount)
                    state[0] = state[1] = state[2] = state[3] = 0;
            }
            pace_frame(t.QuadPart, freq.QuadPart);
            if (restarted && !reset)
                pace_report();
            reset = restarted;
            restarted = false;
        }
        if (prepare && frames == 30)
            break;
    }
    ID3D11DeviceContext_ClearState(ctx);
    ID3D11DeviceContext_Flush(ctx);
    ID3D11Buffer_Release(buf);
    for (unsigned i = 0; i < EffectCount; ++i)
        if (variants[i])
            ID3D11PixelShader_Release(variants[i]);
    ID3D11PixelShader_Release(ps);
    ID3D11VertexShader_Release(vs);
    ID3D10Blob_Release(a);
    ID3D10Blob_Release(b);
    ID3D11RenderTargetView_Release(target);
    ID3D11Texture2D_Release(image);
    if (direct) {
        ID3D11Texture2D_Release(readback);
        UnmapViewOfFile(surface);
    } else {
        IDXGISwapChain_Release(swap);
    }
    ID3D11DeviceContext_Release(ctx);
    ID3D11Device_Release(dev);
    if (prepare)
        report("Finished shader pass\n");
    ExitProcess(0);
}
