# NVIDIA cards: GTX 745, GTX 750 and other Maxwell GPUs

The GPU accelerator ([gpu.md](gpu.md)) uses Vulkan compute, so a 2014
Maxwell card still helps: one shared FFT feeds every channel of a wide
receiver. This page is everything specific to NVIDIA, written for the
GeForce GTX 745 and GTX 750 (both the GM107 chip) and true for the other
Maxwell, Pascal and Volta cards too.

```text
  01-install.sh --nvidia ─► 08-nvidia.sh ─► driver 550 (Debian 13) or 580 (Ubuntu 26.04)
                                            + apt pin below 590, + Vulkan ICD, nvidia-smi
  boot ─► sdrbox-gpu.service ─► persistence mode (+ power limit, if the card has one)
  sdrdsp multi ─► Vulkan channelizer on the card ─(memory cap, timeout, error)─► CPU, no gap
  sdrbox serve ─► nvidia-smi every 15 s ─► /metrics sdrbox_gpu_*, health WARN/FAIL
```

## Which driver

| | Debian 13 | Ubuntu 26.04 |
| --- | --- | --- |
| NVIDIA driver | `nvidia-kernel-dkms` 550 from `non-free` | `nvidia:580` via `ubuntu-drivers` (`nvidia-driver-580`) |
| Vulkan for it | `nvidia-vulkan-icd` | `libnvidia-gl-580` (part of `nvidia-driver-580`) |
| Kernel module | built by DKMS; Secure Boot needs the DKMS key enrolled once | prebuilt and signed: Secure Boot just works |
| Without NVIDIA's driver | **no GPU**: Mesa 25.0 hides Maxwell to Volta from NVK | NVK lists the card, at boot clocks (slow) |

- **580 is the last branch for Maxwell, Pascal and Volta.** NVIDIA's 590
  and later do not load on them. Debian 13's own 550 supports them as well.
- **Never the open kernel modules on these cards** (`nvidia-open-kernel-dkms`,
  `nvidia-driver-580-open`): they need Turing (2018) or newer.
- **Kepler and older** (GTX 600/700 other than the 745/750/750 Ti) have no
  packaged NVIDIA driver on either release any more (470 is end of life).
  The script says so and installs nothing; NVK or the CPU it is.
- Debian's newer backports kernels can outrun what the DKMS module builds
  against. Stay on Debian 13's own kernel with NVIDIA's driver.

## Install

```sh
sudo scripts/01-install.sh --with-debs --nvidia    # Vulkan, sdrdsp-vulkan and the driver
# or, on a box already set up (from a checkout or the sdr-box package):
scripts/08-nvidia.sh --dry-run                     # the plan for this card and distribution
sudo scripts/08-nvidia.sh                          # add --headless when no monitor uses the card
sudo reboot
scripts/08-nvidia.sh --check                       # driver loaded, not -open, pinned, Vulkan sees it
sdrdsp accel                                       # GPU vs CPU check and speed
```

`08-nvidia.sh` reads the card from the PCI bus (`python3 -m sdrdsp.gpuinfo`)
and then:

- on Debian 13 enables `non-free` if needed and installs
  `nvidia-kernel-dkms`, the kernel headers, `nvidia-vulkan-icd`,
  `nvidia-smi`, `nvidia-persistenced` (and `nvidia-driver` for a desktop).
  With Secure Boot on, enrol the DKMS key once:
  `sudo mokutil --import /var/lib/dkms/mok.pub`, reboot, confirm it in the
  blue MOK screen.
- on Ubuntu 26.04 runs `ubuntu-drivers install nvidia:580` (headless:
  `nvidia-headless-580`, `nvidia-utils-580`, `libnvidia-gl-580`), and
  removes any `-open` modules that came along.
- writes `/etc/apt/preferences.d/sdr-box-nvidia-legacy` for Maxwell to Volta
  cards: NVIDIA packages of version 590 and up get priority -1, so no
  upgrade can replace a working driver with one that drops the card.
- enables `sdrbox-gpu.service`.

