// Run the vertical sync driver against a pretend Mesa and a pretend clock.
#define _GNU_SOURCE
#define VK_NO_PROTOTYPES
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <vulkan/vk_icd.h>
#include <vulkan/vulkan_core.h>

#ifdef MESA
#define EXPORT __attribute__((visibility("default")))
static VkResult VKAPI_CALL extensions(VkPhysicalDevice device, const char *layer, uint32_t *count,
                                      VkExtensionProperties *out) {
    static const char *names[] = {"VK_KHR_swapchain", "VK_KHR_present_wait", "VK_KHR_present_id",
                                  "VK_KHR_present_wait2"};
    for (uint32_t i = 0; out && i < *count && i < 4; ++i)
        strcpy(out[i].extensionName, names[i]);
    *count = 4;
    return VK_SUCCESS;
}
static VkResult VKAPI_CALL create(VkDevice device, const VkSwapchainCreateInfoKHR *info,
                                  const VkAllocationCallbacks *allocator, VkSwapchainKHR *out) {
    static uintptr_t next;
    *out = (VkSwapchainKHR)++next;
    return VK_SUCCESS;
}
static void VKAPI_CALL destroy(VkDevice device, VkSwapchainKHR chain, const VkAllocationCallbacks *a) {}
static VkResult VKAPI_CALL present(VkQueue queue, const VkPresentInfoKHR *info) {
    return VK_SUBOPTIMAL_KHR;
}
static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char *name) {
    if (!strcmp(name, "vkCreateSwapchainKHR"))
        return (PFN_vkVoidFunction)create;
    if (!strcmp(name, "vkDestroySwapchainKHR"))
        return (PFN_vkVoidFunction)destroy;
    if (!strcmp(name, "vkQueuePresentKHR"))
        return (PFN_vkVoidFunction)present;
    return NULL;
}
EXPORT VkResult VKAPI_CALL vk_icdNegotiateLoaderICDInterfaceVersion(uint32_t *version) {
    return VK_SUCCESS;
}
EXPORT PFN_vkVoidFunction VKAPI_CALL vk_icdGetPhysicalDeviceProcAddr(VkInstance instance,
                                                                     const char *name) {
    return NULL;
}
EXPORT PFN_vkVoidFunction VKAPI_CALL vk_icdGetInstanceProcAddr(VkInstance instance, const char *name) {
    if (!strcmp(name, "vkGetDeviceProcAddr"))
        return (PFN_vkVoidFunction)device_proc;
    if (!strcmp(name, "vkEnumerateDeviceExtensionProperties"))
        return (PFN_vkVoidFunction)extensions;
    return NULL;
}
#else
extern VkResult VKAPI_CALL vk_icdNegotiateLoaderICDInterfaceVersion(uint32_t *version);
extern PFN_vkVoidFunction VKAPI_CALL vk_icdGetInstanceProcAddr(VkInstance instance, const char *name);
static int64_t now = 1000000000;

// The driver finds these before the ones in libc.
int clock_gettime(clockid_t clock, struct timespec *time) {
    *time = (struct timespec){now / 1000000000, now % 1000000000};
    return 0;
}
int clock_nanosleep(clockid_t clock, int flags, const struct timespec *time, struct timespec *left) {
    int64_t until = time->tv_sec * 1000000000ll + time->tv_nsec;
    if (until > now)
        now = until;
    return 0;
}

static PFN_vkQueuePresentKHR present;
static int64_t ms(int64_t value) { return value * 1000000; }

// Milliseconds for a number of frames that each need some work.
static int64_t play(VkSwapchainKHR chain, int frames, int work, const void *next) {
    VkPresentInfoKHR info = {VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .pNext = next, .swapchainCount = 1,
                             .pSwapchains = &chain};
    int64_t start = now;
    for (int i = 0; i < frames; ++i) {
        now += ms(work);
        assert(present(NULL, &info) == VK_SUBOPTIMAL_KHR);
    }
    return (now - start) / 1000000;
}

int main(void) {
    uint32_t version = 5;
    assert(vk_icdNegotiateLoaderICDInterfaceVersion(&version) == VK_SUCCESS);
    PFN_vkEnumerateDeviceExtensionProperties list =
        (void *)vk_icdGetInstanceProcAddr(NULL, "vkEnumerateDeviceExtensionProperties");
    VkExtensionProperties names[4];
    uint32_t count = 0;
    assert(list(NULL, NULL, &count, NULL) == VK_SUCCESS && count == 2);
    assert(list(NULL, NULL, &count, names) == VK_SUCCESS && count == 2);
    assert(!strcmp(names[0].extensionName, "VK_KHR_swapchain"));
    assert(!strcmp(names[1].extensionName, "VK_KHR_present_id"));
    count = 1;
    assert(list(NULL, NULL, &count, names) == VK_INCOMPLETE && count == 1);

    PFN_vkGetDeviceProcAddr device = (void *)vk_icdGetInstanceProcAddr(NULL, "vkGetDeviceProcAddr");
    PFN_vkCreateSwapchainKHR create = (void *)device(NULL, "vkCreateSwapchainKHR");
    PFN_vkDestroySwapchainKHR destroy = (void *)device(NULL, "vkDestroySwapchainKHR");
    present = (void *)device(NULL, "vkQueuePresentKHR");
    assert(!device(NULL, "vkWaitForPresentKHR"));

    VkSwapchainKHR fifo, fast;
    VkSwapchainCreateInfoKHR info = {.presentMode = VK_PRESENT_MODE_FIFO_KHR};
    assert(create(NULL, &info, NULL, &fifo) == VK_SUCCESS);
    info.presentMode = VK_PRESENT_MODE_IMMEDIATE_KHR;
    assert(create(NULL, &info, NULL, &fast) == VK_SUCCESS);

    // Sixty frames take a second, whether a frame needs 0, 5 or 15 ms.
    play(fifo, 1, 0, NULL);
    assert(play(fifo, 60, 0, NULL) == 999);
    assert(play(fifo, 60, 5, NULL) == 999);
    assert(play(fifo, 60, 15, NULL) == 999);
    // A game that needs longer runs as fast as it can.
    assert(play(fifo, 60, 30, NULL) == 1800);
    // The frames after a long stall do not rush.
    play(fifo, 1, 500, NULL);
    assert(play(fifo, 60, 1, NULL) == 999);
    // One frame that is 3 ms late does not cost the next one its slot.
    play(fifo, 1, 20, NULL);
    assert(play(fifo, 1, 1, NULL) == 13);

    assert(play(fast, 60, 5, NULL) == 300);
    // Direct3D switches one swapchain between both modes.
    VkPresentModeKHR mode = VK_PRESENT_MODE_FIFO_KHR;
    VkSwapchainPresentModeInfoEXT change = {VK_STRUCTURE_TYPE_SWAPCHAIN_PRESENT_MODE_INFO_EXT, NULL, 1,
                                            &mode};
    play(fast, 1, 0, &change);
    assert(play(fast, 60, 5, NULL) == 999);
    mode = VK_PRESENT_MODE_IMMEDIATE_KHR;
    assert(play(fast, 60, 5, &change) == 300);
    destroy(NULL, fifo, NULL);

    // More windows than the driver tracks still present, without a wait.
    info.presentMode = VK_PRESENT_MODE_FIFO_KHR;
    for (int i = 0; i < 70; ++i)
        assert(create(NULL, &info, NULL, &fifo) == VK_SUCCESS);
    assert(play(fifo, 60, 5, NULL) == 300);
    return 0;
}
#endif
