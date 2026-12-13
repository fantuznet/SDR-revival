/* Smoke test for libsdrdsp-vk: lists devices, then checks that a tone lands
 * in the right spectrum bin on the first usable device (software renderers
 * allowed, so it runs on lavapipe in CI). Full numerical tests are in
 * tests/test_accel.py. SPDX-License-Identifier: MIT */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct sdrvk sdrvk;
typedef struct sdrvk_plan sdrvk_plan;
int sdrvk_list(char *out, int len);
const char *sdrvk_last_error(void);
sdrvk *sdrvk_open(int index, int allow_software);
int sdrvk_info(sdrvk *vk, char *out, int len);
void sdrvk_close(sdrvk *vk);
sdrvk_plan *sdrvk_psd_new(sdrvk *vk, int log2n, int rows, int frames, const float *window);
int sdrvk_run(sdrvk_plan *pl, const float *in, void *out, int timeout_ms);
void sdrvk_plan_free(sdrvk_plan *pl);

int main(void) {
    char buf[4096];
    int n = sdrvk_list(buf, sizeof buf);
    printf("%d Vulkan device(s)\n%s", n, buf);
    sdrvk *vk = sdrvk_open(-1, 1);
    if (!vk) {
        fprintf(stderr, "open: %s\n", sdrvk_last_error());
        return 1;
    }
    sdrvk_info(vk, buf, sizeof buf);
    printf("using: %s\n", buf);
    enum { L2 = 10, N = 1 << L2, ROWS = 2, FRAMES = 3 };
    float *in = malloc(sizeof(float) * 2 * N * ROWS * FRAMES), out[ROWS * N];
    for (int f = 0; f < ROWS * FRAMES; f++)
        for (int i = 0; i < N; i++) {
            double a = 2 * M_PI * (f < FRAMES ? 37 : 900) * i / N;
            in[2 * (f * N + i)] = (float)cos(a);
            in[2 * (f * N + i) + 1] = (float)sin(a);
        }
    sdrvk_plan *pl = sdrvk_psd_new(vk, L2, ROWS, FRAMES, NULL);
    if (!pl || sdrvk_run(pl, in, out, 10000)) {
        fprintf(stderr, "spectrum: %s\n", sdrvk_last_error());
        return 1;
    }
    int ok = 1;
    for (int r = 0; r < ROWS; r++) {
        int best = 0;
        for (int i = 1; i < N; i++)
            if (out[r * N + i] > out[r * N + best]) best = i;
        double want = (double)FRAMES * N * N;
        printf("row %d: peak bin %d power %.4g (want %.4g)\n", r, best, out[r * N + best], want);
        ok &= best == (r ? 900 : 37) && fabs(out[r * N + best] / want - 1) < 1e-3;
    }
    sdrvk_plan_free(pl);
    sdrvk_close(vk);
    free(in);
    puts(ok ? "selftest ok" : "selftest FAILED");
    return !ok;
}
