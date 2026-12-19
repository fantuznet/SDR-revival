# CPU and GPU acceleration

The same packages run on a Raspberry Pi 3, an old Core i5 and a new PC with
AVX-512 and a GPU. Nothing is chosen at build time: every fast path is picked
when a program starts, and every one has a plain fallback. No feature is ever
required. This page says what is used, how to see it and what was left out on
purpose.

```sh
sdrdsp cpu            # CPU level, SIMD flags, numpy, VOLK, Vulkan, CUDA, OpenCL, advice
sdrdsp volk status    # is GNU Radio's VOLK profiled for this CPU?
sdrdsp accel          # GPU channelizer: devices, a correctness check, speed
sdrdsp accel --sweep  # GPU vs CPU for 8 to 64 channels
```

`sdrbox doctor` includes `sdrdsp cpu`, and the Benchmarks panel (dashboard Lab page)
shows the CPU level and whether VOLK is profiled.

## What runs where

| Layer | What it does | Picks its code path | Fallback |
| --- | --- | --- | --- |
| GNU Radio blocks | filters, mixers, demodulators | VOLK, per kernel, at run time | VOLK's generic C kernels |
| numpy / scipy.fft | channelizer, spectrum, inventions | numpy's CPU dispatch; pocketfft SIMD | baseline SSE2 / NEON |
| Shared channelizer | many channels from one wide stream | `--accel auto` (below) | CPU, then GNU Radio per-channel filters |
| Vulkan | channelizer and waterfall FFTs on a GPU | `libsdrdsp-vk.so`, probed in a child process | CPU, mid-stream if the GPU fails |
| CUDA (optional) | channelizer on NVIDIA through CuPy (cuFFT) | only when CuPy is installed and its check passes | Vulkan, then CPU |

## CPU: SIMD levels

`sdrdsp cpu` names the x86-64 level the CPU meets, the same levels compilers
target:

| Level | Adds | Typical CPU |
| --- | --- | --- |
| x86-64-v1 | SSE2 | any 64-bit PC |
| x86-64-v2 | SSE3, SSSE3, SSE4.1/4.2, POPCNT | first-generation Core i5 (2009-2010) |
| (v2 with AVX) | AVX only, no AVX2 or FMA | Core i5-2xxx/3xxx (Sandy/Ivy Bridge) |
| x86-64-v3 | AVX2, FMA, BMI | Core i5-4xxx (Haswell) and newer, Ryzen |
| x86-64-v4 | AVX-512 | Xeon, Ryzen 7000+, some Core 11th gen |

On Arm, every 64-bit CPU has NEON (Advanced SIMD, "asimd"): the Pi 3's
Cortex-A53 and the Pi 4's Cortex-A72 both do. Newer cores add dotprod, fp16,
SVE. A 32-bit Pi OS reports "neon".

Nothing in sdr-box is compiled for one level. GNU Radio and VOLK ship every
variant in one library; numpy compiles a baseline (SSE2/SSE3 on x86, NEON on
arm64) and dispatches its loops to AVX2/AVX-512 when the CPU has them
(`sdrdsp cpu` lists which). The only C code of our own, the Vulkan library,
runs its maths on the GPU.

## VOLK, profiled per CPU

VOLK holds a generic, SSE, AVX, AVX2, AVX-512 and NEON version of every vector
kernel GNU Radio calls. Without a profile it guesses from its own ranking;
`volk_profile` times all of them on this CPU and writes the winners to a
`volk_config` file.

A live USB stick or a disk moved to another PC meets a different CPU, so
profiles are kept per CPU (model, flags and VOLK version):

```text
/var/lib/sdrdsp/volk/<cpu id>/volk/volk_config
/var/lib/sdrdsp/volk/current -> <cpu id>     (this boot's CPU)
```

- `sdrdsp-volk.service` (in the sdrdsp package, enabled on PC, live and Pi)
  runs `sdrdsp volk profile --if-needed --link` at every boot at idle
  priority. Nothing waits for it. With 200 iterations per kernel it takes
  about 10-20 s on a PC and a few minutes on a Pi 3; the same CPU next boot
  is a no-op. On a live stick without persistence it runs again each boot.
- `sdrdsp` points `VOLK_CONFIGPATH` at this CPU's profile before GNU Radio
  loads. Shells get it from `/etc/profile.d/sdrdsp-volk.sh`, desktop sessions
  (GNU Radio Companion) from `environment.d`.
- A `VOLK_CONFIGPATH` you set yourself always wins. Until a profile exists
  VOLK keeps its built-in choices: everything works, a little slower at most.
- By hand: `sudo sdrdsp volk profile` (add `--iterations 1000` for VOLK's own
  thoroughness). Without sudo the profile goes to `~/.cache/sdrdsp/volk`.

