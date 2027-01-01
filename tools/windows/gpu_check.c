// Check this VM's GPU in a few milliseconds, before a Windows game starts.
// The builder has already tested Direct3D in the same template. A new VM only
// needs to show that its own Vulkan device runs commands and returns memory.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

enum { Bytes = 4 << 20 };

#define CHECK(call)                                                                                    \
    do {                                                                                               \
        VkResult result_ = (call);                                                                     \
        if (result_ != VK_SUCCESS) {                                                                   \
            fprintf(stderr, "GPU check failed: %s (%d)\n", #call, result_);                            \
            return 1;                                                                                  \
        }                                                                                              \
    } while (0)

static VkPhysicalDeviceMemoryProperties heaps;

static VkResult buffer(VkDevice device, VkBufferUsageFlags usage, VkMemoryPropertyFlags wanted,
                       VkBuffer *out, VkDeviceMemory *memory) {
    VkBufferCreateInfo info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = Bytes, .usage = usage};
    VkResult result = vkCreateBuffer(device, &info, NULL, out);
    if (result != VK_SUCCESS)
        return result;
    VkMemoryRequirements needs;
    vkGetBufferMemoryRequirements(device, *out, &needs);
    VkMemoryAllocateInfo allocate = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                                     .allocationSize = needs.size};
    for (uint32_t i = 0; i < heaps.memoryTypeCount; ++i) {
        if (!(needs.memoryTypeBits >> i & 1) || (heaps.memoryTypes[i].propertyFlags & wanted) != wanted)
            continue;
        allocate.memoryTypeIndex = i;
        result = vkAllocateMemory(device, &allocate, NULL, memory);
        return result == VK_SUCCESS ? vkBindBufferMemory(device, *out, *memory, 0) : result;
    }
    return VK_ERROR_FEATURE_NOT_PRESENT;
}

int main(void) {
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .apiVersion = VK_API_VERSION_1_1};
    VkInstanceCreateInfo create = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
                                   .pApplicationInfo = &app};
    VkInstance instance;
    CHECK(vkCreateInstance(&create, NULL, &instance));
    VkPhysicalDevice gpu;
    uint32_t count = 1;
    VkResult found = vkEnumeratePhysicalDevices(instance, &count, &gpu);
    if ((found != VK_SUCCESS && found != VK_INCOMPLETE) || !count) {
        fprintf(stderr, "GPU check failed: no Vulkan device\n");
        return 1;
    }
    VkPhysicalDeviceProperties about;
    vkGetPhysicalDeviceProperties(gpu, &about);
    printf("Found device: %s\n", about.deviceName);
    vkGetPhysicalDeviceMemoryProperties(gpu, &heaps);

    // The first queue family of this driver draws, computes and copies.
    float priority = 1;
    VkDeviceQueueCreateInfo queues = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                      .queueCount = 1,
                                      .pQueuePriorities = &priority};
    VkDeviceCreateInfo open = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                               .queueCreateInfoCount = 1,
                               .pQueueCreateInfos = &queues};
    VkDevice device;
    CHECK(vkCreateDevice(gpu, &open, NULL, &device));
    VkQueue queue;
    vkGetDeviceQueue(device, 0, 0, &queue);
    VkBuffer local, host;
    VkDeviceMemory fast, shared;
    CHECK(buffer(device, VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT,
                 VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, &local, &fast));
    CHECK(buffer(device, VK_BUFFER_USAGE_TRANSFER_DST_BIT,
                 VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, &host,
                 &shared));
    uint32_t *words;
    CHECK(vkMapMemory(device, shared, 0, Bytes, 0, (void **)&words));
    memset(words, 0, Bytes);

    VkCommandPoolCreateInfo pools = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(device, &pools, NULL, &pool));
    VkCommandBufferAllocateInfo lists = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                         .commandPool = pool,
                                         .commandBufferCount = 1};
    VkCommandBuffer list;
    CHECK(vkAllocateCommandBuffers(device, &lists, &list));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CHECK(vkBeginCommandBuffer(list, &begin));
    const uint32_t pattern = 0x56727478;
    vkCmdFillBuffer(list, local, 0, Bytes, pattern);
    VkMemoryBarrier written = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
                               .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                               .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT};
    vkCmdPipelineBarrier(list, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 1,
                         &written, 0, NULL, 0, NULL);
    vkCmdCopyBuffer(list, local, host, 1, &(VkBufferCopy){.size = Bytes});
    written.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
    vkCmdPipelineBarrier(list, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1,
                         &written, 0, NULL, 0, NULL);
    CHECK(vkEndCommandBuffer(list));
    VkFence fence;
    CHECK(vkCreateFence(device, &(VkFenceCreateInfo){.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO},
                        NULL, &fence));
    VkSubmitInfo submit = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &list};
    CHECK(vkQueueSubmit(queue, 1, &submit, fence));
    CHECK(vkWaitForFences(device, 1, &fence, VK_TRUE, 5000000000));
    for (uint32_t i = 0; i < Bytes / sizeof *words; ++i)
        if (words[i] != pattern) {
            fprintf(stderr, "GPU check failed: wrong memory at %u\n", i);
            return 1;
        }
    puts("GPU memory and commands verified");
    return 0;
}