The live USB images carry no NVIDIA driver ([gpu.md](gpu.md#live-images-and-cuda)):
install to a disk and run the script there.

## What `sdrdsp accel` tells you

```text
Device 0: NVIDIA GeForce GTX 750  [discrete, Vulkan 1.4.312, driver 580.95.05, 2048 MiB]
GPU:      NVIDIA GeForce GTX 750 (GM107) at 0000:01:00.0, kernel driver nvidia
          512 cores, 1 or 2 GB GDDR5 (80 GB/s), 55 W; channelizer speed about 1x a GTX 750
          INFO: NVIDIA driver 580 is the last branch for Maxwell, first generation (2014): ...
          OK: NVIDIA driver 580.95.05 loaded
```

(an illustration of the layout; the numbers come from your card). It warns
when the open modules are loaded, when the driver is newer than the card
allows, when the driver is there but Vulkan does not see the card (missing
ICD package), and when Debian 13's Mesa hides the card from NVK.

## GTX 745 or GTX 750: what to expect

| | GTX 745 | GTX 750 | GTX 750 Ti |
| --- | --- | --- | --- |
| Chip | GM107 | GM107 | GM107 |
| Shader cores | 384 | 512 | 640 |
| Memory | 4 GB DDR3, 28.8 GB/s | 1 or 2 GB GDDR5, 80 GB/s | 2 GB GDDR5, 86.4 GB/s |
| Board power | 55 W | 55 W | 60 W |
| Channelizer speed (estimate) | about 0.35 x a GTX 750 | 1 | about 1.1 x |

The setup is identical: same chip family, same driver, same Vulkan path.
The speed differs because the channelizer's radix-2 FFT passes read and
write the whole block each pass, so they are limited by memory bandwidth
rather than shader count, and the GTX 745's DDR3 has about a third of the
GTX 750's bandwidth. These are estimates from the specifications; measure
with `sdrdsp accel --sweep` on the real card
([#335](https://github.com/fantuznet/SDR-revival/issues/335)).

It matters less than it sounds. Both cards run the channelizer for a
10 MS/s receiver well above realtime, and moving 80 MB/s of samples over
PCIe is trivial for either. With many channels the limit is the GNU Radio
demodulators after the channelizer, on the CPU, on both cards
([gpu.md](gpu.md#what-it-speeds-up-and-what-it-does-not)). The GTX 745's
4 GB is more room than the GTX 750's 1 or 2 GB, but sdrdsp needs little of
it (below).

## Benchmarking

```sh
sdrdsp accel --sweep          # GPU vs CPU channelizer for 8, 16, 32, 64 channels from 10 MS/s
sdrbox perf run --areas dsp   # the full DSP benchmark; the report names the GPU and driver
sdrbox perf compare a.json b.json
```

`sdrbox perf` reports carry the GPU model and driver version, so a run on a
GTX 745 and one on a GTX 750 compare side by side. Run them with the box
otherwise idle and the GPU in persistence mode (otherwise the first run
includes the driver start-up).

## Monitoring

`sdrbox gpu status` (any user) shows temperature, fan, load, memory
bandwidth use, memory, clocks, power and persistence:

```text
gpu0: NVIDIA GeForce GTX 750  driver 580.95.05  bus 00000000:01:00.0
  state P8, 41 C, fan 33%
  load 3%, memory bandwidth 1%
  memory 96 of 2048 MiB
  clocks core 135 of 1306 MHz, memory 405 MHz
  power n/a, limit n/a (cannot be changed on this card)
  persistence Enabled
```

`sdrbox serve` reads the same numbers every 15 seconds into `/metrics`
(`sdrbox_gpu_temperature_celsius`, `sdrbox_gpu_utilization_ratio`,
`sdrbox_gpu_memory_used_bytes`, `sdrbox_gpu_clock_hertz`,
`sdrbox_gpu_pstate`, ... see [monitoring.md](monitoring.md)) and into the
health checks: WARN from 83 °C, FAIL from 92 °C, WARN when 95% of the
memory is in use (new receivers then fall back to the CPU). Maxwell
GeForce cards report no power draw; those series are simply absent.
`sdrbox doctor` includes `sdrdsp accel` and `sdrbox gpu status`.

## Limits and capping

What the card itself allows on a GTX 745 or 750:

| Control | Maxwell GeForce | How |
| --- | --- | --- |
| Persistence mode (driver stays loaded) | yes | on by default: `sdrbox-gpu.service` (enables `nvidia-persistenced`, else `nvidia-smi -pm 1`) |
| Power limit | no (`[N/A]`) | `SDRBOX_GPU_POWER_LIMIT_W` in `/etc/default/sdrbox-gpu`, used on cards that offer one (Pascal and newer usually do), ignored with a note here |
| Locked or application clocks | no (Volta and newer) | not used |
| Thermal slowdown | built in, about 90-95 °C | watched by the health checks |

What sdrdsp caps itself, on any GPU:

| Setting | Default | Effect |
| --- | --- | --- |
| `SDRDSP_VK_MAX_MEMORY_MB` | a quarter of the card's memory | a receiver whose channelizer needs more runs on the CPU |
| `SDRDSP_VK_MIN_FREE_MB` | 64 | NVIDIA: with less free memory than this (plus the plan) a new receiver stays on the CPU |
| `accel = "cpu"` / `"off"` | `auto` | per receiver in `receivers.toml`: keep a receiver off the GPU entirely |
| GPU deadline | 5 s per batch | a hung GPU is dropped for the rest of the run; the CPU carries on with no gap |

After editing `/etc/default/sdrbox-gpu`, apply it at once with
`sudo sdrbox gpu apply` (what the service runs at boot).

Set the sdrdsp caps for every station in `/etc/default/sdrbox` (read by
`sdrbox.service`), for example `SDRDSP_VK_MIN_FREE_MB=256` when a desktop
runs on the same card.

How much memory is used: a channelizer plan itself is small (about 3 to
4 MiB for 8 to 64 NBFM channels from 10 MS/s, shown by `sdrdsp accel`).
More goes to each process's Vulkan context, typically some tens of MiB on
NVIDIA's driver, and to a desktop if one runs on the card. A 1 GB GTX 750
therefore holds many receivers; `sdrbox gpu status` shows the real total.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `sdrdsp accel`: "Vulkan probe ... no Vulkan GPU", card on nouveau, Debian 13 | Mesa 25.0 hides the card from NVK: `sudo scripts/08-nvidia.sh` |
| FAIL "open kernel modules are loaded" | `-open` driver on a pre-Turing card: rerun `08-nvidia.sh`, it removes them |
| FAIL "supports this card only up to branch 580" | a 590+ driver; the pin was missing. Install 580 (`ubuntu-drivers install nvidia:580`), keep the pin |
| driver loaded, "Vulkan does not see the card" | install `nvidia-vulkan-icd` (Debian) or `libnvidia-gl-580` (Ubuntu) |
| `nvidia-smi` works only after a while, receivers start slowly | persistence off: `sudo systemctl enable --now sdrbox-gpu` |
| module not loaded after a kernel update, Debian, Secure Boot | DKMS key not enrolled: `sudo mokutil --import /var/lib/dkms/mok.pub`, reboot |
| GPU slower than the CPU | nouveau/NVK at boot clocks, or lavapipe; compare in `sdrdsp accel`, set `accel = "cpu"` |

## Sources

- NVIDIA ends Maxwell, Pascal and Volta support after the 580 branch:
  [Tom's Hardware](https://www.tomshardware.com/pc-components/gpu-drivers/nvidia-to-axe-maxwell-pascal-and-volta-gpus-with-end-of-driver-support-580-series-drivers-will-be-the-last-to-support-gtx-900-and-1000-cards),
  [TechPowerUp](https://www.techpowerup.com/343612/nvidia-deprecates-geforce-gtx-900-series-maxwell-and-gtx-10-series-pascal-with-linux-590-driver).
- NVK enabled for Maxwell, Pascal and Volta from Mesa 25.1, at boot clocks:
  [Collabora](https://www.collabora.com/news-and-blog/news-and-events/nvk-enabled-for-maxwell,-pascal,-and-volta-gpus.html),
  [Mesa NVK docs](https://docs.mesa3d.org/drivers/nvk.html).
- Debian 13 ships `nvidia-graphics-drivers` 550.163.01 (also in
  trixie-backports): [backports uploads](https://backports.debian.org/uploads/trixie-backports/).
- Ubuntu 26.04 ships `nvidia-graphics-drivers-580` in restricted:
  [ubuntuupdates.org](https://ubuntuupdates.org/package/core/resolute/restricted/updates/nvidia-graphics-drivers-580).
