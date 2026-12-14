# System limits for an SDR box

Several radios streaming at once, decoders, recordings and a GPU push a
stock Linux install past a few of its defaults. `sdrbox tune` checks them
all and, on request, sets the optional ones:

```sh
sdrbox tune                          # every setting: OK / -- / n/a, current and wanted value, why
sdrbox tune --json                   # for scripts
sudo sdrbox tune apply writeback     # turn on a proposed setting (files under /etc)
sudo sdrbox tune revert writeback    # and off again
```

`sdrbox doctor` includes the same table. Nothing changes unless you run
`apply` or `revert`.

## On by default

Set by the packages and `04-workstation.sh`; `sdrbox tune` only checks them.

| Id | Setting | Value | Why | Set by |
| --- | --- | --- | --- | --- |
| `usbfs` | USB buffer limit | `usbfs_memory_mb` 0 (unlimited) | the 16 MB default starves an Airspy, HackRF and bladeRF streaming together | `/usr/lib/tmpfiles.d/sdr-box.conf` |
| `usb-autosuspend` | USB autosuspend | -1 (off) | a sleeping radio wakes with a reset and lost samples | same file |
| `net-buffers` | socket buffer ceilings | `rmem_max`, `wmem_max` 100 MiB | SoapyRemote from Pi edge nodes, rtl_tcp: tens of MB/s; only the ceilings move, the defaults stay | `/usr/lib/sysctl.d/60-sdr-box.conf` (new: before, only the Pi had it) |
| `cpu-governor` | CPU frequency governor | `performance` | frequency steps under bursty DSP load cause overflows | `CPU_PERFORMANCE=1` in `/etc/sdr-box.conf` |
| `zram` | compressed swap in RAM | active | headroom without a slow disk | `systemd-zram-generator` + `50-sdr-box.conf` |
| `service-limits` | `sdrbox.service` limits | `LimitNOFILE=65536`, `LimitRTPRIO=50` | many jobs, pipes and dashboard streams; lets a receiver ask for real-time priority (it is not forced) | the unit file |
| `gpu-persistence` | NVIDIA persistence mode | Enabled | no driver start-up per receiver, steady clocks | `sdrbox-gpu.service` ([nvidia.md](nvidia.md)) |
| `nvidia-pin` | NVIDIA driver kept below 590 | apt pin | 590+ drops Maxwell, Pascal and Volta | `08-nvidia.sh` |

## Proposed: on when you say so

Safe, but each is a choice with a cost, so they stay off until
`sudo sdrbox tune apply ID`.

| Id | What it writes | Gain | Cost |
| --- | --- | --- | --- |
| `rt-users` | `/etc/security/limits.d/95-sdr-box.conf`: group plugdev gets `rtprio 95`, `memlock` 512 MiB, `nice -10` | GNU Radio Companion, gqrx and SDR++ started by a person can use real-time scheduling (no "failed to enable realtime scheduling") | any plugdev member could starve the box; applies at next login |
| `writeback` | `/etc/sysctl.d/61-sdr-box-writeback.conf`: `vm.dirty_background_bytes` 64 MiB, `vm.dirty_bytes` 256 MiB | long IQ recordings (40-160 MB/s) are flushed in small steps instead of multi-GB bursts that stall receivers on a slow disk | slightly slower bulk copies |
| `irqbalance` | installs and starts `irqbalance` | interrupts of several USB controllers and the GPU spread over the cores | one more daemon |

`revert` removes the files it wrote (`irqbalance` is left installed; remove
it with apt if you want).

## Manual: kernel options and values

Printed with the exact steps, never applied, because they need a reboot or a
value only you can choose.

| Id | Setting | When |
| --- | --- | --- |
| `preempt-full` | `preempt=full` on the kernel command line | lower worst-case latency for audio and decoders; Debian 13 and Ubuntu 26.04 kernels switch at boot |
| `cstates` | `intel_idle.max_cstate=1` | only if USB overflows remain with the performance governor; costs 5-15 W at idle |
| `gpu-power-cap` | `SDRBOX_GPU_POWER_LIMIT_W` in `/etc/default/sdrbox-gpu` | a quieter, cooler card; Maxwell GeForce cards (GTX 745/750) have no settable limit |

## Considered and left alone

- **Locked memory for sdrbox**: nothing in the receive chain locks memory
  (libusb, SoapySDR, GNU Radio buffers, the Vulkan driver's host buffers),
  so the default is enough; `rt-users` covers interactive tools.
- **Swappiness**: with zram swap the kernel default works; raising it trades
  page cache for compressed RAM, which does not help recordings.
- **Huge pages, `isolcpus`, IRQ pinning by hand**: real gains need per-box
  measurement. Measure first with `sdrbox perf` and the overflow counters
  ([monitoring.md](monitoring.md)), then decide.
- **More radios than one USB controller carries**: no setting fixes that.
  `lsusb -t` in `sdrbox doctor` shows which radios share a controller;
  spread the fast ones (Airspy, HackRF, bladeRF) over separate controllers
  or add a PCIe USB card.
