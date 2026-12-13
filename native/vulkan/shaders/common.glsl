// Shared by every sdrdsp Vulkan kernel: one push-constant block and a flat
// invocation index (2-D dispatches are used when one row of work groups is
// not enough).
layout(local_size_x = 64) in;

layout(push_constant) uniform Push {
    uint n;        // transform size (power of 2)
    uint log2n;
    uint ns;       // Stockham pass span: 1, 2, 4 ... n/2
    uint count;    // invocations that do work
    uint src_off;  // offsets in complex (vec2) elements
    uint dst_off;
    uint aux_off;
    uint ntab;     // twiddle table size: table[t] = exp(-2 pi i t / ntab), t < ntab/2
    int sign;      // +1 forward, -1 inverse
    uint k;        // channel centre bin
    uint m;        // channel transform size
    uint hop;      // input samples between blocks
    uint frames;   // FFT frames summed per spectrum row
    uint flags;    // bit 0: multiply by the window in binding 3
    uint pad0;
    uint pad1;
} p;

uint gid() {
    return gl_GlobalInvocationID.x + gl_GlobalInvocationID.y * gl_NumWorkGroups.x * 64u;
}

vec2 cmul(vec2 a, vec2 b) {
    return vec2(a.x * b.x - a.y * b.y, a.x * b.y + a.y * b.x);
}
