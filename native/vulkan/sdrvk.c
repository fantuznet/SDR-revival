/*
 * libsdrdsp-vk: Vulkan compute for sdrdsp (fast-convolution channelizer and
 * power spectra). Plain Vulkan 1.0 and four small SPIR-V kernels, so it runs
 * on old GPUs (a GTX 750 with NVIDIA's driver), Intel/AMD through Mesa, the
 * Raspberry Pi 4 (v3dv) and, for tests, lavapipe on the CPU.
 *
 * Python loads it with ctypes (sdrdsp/accel/vulkan.py). Every call returns an
 * error code or NULL and leaves a message for sdrvk_last_error(); waits have
 * deadlines, and after a timeout or device loss the context refuses further
 * work so the caller falls back to the CPU.
 *
 * SPDX-License-Identifier: MIT
 */
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <vulkan/vulkan.h>

#include "shaders.h"

/* ABI 2: sdrvk_list and sdrvk_info also give the PCI vendor and device ids
 * and the device-local memory (VRAM) size. */
#define SDRVK_ABI 2
#define LOCAL 64u
#define NSETS 8

enum { K_LOAD, K_FFT, K_GATHER, K_POWER, K_COUNT };

typedef struct {
    uint32_t n, log2n, ns, count, src_off, dst_off, aux_off, ntab;
    int32_t sign;
    uint32_t k, m, hop, frames, flags, pad0, pad1;
} Push;

typedef struct {
    VkBuffer buf;
    VkDeviceMemory mem;
    VkDeviceSize size;
    void *map;
} Buf;

typedef struct sdrvk {
    VkInstance inst;
    VkPhysicalDevice phys;
    VkDevice dev;
    VkQueue queue;
    uint32_t qfam;
    VkPhysicalDeviceMemoryProperties mem;
    VkPhysicalDeviceProperties props;
    VkCommandPool pool;
    VkDescriptorSetLayout dsl;
    VkPipelineLayout layout;
    VkShaderModule mod[K_COUNT];
    VkPipeline pipe[K_COUNT];
    int broken;
} sdrvk;

typedef struct sdrvk_plan {
    sdrvk *vk;
    int kind; /* 0 channelizer, 1 spectrum */
    uint32_t n, log2n, nblocks, hop, nchan, rows, frames;
    size_t in_items, out_bytes;
    Buf bufs[9];
    int nbufs;
    VkDescriptorPool dpool;
    VkDescriptorSet sets[NSETS];
    int nsets;
    VkCommandBuffer cmd;
    VkFence fence;
    Buf *in, *out;
} sdrvk_plan;

static char last_error[512];

static void fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(last_error, sizeof last_error, fmt, ap);
    va_end(ap);
}

#define CHECK(call, what)                                    \
    do {                                                     \
        VkResult r_ = (call);                                \
        if (r_ != VK_SUCCESS) {                              \
            fail("%s failed (VkResult %d)", what, (int)r_);  \
            goto bad;                                        \
        }                                                    \
    } while (0)

int sdrvk_abi(void) { return SDRVK_ABI; }
const char *sdrvk_last_error(void) { return last_error; }

static const char *type_name(VkPhysicalDeviceType t) {
    switch (t) {
    case VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU: return "discrete";
    case VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU: return "integrated";
    case VK_PHYSICAL_DEVICE_TYPE_VIRTUAL_GPU: return "virtual";
    case VK_PHYSICAL_DEVICE_TYPE_CPU: return "cpu";
    default: return "other";
    }
}

static VkInstance make_instance(void) {
    VkApplicationInfo app = {VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.pApplicationName = "sdrdsp";
    app.apiVersion = VK_API_VERSION_1_0;
    VkInstanceCreateInfo ci = {VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ci.pApplicationInfo = &app;
    VkInstance inst = VK_NULL_HANDLE;
    VkResult r = vkCreateInstance(&ci, NULL, &inst);
    if (r != VK_SUCCESS) {
        fail("no Vulkan driver (vkCreateInstance: %d); install mesa-vulkan-drivers or your GPU's driver", (int)r);
        return VK_NULL_HANDLE;
    }
    return inst;
}

static int compute_family(VkPhysicalDevice pd, uint32_t *fam) {
    uint32_t n = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &n, NULL);
    VkQueueFamilyProperties q[32];
    if (n > 32) n = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &n, q);
    for (uint32_t i = 0; i < n; i++)
        if (q[i].queueFlags & VK_QUEUE_COMPUTE_BIT) {
            *fam = i;
            return 1;
        }
    return 0;
}

/* Bytes in the largest device-local heap: the card's VRAM on a discrete GPU,
 * the share of system RAM the driver offers on an integrated one. */
