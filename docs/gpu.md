# GPU acceleration (Vulkan)

sdrdsp can run its multi-channel channelizer and its waterfall FFTs on a
GPU. It uses Vulkan compute, which the drivers of old cards offer too: a
GeForce GTX 750 (Maxwell, 2014) with NVIDIA's driver, recent Intel or AMD
graphics through Mesa, and the Raspberry Pi 4 through Mesa's v3dv. It was
tested on Mesa's software driver only, not on a real card yet
([#335](https://github.com/fantuznet/SDR-revival/issues/335)). Everything is
optional. With no GPU, or when the GPU fails, sdrdsp works on the CPU as
before. CPU SIMD, VOLK profiles, the optional CUDA backend and why OpenCL,
Windows ML and DirectML are not used: [acceleration.md](acceleration.md).

```text
                       ┌───────────── one FFT per block, shared by every channel ─────────────┐
 Airspy 10 MS/s ──►  blocks of n samples ──► FFT(n) ─┬─ bins near ch 1 × filter ─► IFFT(m) ─► 78 kS/s ─► NBFM ─► audio
 (or any source)     (overlap = filter memory)       ├─ bins near ch 2 × filter ─► IFFT(m) ─► 78 kS/s ─► NBFM ─► audio
                                                     └─ ... 8, 32 channels ...
                     └──────────── GPU (libsdrdsp-vk, Vulkan) or numpy (CPU) ────────────┘
```

## What it speeds up, and what it does not

- **Many channels from one wide stream** (`sdrdsp multi`). Without it, each
  channel filters the full-rate stream on its own, so 32 channels cost 32
  times one. With the shared channelizer, one forward FFT serves all of
  them, and each channel adds only a small inverse FFT at its own low rate.
  This is an overlap-save "fast convolution filter bank". Unlike GNU Radio's
  polyphase channelizer, the channels need no fixed spacing: any frequency,
  any mode, and their own rates (NBFM, AM and WBFM in one receiver).
- **Waterfalls of long recordings** (`sdrdsp waterfall`, the dashboard's
  capture browser). The windowed FFTs go to the GPU 64 rows at a time.
- **Not the demodulators.** After the channelizer each channel runs at
  78 kS/s (NBFM) or 625 kS/s (WBFM) through GNU Radio as before. That part
  is cheap, but with dozens of channels it becomes the next limit.
- **Not single-channel receivers** (`sdrdsp rx`). They stay on GNU Radio's
  filters, which are already fast for one channel.

Measured on the 4-core CI machines with no GPU: the numpy channelizer runs 8 NBFM channels from 10 MS/s at about
5 to 8 times realtime, and 32 channels at about 2 to 3 times
([benchmarks.md](benchmarks.md#shared-cpu-channelizer-sdrdsp-080)). A
real GPU does the channelizer maths many times faster than realtime, so the
demodulators set the limit. CI cannot measure a real GPU, so run
`sdrdsp accel` and `sdrbox perf` on your own box to get its numbers.

## Install

On the PC (Debian 13 or Ubuntu 26.04, Intel/AMD or ARM):

```sh
sudo scripts/01-install.sh --with-debs --gpu   # Vulkan, Mesa, and the sdrdsp-vulkan package
sdrdsp accel                                   # devices, a GPU-vs-CPU check, speed
```

From a release, install the package for your processor next to `sdrdsp`:

```sh
sudo apt install ./sdrdsp_*_all.deb ./sdrdsp-vulkan_*_$(dpkg --print-architecture).deb mesa-vulkan-drivers vulkan-tools
```

`sdrdsp-vulkan` holds one small library, `/usr/lib/sdrdsp/libsdrdsp-vk.so`.
It needs only the Vulkan loader (`libvulkan1`) and a driver. Releases carry
it for `amd64` (Intel/AMD PCs) and `arm64` (Pi 4 and other 64-bit ARM
boards), built on Debian 13 so it also installs on Ubuntu 26.04 and
Raspberry Pi OS.

### NVIDIA GTX 745, GTX 750 (and other Maxwell, Pascal, Volta cards)

The full guide is [nvidia.md](nvidia.md): driver, monitoring, limits and
what to expect from each card. In short:

- **NVIDIA's driver is the fast option.** The 580 series is the last
  branch that supports these cards: 590 and later drop them.
  `sudo scripts/01-install.sh --with-debs --nvidia` (or
  `scripts/08-nvidia.sh` on its own) installs the right one: 550 from
  Debian 13's `non-free`, `nvidia:580` through `ubuntu-drivers` on Ubuntu
  26.04, never the `-open` kernel modules (Turing and newer only), and pins
  apt below 590 so an upgrade cannot take the card away.
- **Mesa's open driver (nouveau + NVK)** needs no extra packages, but on
  these cards it stays at low boot clocks: often slower than the CPU path.
  Ubuntu 26.04's Mesa lists the card; Debian 13's Mesa 25.0 does not (NVK
  enables Maxwell to Volta from Mesa 25.1), so on Debian 13 there is no GPU
  path without NVIDIA's driver. `sdrdsp accel` says which case you are in.
- **CUDA is not shipped.** Current CUDA releases have dropped Maxwell, so
  CUDA would mean pinning an old toolkit. Vulkan reaches the same card with
  the normal driver, and also Intel, AMD and the Pi. If you install CuPy
  yourself (CUDA 12.x for these cards), `auto` tries it first
  ([acceleration.md](acceleration.md#trying-cuda-on-the-gtx-750)).

### Live images and CUDA

The live USB images (Debian 13 and Ubuntu 26.04, amd64 and arm64) ship
`sdrdsp-vulkan` built in, with the Vulkan loader and Mesa's drivers: Intel
(anv), AMD (radv), NVIDIA through nouveau/NVK, and lavapipe as a CPU
stand-in. An Intel or AMD GPU is used straight away; `sdrdsp accel` shows
what was found.

They carry neither NVIDIA's own driver nor CUDA, on purpose:

- sdrdsp needs no CUDA (its CUDA backend is optional, through a CuPy you
  install yourself), so the toolkit (several GB) would add nothing but
  size, and the images must stay under GitHub's 2 GiB limit per file.
- NVIDIA's driver is non-free and builds a kernel module (DKMS) for the
  running kernel, which then has to be signed for Secure Boot; neither fits
  an image that boots any PC.
- For a GTX 745 or 750, the Ubuntu 26.04 live image reaches the card
  through NVK (slowly, see above); the Debian 13 live image does not (its
  Mesa hides Maxwell from NVK) and runs on the CPU. For full speed, install
  to a disk and run `sudo /usr/lib/sdr-box/scripts/08-nvidia.sh` there
  ([nvidia.md](nvidia.md)). Add the package to your profile (`sdrbox profile
  export --package nvidia-driver-580` on Ubuntu) and every box set up from it
  gets it too ([storage-and-profiles.md](storage-and-profiles.md)).

### Raspberry Pi 4

Mesa's v3dv driver gives the Pi 4 Vulkan 1.2 with compute, and the `arm64`
package works there. The Pi only uses it when it runs the receivers itself,
that is a full install with `sdrdsp`. The SD-card images are edge nodes
([raspberry-pi.md](raspberry-pi.md)): they lend their radios to the PC over
SoapyRemote and run no DSP, so they do not include it. The Pi 3 has no
Vulkan compute.

## Choosing where it runs

| Mode | Multi-channel receivers use |
| --- | --- |
| `auto` (default) | the GPU if one passes the probe (CUDA through CuPy when installed, else Vulkan); without one, the numpy channelizer for receivers with 12 or more channels and GNU Radio's per-channel filters for fewer |
| `cuda` | CUDA through CuPy, else the numpy channelizer |
| `vulkan` | the GPU, else the numpy channelizer (and it says why) |
| `cpu` | the numpy channelizer: no GPU, and it beats per-channel filters with many channels |
| `off` | GNU Radio's per-channel filters, as before this feature |

Set it with `sdrdsp multi --accel MODE`, with `accel = "MODE"` at the top
of `receivers.toml` or in one `[[receiver]]`, or with `SDRDSP_ACCEL=MODE`.
`auto` uses the shared channelizer only for receivers with two or more
channels, and without a GPU only from 12 channels: below that, the
per-channel filters run on several cores at once and keep up as well or
better; above it they fall behind, because each channel filters the full
rate while the shared FFT costs the same for 1 or 100 channels.
`SDRDSP_FASTCONV_MIN=N` moves that line (`sdrdsp perf --areas dsp` shows
where it lies on your machine: compare the 8, 16 and 32 channel rows).

Other settings, all environment variables:

- `SDRDSP_VULKAN_DEVICE=N` picks device N from `sdrdsp accel` (default: a
  discrete GPU, then an integrated one).
- `SDRDSP_VULKAN_SOFTWARE=1` also accepts software Vulkan (lavapipe, which
  runs on the CPU). It is for tests: on a real box it is slower than numpy.
- `SDRDSP_VK_LIB=/path/libsdrdsp-vk.so` uses another build of the library.
- `SDRDSP_FASTCONV_MIN=N`: without a GPU, `auto` shares the CPU
  channelizer from N channels on one receiver (default 12).
- `SDRDSP_FFT_THREADS=N`: threads for the FFTs of the CPU channelizer and of
  the FM, DMR and TETRA scans (default: up to 4). They use scipy's FFT
  (single precision) when python3-scipy is installed, else numpy's.
- `OPENBLAS_NUM_THREADS=N`: threads of NumPy's math library. `sdrdsp` sets 1 unless the
  variable is set already: with NumPy from pip more of them only wait, each with a core busy
  ([#456](https://github.com/fantuznet/SDR-revival/issues/456)).

## When the GPU fails

The design follows the Vulkan work in
[recordbox](https://github.com/fantuz/recordbox): probe first, wait with
deadlines, and fall back to the CPU rather than stop.

- **Probe in a child process.** Listing devices and compiling kernels can
  enter a buggy driver. sdrdsp asks a child process, with a 20 s deadline,
  so a hang or crash there only means "no GPU".
- **Deadlines on every submission.** A batch that does not finish in 5 s
  marks the GPU unusable for the rest of the run.
- **No gap in the audio.** The CPU and GPU engines share their state: the
  last block of input and the block counter. When a GPU batch fails, the CPU
  recomputes that same batch and carries on from that sample. The receiver
  prints `GPU channelizer failed (...); continuing on the CPU` once.
- **Results are checked.** `sdrdsp accel` runs the same signal through both
  engines and compares them. A GPU that does not match within 1e-4 is
  reported, and `--require-gpu` exits 1. Non-finite output from the GPU also
  triggers the fallback.

## How it is built

| Part | What it does |
| --- | --- |
| `native/vulkan/sdrvk.c` | Plain Vulkan 1.0 host code: device choice, buffers, one recorded command buffer per plan, fences with deadlines |
| `native/vulkan/shaders/*.comp` | Four GLSL compute kernels: block loader (with window), radix-2 Stockham FFT pass, channel bin select × filter, power-spectrum sum. Compiled to SPIR-V at build time and embedded in the library |
| `sdrdsp/accel/plan.py` | The maths shared by both engines: FFT size, overlap, per-channel decimation and Kaiser filter, centre bin and leftover offset |
| `sdrdsp/accel/engine.py` | numpy engine, the block phase that makes the per-block mixers one continuous mixer, GPU-to-CPU fallback |
| `sdrdsp/accel/vulkan.py` | ctypes binding to the library |
| `sdrdsp/accel/block.py` | The GNU Radio block: one input, one output per channel, each at its own rate |

Each channel's centre is rounded to the nearest FFT bin (about 600 Hz at
10 MS/s). The receive chain after it shifts the remaining fraction of a bin
at the low rate, so channels land exactly where they were asked for. The
output equals a mixer, a 80 dB Kaiser low-pass and a decimator run on the
full-rate stream (`tests/test_accel.py` checks that sample by sample), with
the GPU matching the CPU to about 1e-7.

## Tests and CI

GitHub's runners have no GPU, so CI runs the GPU path on **lavapipe**,
Mesa's Vulkan on the CPU. That proves the kernels and the fallback are
correct on every system and architecture. It says nothing about GPU speed,
which still has to be measured on real cards ([#335](https://github.com/fantuznet/SDR-revival/issues/335)).

- **"GNU Radio flowgraphs" job (Debian 13, Ubuntu 26.04).** Builds the
  library, runs its C self-test, and runs `tests/test_accel.py` with
  `SDRDSP_REQUIRE_VULKAN=1`, so GPU tests fail instead of skipping.
- **"Vulkan GPU package" job (Debian 13 and Ubuntu 26.04 × amd64 and
  arm64).** Builds `sdrdsp-vulkan` with `scripts/ci/vulkan-test.sh`,
  installs it with apt, checks `sdrdsp accel`, runs the tests against the
  installed package and a multi-channel receiver on Vulkan, then purges.
- **`perf.yml`.** Adds "8/16/32 NBFM channels from 10 MS/s" rows for
  per-channel filters, the CPU channelizer and the Vulkan channelizer
  (lavapipe) on all four runners.

Build and test it yourself:

```sh
sudo apt install build-essential glslang-tools libvulkan-dev mesa-vulkan-drivers
make -C native/vulkan test                      # C self-test
SDRDSP_REQUIRE_VULKAN=1 SDRDSP_VULKAN_SOFTWARE=1 python3 -m pytest tests/test_accel.py
scripts/build-debs.sh --vulkan                  # adds dist/sdrdsp-vulkan_<v>_<arch>.deb
```