How much it gains depends on the CPU. On the AVX-512 Xeon used to develop
this, an NBFM-style GNU Radio chain ran at the same speed with and without a
profile (VOLK's default guess was already right). Profiles matter most where
the guess is wrong: some AVX-512 parts that clock down, and Arm cores where an
"orc" or generic kernel beats NEON for some sizes. Profiling is cheap and
automatic, so it is always done.

## Many channels: the shared channelizer

Each GNU Radio channel filter reads the full-rate stream, so 32 channels from
10 MS/s cost 32 full-rate filters. The shared fast-convolution channelizer
(`sdrdsp.accel`, [gpu.md](gpu.md)) does one forward FFT for all channels and a
small inverse FFT per channel. `--accel` (or `accel =` in receivers.toml, or
`$SDRDSP_ACCEL`) chooses where it runs:

| Mode | Uses |
| --- | --- |
| auto (default) | CUDA if CuPy is installed and passes its check, else a Vulkan GPU, else the CPU channelizer from 12 channels (`SDRDSP_FASTCONV_MIN`), GNU Radio's filters below that |
| cuda | CUDA, else the CPU channelizer |
| vulkan | Vulkan, else the CPU channelizer |
| cpu | the numpy/scipy channelizer |
| off | GNU Radio per-channel filters |

A GPU that fails mid-stream hands over to the CPU at the same sample, no gap.
An earlier polyphase (PFB) channelizer test was slower than this on every
runner, so it is not used ([benchmarks.md](benchmarks.md)).

## GPU APIs considered

| API | Verdict | Why |
| --- | --- | --- |
| **Vulkan** | used (since 0.6) | One API for NVIDIA (incl. Maxwell GTX 745/750 on driver 550/580), AMD, Intel and the Pi 4 (v3dv). Shipped as `sdrdsp-vulkan` for amd64 and arm64, in the live images. |
| **CUDA** | optional runtime backend | Fastest FFTs on NVIDIA (cuFFT), but never shipped: the toolkit is gigabytes (images must stay under 2 GiB), it needs NVIDIA's proprietary driver (DKMS, Secure Boot signing) and CUDA 13 dropped Maxwell, Pascal and Volta, so a GTX 750 needs CUDA 12.x. If you install CuPy yourself, `auto` uses it. |
| **OpenCL** | detected, not used | Vulkan reaches the same GPUs on Linux with better maintained drivers (Mesa rusticl and NVIDIA's OpenCL exist, but the Pi 3 and Pi 4 have no usable OpenCL either). `sdrdsp cpu` lists platforms so you can see what is there. |
| **Windows ML / DirectML** | not applicable | Windows only, and both run ONNX neural networks, not FFT filter banks. Microsoft put DirectML in maintenance mode in favour of Windows ML. They would matter only for a future Windows client or an ML signal classifier; on Linux the same idea is ONNX Runtime with its CUDA, OpenVINO or CPU providers. |
| **VESA** | not applicable | VESA writes display standards (VBE BIOS modes, DisplayPort, EDID). It has no compute API. It matters only for the kiosk screens' display modes ([kiosk.md](kiosk.md)). |
| Metal / CoreML | not applicable | macOS only. |

### Patterns borrowed from the Recordbox STEMS work

The GPU work on stem separation in the public
[recordbox](https://github.com/fantuz/recordbox) repository (docs VULKAN.md,
CUDA12.md, WINML.md, STEMS-BENCHMARKS.md) has the same problem: many GPUs,
none guaranteed. What sdr-box shares with it:

- **status vs device check.** `sdrdsp cpu` and `sdrdsp accel --no-check` only
  look; `sdrdsp accel` runs a small real calculation on the GPU and compares
  it with the CPU (max error 1e-4), like `--stems-status` / `--stems-device`.
- **probes in a child process with a deadline**, so a driver that hangs or
  crashes cannot take the receiver down.
- **discrete before integrated, software renderers off by default**
  (lavapipe only with `SDRDSP_VULKAN_SOFTWARE=1`).
- **ordered fallback with the reason shown** (CUDA, Vulkan, CPU), and the
  session stays on the CPU after a GPU failure.
- **benchmarks that decide defaults**: `sdrdsp accel --sweep` and
  `sdrdsp perf` print every backend side by side; perf reports record the CPU
  level and whether VOLK was profiled, so CI baselines compare like with like.

## Trying CUDA on the GTX 750

Only for experiments; Vulkan already uses this card.

```sh
sudo scripts/08-nvidia.sh                 # NVIDIA driver 550 (Debian) or 580 (Ubuntu)
python3 -m venv --system-site-packages ~/cuda-venv
~/cuda-venv/bin/pip install cupy-cuda12x  # CUDA 12.x: the last series with Maxwell
~/cuda-venv/bin/python -m sdrdsp accel --sweep
```

Run sdrdsp from that venv (or set `PYTHONPATH`) for `auto` to find CuPy.
`SDRDSP_CUDA=0` turns CUDA off without uninstalling it. Report the sweep
numbers in the hardware bring-up issue so the defaults can follow them.