static unsigned long long vram_bytes(VkPhysicalDevice pd) {
    VkPhysicalDeviceMemoryProperties m;
    vkGetPhysicalDeviceMemoryProperties(pd, &m);
    unsigned long long best = 0;
    for (uint32_t i = 0; i < m.memoryHeapCount; i++)
        if ((m.memoryHeaps[i].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT) && m.memoryHeaps[i].size > best)
            best = m.memoryHeaps[i].size;
    return best;
}

/* One line per device: index, type, name, API version, driver version,
 * compute or no-compute, PCI vendor id, PCI device id (hex), VRAM bytes. */
int sdrvk_list(char *out, int len) {
    if (len > 0) out[0] = 0;
    VkInstance inst = make_instance();
    if (!inst) return -1;
    uint32_t n = 0;
    vkEnumeratePhysicalDevices(inst, &n, NULL);
    VkPhysicalDevice pd[16];
    if (n > 16) n = 16;
    vkEnumeratePhysicalDevices(inst, &n, pd);
    int used = 0;
    for (uint32_t i = 0; i < n; i++) {
        VkPhysicalDeviceProperties p;
        vkGetPhysicalDeviceProperties(pd[i], &p);
        uint32_t fam;
        int w = snprintf(out + used, len > used ? (size_t)(len - used) : 0,
                         "%u\t%s\t%s\t%u.%u.%u\t%u\t%s\t%04x\t%04x\t%llu\n", i, type_name(p.deviceType),
                         p.deviceName, VK_VERSION_MAJOR(p.apiVersion), VK_VERSION_MINOR(p.apiVersion),
                         VK_VERSION_PATCH(p.apiVersion), p.driverVersion,
                         compute_family(pd[i], &fam) ? "compute" : "no-compute", p.vendorID, p.deviceID,
                         vram_bytes(pd[i]));
        if (w > 0) used += w;
    }
    vkDestroyInstance(inst, NULL);
    return (int)n;
}

static int rank(VkPhysicalDeviceType t, int allow_software) {
    switch (t) {
    case VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU: return 4;
    case VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU: return 3;
    case VK_PHYSICAL_DEVICE_TYPE_VIRTUAL_GPU: return 2;
    case VK_PHYSICAL_DEVICE_TYPE_CPU: return allow_software ? 1 : 0;
    default: return 0;
    }
}

