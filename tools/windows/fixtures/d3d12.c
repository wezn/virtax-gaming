// Direct3D 12 capability probe. One queue, one list and a fence per frame.
#define WIDL_C_INLINE_WRAPPERS
#include "course.h"
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>

static ID3D12Device *device;
static ID3D12CommandQueue *queue;
static ID3D12CommandAllocator *allocator;
static ID3D12GraphicsCommandList *list;
static ID3D12RootSignature *root;
static ID3D12PipelineState *pipeline;
static ID3D12Resource *images[2];
static D3D12_CPU_DESCRIPTOR_HANDLE views[2];
static ID3D12Fence *fence;
static IDXGISwapChain3 *swap;
static HANDLE done;
static UINT64 value;
static UINT current;

static const char source[] = "cbuffer Data:register(b0){float4 area;float4 color;};"
                             "float4 vert(uint id:SV_VertexID):SV_POSITION{"
                             "float2 p=area.xy+float2(id&1,id>>1)*area.zw;"
                             "return float4(p*float2(2.0/1920,-2.0/1080)+float2(-1,1),0,1);}"
                             "float4 frag(float4 p:SV_POSITION):SV_TARGET{return color;}";

static D3D12_SHADER_BYTECODE compile(const char *entry, const char *profile) {
    ID3DBlob *out, *errors = NULL;
    CHECK("shader",
          D3DCompile(source, sizeof source - 1, NULL, NULL, NULL, entry, profile, 0, 0, &out, &errors));
    return (D3D12_SHADER_BYTECODE){ID3D10Blob_GetBufferPointer(out), ID3D10Blob_GetBufferSize(out)};
}

static void open(HWND window) {
    CHECK("device",
          D3D12CreateDevice(NULL, D3D_FEATURE_LEVEL_11_0, &IID_ID3D12Device, (void **)&device));
    D3D12_COMMAND_QUEUE_DESC direct = {.Type = D3D12_COMMAND_LIST_TYPE_DIRECT};
    CHECK("device",
          ID3D12Device_CreateCommandQueue(device, &direct, &IID_ID3D12CommandQueue, (void **)&queue));
    IDXGIFactory4 *factory;
    CHECK("device", CreateDXGIFactory1(&IID_IDXGIFactory4, (void **)&factory));
    DXGI_SWAP_CHAIN_DESC1 desc = {.Width = Width,
                                  .Height = Height,
                                  .Format = DXGI_FORMAT_R8G8B8A8_UNORM,
                                  .SampleDesc = {.Count = 1},
                                  .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT,
                                  .BufferCount = 2,
                                  .SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD};
    IDXGISwapChain1 *chain;
    CHECK("device", IDXGIFactory4_CreateSwapChainForHwnd(factory, (IUnknown *)queue, window, &desc,
                                                         NULL, NULL, &chain));
    CHECK("device", IDXGISwapChain1_QueryInterface(chain, &IID_IDXGISwapChain3, (void **)&swap));
    D3D12_DESCRIPTOR_HEAP_DESC space = {.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV, .NumDescriptors = 2};
    ID3D12DescriptorHeap *heap;
    CHECK("device",
          ID3D12Device_CreateDescriptorHeap(device, &space, &IID_ID3D12DescriptorHeap, (void **)&heap));
    D3D12_CPU_DESCRIPTOR_HANDLE first = ID3D12DescriptorHeap_GetCPUDescriptorHandleForHeapStart(heap);
    for (int i = 0; i < 2; ++i) {
        views[i].ptr =
            first.ptr + i * ID3D12Device_GetDescriptorHandleIncrementSize(device, space.Type);
        CHECK("device", IDXGISwapChain3_GetBuffer(swap, i, &IID_ID3D12Resource, (void **)&images[i]));
        ID3D12Device_CreateRenderTargetView(device, images[i], NULL, views[i]);
    }
    D3D12_ROOT_PARAMETER data = {.ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS,
                                 .Constants = {.Num32BitValues = 8}};
    D3D12_ROOT_SIGNATURE_DESC signature = {.NumParameters = 1, .pParameters = &data};
    ID3DBlob *blob, *errors = NULL;
    CHECK("shader",
          D3D12SerializeRootSignature(&signature, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &errors));
    CHECK("shader", ID3D12Device_CreateRootSignature(device, 0, ID3D10Blob_GetBufferPointer(blob),
                                                     ID3D10Blob_GetBufferSize(blob),
                                                     &IID_ID3D12RootSignature, (void **)&root));
    D3D12_GRAPHICS_PIPELINE_STATE_DESC state = {
        .pRootSignature = root,
        .VS = compile("vert", "vs_5_0"),
        .PS = compile("frag", "ps_5_0"),
        .BlendState = {.RenderTarget = {{.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL}}},
        .SampleMask = ~0u,
        .RasterizerState = {.FillMode = D3D12_FILL_MODE_SOLID, .CullMode = D3D12_CULL_MODE_NONE},
        .PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE,
        .NumRenderTargets = 1,
        .RTVFormats = {DXGI_FORMAT_R8G8B8A8_UNORM},
        .SampleDesc = {.Count = 1}};
    CHECK("shader", ID3D12Device_CreateGraphicsPipelineState(device, &state, &IID_ID3D12PipelineState,
                                                             (void **)&pipeline));
    CHECK("device", ID3D12Device_CreateCommandAllocator(
                        device, direct.Type, &IID_ID3D12CommandAllocator, (void **)&allocator));
    CHECK("device", ID3D12Device_CreateCommandList(device, 0, direct.Type, allocator, pipeline,
                                                   &IID_ID3D12GraphicsCommandList, (void **)&list));
    CHECK("device", ID3D12GraphicsCommandList_Close(list));
    CHECK("device", ID3D12Device_CreateFence(device, 0, 0, &IID_ID3D12Fence, (void **)&fence));
    done = CreateEventA(NULL, FALSE, FALSE, NULL);
}

