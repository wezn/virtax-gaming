// Vertical sync for games on a display without one.
//
// Xvfb has no DRI3, so Mesa copies every finished picture to the window in
// software. That path has two gaps. It never reports a present as complete,
// so vkWaitForPresentKHR waits forever, and it lets a FIFO swapchain run as
// fast as the game can draw. This driver sits between the Vulkan loader and
// Mesa. It hides the wait and holds each FIFO present for one refresh.
#define _GNU_SOURCE
#define VK_NO_PROTOTYPES
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vk_icd.h>
#include <vulkan/vulkan_core.h>

#define EXPORT __attribute__((visibility("default")))
enum { Chains = 64 };

typedef struct {
    VkSwapchainKHR handle;
    bool fifo;
    int64_t due; // When the next present may finish. Zero before the first.
} Chain;

static Chain chains[Chains];
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static int64_t period = 1000000000 / 60;

static PFN_vk_icdNegotiateLoaderICDInterfaceVersion negotiate;
static PFN_vk_icdGetInstanceProcAddr instance_proc;
static PFN_vk_icdGetPhysicalDeviceProcAddr physical_proc;
// Mesa's device functions are the same for every device of this one driver.
static PFN_vkGetDeviceProcAddr device_proc;
static PFN_vkEnumerateDeviceExtensionProperties enumerate;
static PFN_vkCreateSwapchainKHR create;
static PFN_vkDestroySwapchainKHR destroy;
static PFN_vkQueuePresentKHR queue_present;

static void init(void) {
    const char *rate = getenv("VIRTAX_REFRESH_HZ");
    int hz = rate ? atoi(rate) : 0;
    if (hz >= 24 && hz <= 480)
        period = 1000000000 / hz;
    void *mesa = dlopen("libvulkan_virtio.so", RTLD_NOW | RTLD_LOCAL);
    if (!mesa)
        return;
    negotiate = (void *)dlsym(mesa, "vk_icdNegotiateLoaderICDInterfaceVersion");
    instance_proc = (void *)dlsym(mesa, "vk_icdGetInstanceProcAddr");
    physical_proc = (void *)dlsym(mesa, "vk_icdGetPhysicalDeviceProcAddr");
}

static bool is_fifo(VkPresentModeKHR mode) {
    return mode == VK_PRESENT_MODE_FIFO_KHR || mode == VK_PRESENT_MODE_FIFO_RELAXED_KHR;
}

// Call with the lock held.
static Chain *find(VkSwapchainKHR handle) {
    for (int i = 0; i < Chains; ++i)
        if (chains[i].handle == handle)
            return &chains[i];
    return NULL;
}