static VkShaderModule module(VkDevice dev, const uint32_t *code, size_t bytes) {
    VkShaderModuleCreateInfo ci = {VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    ci.codeSize = bytes;
    ci.pCode = code;
    VkShaderModule m = VK_NULL_HANDLE;
    if (vkCreateShaderModule(dev, &ci, NULL, &m) != VK_SUCCESS) return VK_NULL_HANDLE;
    return m;
}

void sdrvk_close(sdrvk *vk);

/* index < 0 picks the best device: discrete, integrated, virtual, then (only
 * with allow_software) a CPU implementation such as lavapipe. */
sdrvk *sdrvk_open(int index, int allow_software) {
    sdrvk *vk = calloc(1, sizeof *vk);
    if (!vk) {
        fail("out of memory");
        return NULL;
    }
    vk->inst = make_instance();
    if (!vk->inst) goto bad;
    uint32_t n = 0;
    vkEnumeratePhysicalDevices(vk->inst, &n, NULL);
    VkPhysicalDevice pd[16];
    if (n > 16) n = 16;
    vkEnumeratePhysicalDevices(vk->inst, &n, pd);
    if (n == 0) {
        fail("Vulkan loader found no devices");
        goto bad;
    }
    int best = -1, best_rank = 0;
    for (uint32_t i = 0; i < n; i++) {
        VkPhysicalDeviceProperties p;
        uint32_t fam;
        vkGetPhysicalDeviceProperties(pd[i], &p);
        if (!compute_family(pd[i], &fam)) continue;
        if (index >= 0) {
            if ((int)i == index) best = (int)i;
            continue;
        }
        int r = rank(p.deviceType, allow_software);
        if (r > best_rank) best_rank = r, best = (int)i;
    }
    if (best < 0) {
        if (index >= 0)
            fail("Vulkan device %d not found or has no compute queue", index);
        else
            fail("no Vulkan GPU with compute (only software renderers%s)",
                 allow_software ? "" : "; set SDRDSP_VULKAN_SOFTWARE=1 to use them");
        goto bad;
    }
    vk->phys = pd[best];
    vkGetPhysicalDeviceProperties(vk->phys, &vk->props);
    vkGetPhysicalDeviceMemoryProperties(vk->phys, &vk->mem);
    compute_family(vk->phys, &vk->qfam);

    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = {VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    qci.queueFamilyIndex = vk->qfam;
    qci.queueCount = 1;
    qci.pQueuePriorities = &prio;
    VkDeviceCreateInfo dci = {VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dci.queueCreateInfoCount = 1;
    dci.pQueueCreateInfos = &qci;
    CHECK(vkCreateDevice(vk->phys, &dci, NULL, &vk->dev), "vkCreateDevice");
    vkGetDeviceQueue(vk->dev, vk->qfam, 0, &vk->queue);

    VkCommandPoolCreateInfo pci = {VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    pci.queueFamilyIndex = vk->qfam;
    pci.flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT;
    CHECK(vkCreateCommandPool(vk->dev, &pci, NULL, &vk->pool), "vkCreateCommandPool");

    VkDescriptorSetLayoutBinding b[4];
    for (int i = 0; i < 4; i++) {
        memset(&b[i], 0, sizeof b[i]);
        b[i].binding = (uint32_t)i;
        b[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        b[i].descriptorCount = 1;
        b[i].stageFlags = VK_SHADER_STAGE_COMPUTE_BIT;
    }
    VkDescriptorSetLayoutCreateInfo lci = {VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    lci.bindingCount = 4;
    lci.pBindings = b;
    CHECK(vkCreateDescriptorSetLayout(vk->dev, &lci, NULL, &vk->dsl), "vkCreateDescriptorSetLayout");
    VkPushConstantRange pr = {VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(Push)};
    VkPipelineLayoutCreateInfo plci = {VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    plci.setLayoutCount = 1;
    plci.pSetLayouts = &vk->dsl;
    plci.pushConstantRangeCount = 1;
    plci.pPushConstantRanges = &pr;
    CHECK(vkCreatePipelineLayout(vk->dev, &plci, NULL, &vk->layout), "vkCreatePipelineLayout");

    const uint32_t *code[K_COUNT] = {spv_load, spv_fft, spv_gather, spv_power};
    size_t bytes[K_COUNT] = {sizeof spv_load, sizeof spv_fft, sizeof spv_gather, sizeof spv_power};
    for (int i = 0; i < K_COUNT; i++) {
        vk->mod[i] = module(vk->dev, code[i], bytes[i]);
        if (!vk->mod[i]) {
            fail("shader %d rejected by the driver", i);
            goto bad;
        }
        VkComputePipelineCreateInfo cci = {VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
        cci.stage.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
        cci.stage.stage = VK_SHADER_STAGE_COMPUTE_BIT;
        cci.stage.module = vk->mod[i];
        cci.stage.pName = "main";
        cci.layout = vk->layout;
        CHECK(vkCreateComputePipelines(vk->dev, VK_NULL_HANDLE, 1, &cci, NULL, &vk->pipe[i]),
              "vkCreateComputePipelines");
    }
    return vk;
bad:
    sdrvk_close(vk);
    return NULL;
}

/* type, name, API version, driver version, max storage buffer bytes, PCI
 * vendor id, PCI device id (hex), VRAM bytes */
int sdrvk_info(sdrvk *vk, char *out, int len) {
    const VkPhysicalDeviceProperties *p = &vk->props;
    return snprintf(out, (size_t)len, "%s\t%s\t%u.%u.%u\t%u\t%u\t%04x\t%04x\t%llu", type_name(p->deviceType),
                    p->deviceName, VK_VERSION_MAJOR(p->apiVersion), VK_VERSION_MINOR(p->apiVersion),
                    VK_VERSION_PATCH(p->apiVersion), p->driverVersion, p->limits.maxStorageBufferRange,
                    p->vendorID, p->deviceID, vram_bytes(vk->phys));
}

void sdrvk_close(sdrvk *vk) {
    if (!vk) return;
    if (vk->dev) {
        if (!vk->broken) vkDeviceWaitIdle(vk->dev);
        for (int i = 0; i < K_COUNT; i++) {
            if (vk->pipe[i]) vkDestroyPipeline(vk->dev, vk->pipe[i], NULL);
            if (vk->mod[i]) vkDestroyShaderModule(vk->dev, vk->mod[i], NULL);
        }
        if (vk->layout) vkDestroyPipelineLayout(vk->dev, vk->layout, NULL);
        if (vk->dsl) vkDestroyDescriptorSetLayout(vk->dev, vk->dsl, NULL);
        if (vk->pool) vkDestroyCommandPool(vk->dev, vk->pool, NULL);
        vkDestroyDevice(vk->dev, NULL);
    }
    if (vk->inst) vkDestroyInstance(vk->inst, NULL);
    free(vk);
}

/* ---- buffers ---------------------------------------------------------- */

static int mem_type(sdrvk *vk, uint32_t bits, VkMemoryPropertyFlags want) {
    for (uint32_t i = 0; i < vk->mem.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (vk->mem.memoryTypes[i].propertyFlags & want) == want) return (int)i;
    return -1;
}

static const VkMemoryPropertyFlags HOST = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;

/* host: 0 device-local (falls back to anything), 1 upload, 2 readback */
static int buf_new(sdrvk *vk, Buf *b, VkDeviceSize size, int host) {
    memset(b, 0, sizeof *b);
    if (size == 0) size = 16;
    if (size > vk->props.limits.maxStorageBufferRange) {
        fail("buffer of %llu bytes exceeds this GPU's %u-byte storage buffer limit; use a smaller FFT or batch",
             (unsigned long long)size, vk->props.limits.maxStorageBufferRange);
        return 0;
    }
    b->size = size;
    VkBufferCreateInfo ci = {VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    ci.size = size;
    ci.usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
    ci.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
    if (vkCreateBuffer(vk->dev, &ci, NULL, &b->buf) != VK_SUCCESS) {
        fail("vkCreateBuffer(%llu bytes) failed", (unsigned long long)size);
        return 0;
    }
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(vk->dev, b->buf, &req);
    int t = -1;
    if (host == 0) {
        t = mem_type(vk, req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
        if (t < 0) t = mem_type(vk, req.memoryTypeBits, 0);
    } else {
        if (host == 2) t = mem_type(vk, req.memoryTypeBits, HOST | VK_MEMORY_PROPERTY_HOST_CACHED_BIT);
        if (t < 0) t = mem_type(vk, req.memoryTypeBits, HOST);
    }
    if (t < 0) {
        fail("no suitable Vulkan memory type");
        return 0;
    }
    VkMemoryAllocateInfo ai = {VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.allocationSize = req.size;
    ai.memoryTypeIndex = (uint32_t)t;
    if (vkAllocateMemory(vk->dev, &ai, NULL, &b->mem) != VK_SUCCESS) {
        fail("out of GPU memory allocating %llu bytes", (unsigned long long)req.size);
        return 0;
    }
    vkBindBufferMemory(vk->dev, b->buf, b->mem, 0);
    if (host && vkMapMemory(vk->dev, b->mem, 0, VK_WHOLE_SIZE, 0, &b->map) != VK_SUCCESS) {
        fail("vkMapMemory failed");
        return 0;
    }
    return 1;
}

static void buf_free(sdrvk *vk, Buf *b) {
    if (b->map) vkUnmapMemory(vk->dev, b->mem);
    if (b->buf) vkDestroyBuffer(vk->dev, b->buf, NULL);
    if (b->mem) vkFreeMemory(vk->dev, b->mem, NULL);
    memset(b, 0, sizeof *b);
}

static int submit_wait(sdrvk *vk, VkCommandBuffer cmd, VkFence fence, int timeout_ms) {
    if (vk->broken) {
        fail("Vulkan device unusable after an earlier timeout or device loss");
        return -3;
    }
    VkSubmitInfo si = {VK_STRUCTURE_TYPE_SUBMIT_INFO};
    si.commandBufferCount = 1;
    si.pCommandBuffers = &cmd;
    vkResetFences(vk->dev, 1, &fence);
    VkResult r = vkQueueSubmit(vk->queue, 1, &si, fence);
    if (r == VK_SUCCESS)
        r = vkWaitForFences(vk->dev, 1, &fence, VK_TRUE, (uint64_t)(timeout_ms > 0 ? timeout_ms : 10000) * 1000000ull);
    if (r == VK_TIMEOUT) {
        vk->broken = 1;
        fail("GPU did not finish within %d ms; Vulkan disabled for this process", timeout_ms);
        return -2;
    }
    if (r != VK_SUCCESS) {
        vk->broken = 1;
        fail("GPU submission failed (VkResult %d)%s", (int)r,
             r == VK_ERROR_DEVICE_LOST ? ": device lost" : "");
        return -1;
    }
    return 0;
}

/* Copy host data into a device-local buffer through a temporary staging buffer. */
static int upload(sdrvk *vk, Buf *dst, const void *data, size_t bytes) {
    Buf st;
    VkCommandBuffer cmd = VK_NULL_HANDLE;
    VkFence fence = VK_NULL_HANDLE;
    int ok = 0;
    if (!buf_new(vk, &st, bytes, 1)) {
        buf_free(vk, &st);
        return 0;
    }
    memcpy(st.map, data, bytes);
    VkCommandBufferAllocateInfo ai = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    ai.commandPool = vk->pool;
    ai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    ai.commandBufferCount = 1;
    VkFenceCreateInfo fci = {VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    if (vkAllocateCommandBuffers(vk->dev, &ai, &cmd) != VK_SUCCESS || vkCreateFence(vk->dev, &fci, NULL, &fence) != VK_SUCCESS) {
        fail("command buffer allocation failed");
        goto out;
    }
    VkCommandBufferBeginInfo bi = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    bi.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    vkBeginCommandBuffer(cmd, &bi);
    VkBufferCopy region = {0, 0, bytes};
    vkCmdCopyBuffer(cmd, st.buf, dst->buf, 1, &region);
    vkEndCommandBuffer(cmd);
    ok = submit_wait(vk, cmd, fence, 10000) == 0;
out:
    if (fence) vkDestroyFence(vk->dev, fence, NULL);
    if (cmd) vkFreeCommandBuffers(vk->dev, vk->pool, 1, &cmd);
    buf_free(vk, &st);
    return ok;
}

/* ---- plans ------------------------------------------------------------ */

void sdrvk_plan_free(sdrvk_plan *pl);

static sdrvk_plan *plan_new(sdrvk *vk, int kind) {
    sdrvk_plan *pl = calloc(1, sizeof *pl);
    if (!pl) {
        fail("out of memory");
        return NULL;
    }
    pl->vk = vk;
    pl->kind = kind;
    VkDescriptorPoolSize ps = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 4 * NSETS};
    VkDescriptorPoolCreateInfo dci = {VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
    dci.maxSets = NSETS;
    dci.poolSizeCount = 1;
    dci.pPoolSizes = &ps;
    VkCommandBufferAllocateInfo ai = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    ai.commandPool = vk->pool;
    ai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    ai.commandBufferCount = 1;
    VkFenceCreateInfo fci = {VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    if (vkCreateDescriptorPool(vk->dev, &dci, NULL, &pl->dpool) != VK_SUCCESS ||
        vkAllocateCommandBuffers(vk->dev, &ai, &pl->cmd) != VK_SUCCESS ||
        vkCreateFence(vk->dev, &fci, NULL, &pl->fence) != VK_SUCCESS) {
        fail("Vulkan plan allocation failed");
        sdrvk_plan_free(pl);
        return NULL;
    }
    return pl;
}

static Buf *plan_buf(sdrvk_plan *pl, VkDeviceSize size, int host) {
    Buf *b = &pl->bufs[pl->nbufs];
    if (!buf_new(pl->vk, b, size, host)) {
        buf_free(pl->vk, b);
        return NULL;
    }
    pl->nbufs++;
    return b;
}

/* Descriptor set binding src, dst, twiddles and an auxiliary buffer. */
static int plan_set(sdrvk_plan *pl, Buf *b0, Buf *b1, Buf *b2, Buf *b3) {
    VkDescriptorSetAllocateInfo ai = {VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
    ai.descriptorPool = pl->dpool;
    ai.descriptorSetCount = 1;
    ai.pSetLayouts = &pl->vk->dsl;
    VkDescriptorSet s;
    if (pl->nsets >= NSETS || vkAllocateDescriptorSets(pl->vk->dev, &ai, &s) != VK_SUCCESS) {
        fail("descriptor set allocation failed");
        return -1;
    }
    Buf *bs[4] = {b0, b1, b2, b3};
    VkDescriptorBufferInfo info[4];
    VkWriteDescriptorSet w[4];
    for (int i = 0; i < 4; i++) {
        info[i].buffer = bs[i]->buf;
        info[i].offset = 0;
        info[i].range = VK_WHOLE_SIZE;
        memset(&w[i], 0, sizeof w[i]);
        w[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        w[i].dstSet = s;
        w[i].dstBinding = (uint32_t)i;
        w[i].descriptorCount = 1;
        w[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        w[i].pBufferInfo = &info[i];
    }
    vkUpdateDescriptorSets(pl->vk->dev, 4, w, 0, NULL);
    pl->sets[pl->nsets] = s;
    return pl->nsets++;
}

static void barrier(VkCommandBuffer cmd, VkPipelineStageFlags src, VkAccessFlags sa, VkPipelineStageFlags dst, VkAccessFlags da) {
    VkMemoryBarrier mb = {VK_STRUCTURE_TYPE_MEMORY_BARRIER};
    mb.srcAccessMask = sa;
    mb.dstAccessMask = da;
    vkCmdPipelineBarrier(cmd, src, dst, 0, 1, &mb, 0, NULL, 0, NULL);
}

static void compute_barrier(VkCommandBuffer cmd) {
    barrier(cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT,
            VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);
}

static void dispatch(sdrvk_plan *pl, int kernel, int set, const Push *p) {
    sdrvk *vk = pl->vk;
    vkCmdBindPipeline(pl->cmd, VK_PIPELINE_BIND_POINT_COMPUTE, vk->pipe[kernel]);
    vkCmdBindDescriptorSets(pl->cmd, VK_PIPELINE_BIND_POINT_COMPUTE, vk->layout, 0, 1, &pl->sets[set], 0, NULL);
    vkCmdPushConstants(pl->cmd, vk->layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof *p, p);
    uint32_t groups = (p->count + LOCAL - 1) / LOCAL;
    uint32_t maxx = vk->props.limits.maxComputeWorkGroupCount[0];
    uint32_t gx = groups, gy = 1;
    if (groups > maxx) {
        gx = maxx;
        gy = (groups + maxx - 1) / maxx;
    }
    vkCmdDispatch(pl->cmd, gx, gy, 1);
}

static float *twiddles(uint32_t n) {
    float *t = malloc(sizeof(float) * n);
    if (!t) return NULL;
    for (uint32_t i = 0; i < n / 2; i++) {
        /* double precision on the host keeps a 64k-point FFT within float rounding */
        double a = -6.283185307179586476925 * (double)i / (double)n;
        t[2 * i] = (float)cos(a);
        t[2 * i + 1] = (float)sin(a);
    }
    return t;
}

/* Forward FFT passes over nblocks transforms, starting in `a` (sets ab: a->b,
 * ba: b->a). Returns the set index whose result buffer holds the output, as 0
 * for a and 1 for b. */
static int record_fft(sdrvk_plan *pl, int set_ab, int set_ba, uint32_t n, uint32_t log2n, uint32_t nblocks) {
    int in_a = 1;
    for (uint32_t s = 0; s < log2n; s++) {
        Push p = {0};
        p.n = n;
        p.log2n = log2n;
        p.ns = 1u << s;
        p.count = nblocks * n / 2;
        p.ntab = n;
        p.sign = 1;
        dispatch(pl, K_FFT, in_a ? set_ab : set_ba, &p);
        compute_barrier(pl->cmd);
        in_a = !in_a;
    }
    return in_a ? 0 : 1;
}

/*
 * Fast-convolution channelizer (overlap-save). Per run: nblocks blocks of n
 * samples, hop apart (the first n - hop samples are the previous run's tail),
 * one forward FFT each; for every channel c the m[c] = 2^log2m[c] bins around
 * bin k[c] times the filter h (m[c] complex values per channel, FFT order,
 * concatenated), then an inverse FFT of m[c]. Output: per channel, nblocks
 * blocks of m[c] complex samples, channels concatenated. The caller drops
 * each block's first (n - hop) * m / n samples and applies the block phase.
 */
sdrvk_plan *sdrvk_chan_new(sdrvk *vk, int log2n, int nblocks, int hop, int nchan, const int *k,
                           const int *log2m, const float *h) {
    if (log2n < 4 || log2n > 20 || nblocks < 1 || hop < 1 || hop > (1 << log2n) || nchan < 1 || nchan > 256) {
        fail("bad channelizer plan (log2n %d, blocks %d, hop %d, channels %d)", log2n, nblocks, hop, nchan);
        return NULL;
    }
    uint32_t n = 1u << log2n, msum = 0, maxlog = 0;
    for (int c = 0; c < nchan; c++) {
        if (log2m[c] < 1 || log2m[c] > log2n) {
            fail("channel %d: transform size 2^%d not within 2..n", c, log2m[c]);
            return NULL;
        }
        msum += 1u << log2m[c];
        if ((uint32_t)log2m[c] > maxlog) maxlog = (uint32_t)log2m[c];
    }
    sdrvk_plan *pl = plan_new(vk, 0);
    if (!pl) return NULL;
    pl->n = n;
    pl->log2n = (uint32_t)log2n;
    pl->nblocks = (uint32_t)nblocks;
    pl->hop = (uint32_t)hop;
    pl->nchan = (uint32_t)nchan;
    pl->in_items = (size_t)(n - hop) + (size_t)nblocks * hop;
    pl->out_bytes = (size_t)nblocks * msum * 8;
    float *tw = NULL;
    Buf *S = plan_buf(pl, pl->in_items * 8, 1);
    Buf *A = S ? plan_buf(pl, (VkDeviceSize)nblocks * n * 8, 0) : NULL;
    Buf *B = A ? plan_buf(pl, (VkDeviceSize)nblocks * n * 8, 0) : NULL;
    Buf *T = B ? plan_buf(pl, (VkDeviceSize)n / 2 * 8, 0) : NULL;
    Buf *H = T ? plan_buf(pl, (VkDeviceSize)msum * 8, 0) : NULL;
    Buf *C1 = H ? plan_buf(pl, pl->out_bytes, 0) : NULL;
    Buf *C2 = C1 ? plan_buf(pl, pl->out_bytes, 0) : NULL;
    Buf *O = C2 ? plan_buf(pl, pl->out_bytes, 2) : NULL;
    if (!O) goto bad;
    pl->in = S;
    pl->out = O;
    tw = twiddles(n);
    if (!tw || !upload(vk, T, tw, (size_t)n / 2 * 8) || !upload(vk, H, h, (size_t)msum * 8)) goto bad;
    int s_load = plan_set(pl, S, A, T, H);
    int s_ab = plan_set(pl, A, B, T, H);
    int s_ba = plan_set(pl, B, A, T, H);
    int s_ga = plan_set(pl, A, C1, T, H);
    int s_gb = plan_set(pl, B, C1, T, H);
    int s_12 = plan_set(pl, C1, C2, T, H);
    int s_21 = plan_set(pl, C2, C1, T, H);
    if (s_21 < 0) goto bad;

    VkCommandBufferBeginInfo bi = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    vkBeginCommandBuffer(pl->cmd, &bi);
    barrier(pl->cmd, VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_HOST_WRITE_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
            VK_ACCESS_SHADER_READ_BIT);
    Push p = {0};
    p.n = n;
    p.log2n = (uint32_t)log2n;
    p.count = (uint32_t)nblocks * n;
    p.hop = (uint32_t)hop;
    dispatch(pl, K_LOAD, s_load, &p);
    compute_barrier(pl->cmd);
    int in_b = record_fft(pl, s_ab, s_ba, n, (uint32_t)log2n, (uint32_t)nblocks);

    uint32_t off = 0;
    for (int c = 0; c < nchan; c++) {
        uint32_t m = 1u << log2m[c];
        Push g = {0};
        g.n = n;
        g.m = m;
        g.k = (uint32_t)k[c] & (n - 1);
        g.count = (uint32_t)nblocks * m;
        g.dst_off = (uint32_t)nblocks * off;
        g.aux_off = off;
        dispatch(pl, K_GATHER, in_b ? s_gb : s_ga, &g);
        off += m;
    }
    compute_barrier(pl->cmd);
    /* Inverse transforms, pass by pass for all channels together: pass s
     * reads C1 when s is even, C2 when odd, for every channel. Neighbouring
     * channels with the same size are contiguous in C1/C2, so each run of
     * them is one batch: one dispatch per pass however many channels. */
    for (uint32_t s = 0; s < maxlog; s++) {
        off = 0;
        for (int c = 0; c < nchan;) {
            int run = 1;
            while (c + run < nchan && log2m[c + run] == log2m[c]) run++;
            uint32_t m = 1u << log2m[c];
            if ((uint32_t)log2m[c] > s) {
                Push q = {0};
                q.n = m;
                q.log2n = (uint32_t)log2m[c];
                q.ns = 1u << s;
                q.count = (uint32_t)nblocks * (uint32_t)run * m / 2;
                q.src_off = q.dst_off = (uint32_t)nblocks * off;
                q.ntab = n;
                q.sign = -1;
                dispatch(pl, K_FFT, (s & 1) ? s_21 : s_12, &q);
            }
            off += (uint32_t)run * m;
            c += run;
        }
        compute_barrier(pl->cmd);
    }
    barrier(pl->cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
            VK_ACCESS_TRANSFER_READ_BIT);
    off = 0;
    for (int c = 0; c < nchan; c++) {
        uint32_t m = 1u << log2m[c];
        VkBufferCopy region = {(VkDeviceSize)nblocks * off * 8, (VkDeviceSize)nblocks * off * 8,
                               (VkDeviceSize)nblocks * m * 8};
        vkCmdCopyBuffer(pl->cmd, (log2m[c] & 1) ? C2->buf : C1->buf, O->buf, 1, &region);
        off += m;
    }
    barrier(pl->cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_HOST_BIT,
            VK_ACCESS_HOST_READ_BIT);
    if (vkEndCommandBuffer(pl->cmd) != VK_SUCCESS) {
        fail("recording the channelizer failed");
        goto bad;
    }
    free(tw);
    return pl;
bad:
    free(tw);
    sdrvk_plan_free(pl);
    return NULL;
}

/*
 * Power spectra: rows * frames frames of n complex samples (contiguous), each
 * multiplied by the window (n floats), transformed, and |X|^2 summed over the
 * frames of a row. Output rows * n floats in FFT order (DC first).
 */
sdrvk_plan *sdrvk_psd_new(sdrvk *vk, int log2n, int rows, int frames, const float *window) {
    if (log2n < 4 || log2n > 16 || rows < 1 || frames < 1) {
        fail("bad spectrum plan (log2n %d, rows %d, frames %d)", log2n, rows, frames);
        return NULL;
    }
    uint32_t n = 1u << log2n;
    uint32_t nf = (uint32_t)rows * (uint32_t)frames;
    sdrvk_plan *pl = plan_new(vk, 1);
    if (!pl) return NULL;
    pl->n = n;
    pl->log2n = (uint32_t)log2n;
    pl->rows = (uint32_t)rows;
    pl->frames = (uint32_t)frames;
    pl->in_items = (size_t)nf * n;
    pl->out_bytes = (size_t)rows * n * 4;
    float *tw = NULL, *w2 = NULL;
    Buf *S = plan_buf(pl, pl->in_items * 8, 1);
    Buf *A = S ? plan_buf(pl, (VkDeviceSize)nf * n * 8, 0) : NULL;
    Buf *B = A ? plan_buf(pl, (VkDeviceSize)nf * n * 8, 0) : NULL;
    Buf *T = B ? plan_buf(pl, (VkDeviceSize)n / 2 * 8, 0) : NULL;
    Buf *W = T ? plan_buf(pl, (VkDeviceSize)n * 8, 0) : NULL;
    Buf *P = W ? plan_buf(pl, pl->out_bytes, 0) : NULL;
    Buf *O = P ? plan_buf(pl, pl->out_bytes, 2) : NULL;
    if (!O) goto bad;
    pl->in = S;
    pl->out = O;
    tw = twiddles(n);
    w2 = calloc(2 * n, sizeof(float));
    if (!tw || !w2) goto bad;
    for (uint32_t i = 0; i < n; i++) w2[2 * i] = window ? window[i] : 1.0f;
    if (!upload(vk, T, tw, (size_t)n / 2 * 8) || !upload(vk, W, w2, (size_t)n * 8)) goto bad;
    int s_load = plan_set(pl, S, A, T, W);
    int s_ab = plan_set(pl, A, B, T, W);
    int s_ba = plan_set(pl, B, A, T, W);
    int s_pa = plan_set(pl, A, P, T, W);
    int s_pb = plan_set(pl, B, P, T, W);
    if (s_pb < 0) goto bad;
    VkCommandBufferBeginInfo bi = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    vkBeginCommandBuffer(pl->cmd, &bi);
    barrier(pl->cmd, VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_HOST_WRITE_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
            VK_ACCESS_SHADER_READ_BIT);
    Push p = {0};
    p.n = n;
    p.log2n = (uint32_t)log2n;
    p.count = nf * n;
    p.hop = n;
    p.flags = 1;
    dispatch(pl, K_LOAD, s_load, &p);
    compute_barrier(pl->cmd);
    int in_b = record_fft(pl, s_ab, s_ba, n, (uint32_t)log2n, nf);
    Push q = {0};
    q.n = n;
    q.log2n = (uint32_t)log2n;
    q.count = (uint32_t)rows * n;
    q.frames = (uint32_t)frames;
    dispatch(pl, K_POWER, in_b ? s_pb : s_pa, &q);
    barrier(pl->cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
            VK_ACCESS_TRANSFER_READ_BIT);
    VkBufferCopy region = {0, 0, pl->out_bytes};
    vkCmdCopyBuffer(pl->cmd, P->buf, O->buf, 1, &region);
    barrier(pl->cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_HOST_BIT,
            VK_ACCESS_HOST_READ_BIT);
    if (vkEndCommandBuffer(pl->cmd) != VK_SUCCESS) {
        fail("recording the spectrum plan failed");
        goto bad;
    }
    free(tw);
    free(w2);
    return pl;
bad:
    free(tw);
    free(w2);
    sdrvk_plan_free(pl);
    return NULL;
}

/* in: the plan's input items (complex float pairs); out: its output bytes. */
int sdrvk_run(sdrvk_plan *pl, const float *in, void *out, int timeout_ms) {
    memcpy(pl->in->map, in, pl->in_items * 8);
    int r = submit_wait(pl->vk, pl->cmd, pl->fence, timeout_ms);
    if (r) return r;
    memcpy(out, pl->out->map, pl->out_bytes);
    return 0;
}

size_t sdrvk_plan_in_items(sdrvk_plan *pl) { return pl->in_items; }
size_t sdrvk_plan_out_bytes(sdrvk_plan *pl) { return pl->out_bytes; }

void sdrvk_plan_free(sdrvk_plan *pl) {
    if (!pl) return;
    sdrvk *vk = pl->vk;
    if (!vk->broken) vkDeviceWaitIdle(vk->dev);
    for (int i = 0; i < pl->nbufs; i++) buf_free(vk, &pl->bufs[i]);
    if (pl->fence) vkDestroyFence(vk->dev, pl->fence, NULL);
    if (pl->cmd) vkFreeCommandBuffers(vk->dev, vk->pool, 1, &pl->cmd);
    if (pl->dpool) vkDestroyDescriptorPool(vk->dev, pl->dpool, NULL);
    free(pl);
}