static void turn(D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER barrier = {
        .Transition = {.pResource = images[current], .StateBefore = from, .StateAfter = to}};
    ID3D12GraphicsCommandList_ResourceBarrier(list, 1, &barrier);
}

static void begin(float r, float g, float b) {
    float color[] = {r, g, b, 1};
    D3D12_VIEWPORT view = {0, 0, Width, Height, 0, 1};
    D3D12_RECT scissor = {0, 0, Width, Height};
    current = IDXGISwapChain3_GetCurrentBackBufferIndex(swap);
    CHECK("frame", ID3D12CommandAllocator_Reset(allocator));
    CHECK("frame", ID3D12GraphicsCommandList_Reset(list, allocator, pipeline));
    turn(D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET);
    ID3D12GraphicsCommandList_ClearRenderTargetView(list, views[current], color, 0, NULL);
    ID3D12GraphicsCommandList_OMSetRenderTargets(list, 1, &views[current], FALSE, NULL);
    ID3D12GraphicsCommandList_SetGraphicsRootSignature(list, root);
    ID3D12GraphicsCommandList_RSSetViewports(list, 1, &view);
    ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &scissor);
    ID3D12GraphicsCommandList_IASetPrimitiveTopology(list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
}

static void fill(int x, int y, int w, int h, float r, float g, float b) {
    float data[8] = {x, y, w, h, r, g, b, 1};
    ID3D12GraphicsCommandList_SetGraphicsRoot32BitConstants(list, 0, 8, data, 0);
    ID3D12GraphicsCommandList_DrawInstanced(list, 4, 1, 0, 0);
}

static void patch(int x, int y, int w, int h) { fill(x, y, w, h, .2f, .6f, 1); }

static void drain(void) {
    CHECK("frame", ID3D12CommandQueue_Signal(queue, fence, ++value));
    CHECK("frame", ID3D12Fence_SetEventOnCompletion(fence, value, done));
    if (WaitForSingleObject(done, 5000) != WAIT_OBJECT_0)
        fail(30, "frame", "GPU fence timed out", 0);
}

static void present(void) {
    turn(D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_PRESENT);
    CHECK("frame", ID3D12GraphicsCommandList_Close(list));
    ID3D12CommandQueue_ExecuteCommandLists(queue, 1, (ID3D12CommandList **)&list);
    CHECK("frame", IDXGISwapChain3_Present(swap, Vsync, 0));
    drain();
}

static void finish(void) { drain(); }

const Backend backend = {"Direct3D 12", open, begin, fill, patch, present, finish};