static VKAPI_ATTR VkResult VKAPI_CALL extensions(VkPhysicalDevice device, const char *layer,
                                                 uint32_t *count, VkExtensionProperties *out) {
    uint32_t total = 0, kept = 0;
    VkResult result = enumerate(device, layer, &total, NULL);
    if (result != VK_SUCCESS)
        return result;
    VkExtensionProperties *all = calloc(total ? total : 1, sizeof *all);
    if (!all)
        return VK_ERROR_OUT_OF_HOST_MEMORY;
    result = enumerate(device, layer, &total, all);
    for (uint32_t i = 0; result == VK_SUCCESS && i < total; ++i) {
        if (!strcmp(all[i].extensionName, VK_KHR_PRESENT_WAIT_EXTENSION_NAME) ||
            !strcmp(all[i].extensionName, "VK_KHR_present_wait2"))
            continue;
        if (out && kept == *count) {
            result = VK_INCOMPLETE;
            break;
        }
        if (out)
            out[kept] = all[i];
        ++kept;
    }
    free(all);
    if (result >= 0)
        *count = kept;
    return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL create_chain(VkDevice device,
                                                   const VkSwapchainCreateInfoKHR *info,
                                                   const VkAllocationCallbacks *allocator,
                                                   VkSwapchainKHR *out) {
    VkResult result = create(device, info, allocator, out);
    if (result != VK_SUCCESS)
        return result;
    pthread_mutex_lock(&lock);
    // A resized window keeps its rhythm. Without a free slot, do not pace.
    Chain *old = info->oldSwapchain ? find(info->oldSwapchain) : NULL, *chain = find(VK_NULL_HANDLE);
    if (chain)
        *chain = (Chain){*out, is_fifo(info->presentMode), old ? old->due : 0};
    pthread_mutex_unlock(&lock);
    return result;
}

static VKAPI_ATTR void VKAPI_CALL destroy_chain(VkDevice device, VkSwapchainKHR handle,
                                                const VkAllocationCallbacks *allocator) {
    pthread_mutex_lock(&lock);
    Chain *chain = handle ? find(handle) : NULL;
    if (chain)
        *chain = (Chain){0};
    pthread_mutex_unlock(&lock);
    destroy(device, handle, allocator);
}

static VKAPI_ATTR VkResult VKAPI_CALL present(VkQueue queue, const VkPresentInfoKHR *info) {
    // The picture goes out at once. Only the game's next one has to wait, so
    // a fast game reads its input just before it draws.
    VkResult result = queue_present(queue, info);
    const VkSwapchainPresentModeInfoEXT *modes = NULL;
    for (const VkBaseInStructure *next = info->pNext; next; next = next->pNext)
        if (next->sType == VK_STRUCTURE_TYPE_SWAPCHAIN_PRESENT_MODE_INFO_EXT)
            modes = (const void *)next;
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    int64_t now = time.tv_sec * 1000000000ll + time.tv_nsec, until = 0;
    pthread_mutex_lock(&lock);
    for (uint32_t i = 0; i < info->swapchainCount; ++i) {
        Chain *chain = find(info->pSwapchains[i]);
        if (!chain)
            continue;
        if (modes && i < modes->swapchainCount)
            chain->fifo = is_fifo(modes->pPresentModes[i]);
        if (!chain->fifo) {
            chain->due = 0;
            continue;
        }
        // Make up for a little lateness, but never race after a long stall.
        chain->due += period;
        if (now - chain->due > period / 2)
            chain->due = now;
        if (chain->due > until)
            until = chain->due;
    }
    pthread_mutex_unlock(&lock);
    if (until > now) {
        time = (struct timespec){until / 1000000000, until % 1000000000};
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &time, NULL) == EINTR)
            ;
    }
    return result;
}

static PFN_vkVoidFunction hook(const char *name, PFN_vkVoidFunction real);

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL device_address(VkDevice device, const char *name) {
    return hook(name, device_proc(device, name));
}

// Remember Mesa's function and return ours, if we have one.
static PFN_vkVoidFunction hook(const char *name, PFN_vkVoidFunction real) {
    const struct {
        const char *name;
        void *ours, *theirs;
    } hooks[] = {
        {"vkGetDeviceProcAddr", device_address, &device_proc},
        {"vkEnumerateDeviceExtensionProperties", extensions, &enumerate},
        {"vkCreateSwapchainKHR", create_chain, &create},
        {"vkDestroySwapchainKHR", destroy_chain, &destroy},
        {"vkQueuePresentKHR", present, &queue_present},
    };
    for (unsigned i = 0; real && i < sizeof hooks / sizeof *hooks; ++i)
        if (!strcmp(name, hooks[i].name)) {
            __atomic_store_n((void **)hooks[i].theirs, (void *)real, __ATOMIC_RELEASE);
            return (PFN_vkVoidFunction)hooks[i].ours;
        }
    return real;
}

EXPORT VKAPI_ATTR VkResult VKAPI_CALL vk_icdNegotiateLoaderICDInterfaceVersion(uint32_t *version) {
    pthread_once(&once, init);
    return negotiate ? negotiate(version) : VK_ERROR_INCOMPATIBLE_DRIVER;
}

EXPORT VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vk_icdGetInstanceProcAddr(VkInstance instance,
                                                                          const char *name) {
    pthread_once(&once, init);
    return instance_proc ? hook(name, instance_proc(instance, name)) : NULL;
}

EXPORT VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vk_icdGetPhysicalDeviceProcAddr(VkInstance instance,
                                                                                const char *name) {
    pthread_once(&once, init);
    return physical_proc ? hook(name, physical_proc(instance, name)) : NULL;
}
