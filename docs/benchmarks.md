# Benchmarks: Debian vs Ubuntu, x86-64 vs ARM64

Use `sdrbox perf` to check whether a machine can process a given sample
rate, how throughput changes with channel count, and what to tune next.
CI runs the same workloads on Debian 13 and Ubuntu 26.04 on x86-64 and
ARM64.

```sh
sudo sdrbox perf run                 # about two minutes; saved under /var/lib/sdrbox/perf
sudo sdrbox perf run --quick         # a fifth of the work
sdrbox perf compare a.json b.json    # Markdown table, the first file is the baseline
sdrbox perf show a.json              # one saved report as a table
sdrbox perf check a.json --baseline perf/baselines.json     # fail past the baseline
sdrbox perf baseline a.json --baseline perf/baselines.json  # record a new baseline
```

The **Benchmarks** panel on the dashboard's Lab page lists saved reports from
`--perf-dir` (default `/var/lib/sdrbox/perf`) and compares up to eight side
by side, the first one ticked as the baseline. It examines up to 10,000
directory entries and lists up to 200 of the newest reports found, with a
4 MiB limit per report and 32 MiB across each summary listing. It parses
a file again only when it changes. A partial listing means newer files
could be missing. Check directory permissions and archive older reports
outside the report folder. No radio is opened and nothing is transmitted.

## What is measured

| Area | Benchmarks | Why it matters |
| --- | --- | --- |
| stream | cu8/ci8/ci16 to complex float, a process pipe, the GNU Radio scheduler | Sample conversion and decoder pipelines |
| dsp | FFTs at 4,096 and 65,536 points, NBFM at 2.4, 10 and 20 MS/s, WBFM and AM at 2.4 MS/s, 8–32 NBFM channels at 10 MS/s | Spectrum, waterfall, channelizers, `sdrdsp rx` and `multi` |
| scans | One recording of a whole band read by the FM station, DMR and TETRA scans, with every sender found | The wait after pressing Scan |
| decoders | Signal and Morse events, multimon-ng and Dire Wolf on synthetic APRS packets | Decoder stations and replays |
| tx | Morse timing and rise time, APRS bit and tone accuracy, CW and NBFM flowgraphs at 2 and 4 MS/s, gadget path at 2 MS/s | Waveform timing, peak level, CPU demand and underruns with a simulated 50 ms output buffer |
| api | Loopback HTTP requests to status, search and metrics, including eight simultaneous status clients | Dashboard refresh and Prometheus scrapes |
| storage | Single and batched inserts, full-text search, counts and a recording write with `fsync` | Message storage and IQ recording |

A receiver processing 110 MS/s against a 10 MS/s target runs at **11×**
real time. GNU Radio schedules its blocks on multiple threads, so this
ratio describes the whole machine. Each report includes OS, kernel, CPU,
SIMD features, memory, Python, NumPy, GNU Radio, VOLK and container details.

## What each radio asks of the machine (theory)

| Radio | Sample rate | On the USB link | Recording (ci16) | Bus |
| --- | --- | --- | --- | --- |
| RTL-SDR (V3, NESDR) | 2.4 MS/s | 4.8 MB/s (8-bit) | 9.6 MB/s | USB 2 |
| Airspy R2 | 10 MS/s | 40 MB/s, 30 MB/s with `bitpack` (12-bit packed) | 40 MB/s | USB 2 |
| HackRF One | 20 MS/s | 40 MB/s (8-bit) | 80 MB/s | USB 2 (its ceiling) |
| bladeRF x115 | 40 MS/s | 160 MB/s (12-bit in 16) | 160 MB/s | USB 3 only |

- **USB 2** moves about 35–40 MB/s in practice on one link. On a USB 3
  (xHCI) controller each port of the computer is a link of its own, on a
  USB 2 (EHCI) controller all ports share one, and a hub always shares the
  link of its port. Several RTL sticks fit on one link. An Airspy at 10 MS/s and
  a HackRF at 20 MS/s do not. The HackRF alone already runs at the limit of
  USB 2. `sdrbox board` lists what shares a link
  ([hardware.md](hardware.md#two-airspys-on-one-computer)).
- **bladeRF** needs a USB 3 port. On USB 2 it is limited to a few MS/s.
- **Recording.** Add the recording rates of all simultaneous streams
  and check sustained writes with `sdrbox perf run --data-dir /srv/sdr` on the
  target volume. An SSD can help when an SD card cannot sustain the rate.
- **CPU.** Conversion, filtering and channelization share the processor.
  For a multi-channel receiver, measure the full chain at the desired
  input rate and channel count.

## Debian 13 vs Ubuntu 26.04

Compare distributions with the same CPU, workload and storage. The GitHub
runners can differ in processor model and system load. GNU Radio, VOLK and
NumPy select code paths at runtime, so a change in SIMD support alone can
change the results. Containers also share the host kernel. To measure USB
performance, run `sdrbox bench --together` with the radios attached.

## x86-64 vs ARM64

The ARM64 runners use Neoverse N2 cores. To size a Raspberry Pi installation,
measure on that board with `sdrbox perf run` and use the
[Raspberry Pi guide](raspberry-pi.md) for starting configurations.

## Measured in CI

<!-- perf-results -->
[Full benchmark run 50458705039](https://github.com/fantuznet/SDR-revival/actions/runs/50458705039)
on 2026-12-19 tested [commit 5417a61](https://github.com/fantuznet/SDR-revival/commit/5417a61251375f0041444a22e80971f5a31db5bf).
All four runners completed all 48 measurements. The figures below come
from their individual JSON reports, rounded for display. Each runner had
four virtual CPUs, GNU Radio 3.10.12.0 and kernel 7.0.0-1020-azure.

| Column | CPU | VOLK machine | Python | NumPy |
| --- | --- | --- | --- | --- |
| Debian x86 | AMD EPYC 7763 | `avx2_64_mmx_orc` | 3.13.5 | 2.2.4 |
| Ubuntu x86 | AMD EPYC 9V45 | `avx512dq_64_mmx_orc` | 3.14.4 | 2.3.5 |
| Debian ARM | Neoverse N2 | `neonv8_orc` | 3.13.5 | 2.2.4 |
| Ubuntu ARM | Neoverse N2 | `neonv8_orc` | 3.14.4 | 2.3.5 |

### What the numbers say

- **Channel count matters.** For 32 NBFM channels on one 10 MS/s input,
  sharing one CPU FFT improved throughput by 28–55% over per-channel
  filters across these runners. At eight channels both ARM runners were
  faster with per-channel filters. Without a suitable GPU, `auto` uses
  the shared CPU channelizer from 12 channels (`SDRDSP_FASTCONV_MIN`).
- **Both APRS decoders recovered all 60 synthetic packets** on every runner.
  The four simulated transmit paths recorded zero underruns on each
  runner. Physical reception, USB stability and RF output require separate
  tests on the box.
- **The x86 columns use different CPUs.** Their differences include the
  effects of AVX2 versus AVX-512, disk performance and runner load. A
  single run cannot establish an OS advantage or a change in performance
  since the [earlier quick benchmark](https://github.com/fantuznet/SDR-revival/blob/5417a61251375f0041444a22e80971f5a31db5bf/docs/benchmarks.md#measured-in-ci).

### Dashboard, storage and streaming

These are raw rates and latencies before any speed-index adjustment.
`(n×)` is the ratio to the workload's real-time target. For recording,
the reference rate is 160 MB/s (40 MS/s of complex 16-bit samples).

| Area | Benchmark | Unit | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- | --- | --- |
| api | GET status (dashboard refresh) | req/s | 816.8 | 1,539 | 697.4 | 748.2 |
| api | GET message search | req/s | 262.9 | 501.1 | 262.1 | 273.1 |
| api | GET Prometheus /metrics | req/s | 963.4 | 1,891 | 791.5 | 877.1 |
| api | GET status, 8 clients combined | req/s | 737 | 1,388 | 644.3 | 754.2 |
| storage | store one decode per transaction | msg/s | 6,298 | 4,814 | 5,100 | 3,874 |
| storage | store decodes in batches of 1000 | msg/s | 51,276 | 77,168 | 49,268 | 48,666 |
| storage | full-text search in 52,000 decodes | ms | 3.01 | 1.644 | 2.884 | 2.854 |
| storage | counts per kind and station | ms | 26.87 | 14.36 | 26.45 | 24.38 |
| storage | write a recording to the runner disk | MB/s | 580 (3.63×) | 201.8 (1.26×) | 207.3 (1.3×) | 315.9 (1.97×) |
| stream | convert cu8 to cf32 | MS/s | 689.6 (287.34×) | 2,038 (849.07×) | 899.8 (374.91×) | 1,225 (510.22×) |
| stream | convert ci8 to cf32 | MS/s | 762.2 (38.11×) | 2,783 (139.14×) | 1,114 (55.72×) | 1,705 (85.23×) |
| stream | convert ci16_le to cf32 | MS/s | 770.4 (19.26×) | 2,703 (67.58×) | 1,137 (28.42×) | 1,596 (39.91×) |
| stream | pipe between processes | MB/s | 1,571 (9.82×) | 2,323 (14.52×) | 1,745 (10.91×) | 1,770 (11.06×) |
| stream | GNU Radio source to sink | MS/s | 280.7 (7.02×) | 480.3 (12.01×) | 281.4 (7.04×) | 279.1 (6.98×) |
| stream | peak memory | MB | 145.7 | 150.5 | 142.5 | 149.1 |

### Receivers and channelizers

All multi-channel cases use a 10 MS/s input. The Vulkan path runs on the
CPU through Mesa lavapipe. It checks agreement with the CPU reference
without measuring the speed of a physical GPU.

| Area | Benchmark | Unit | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- | --- | --- |
| dsp | spectrum FFT 4096 points | MS/s | 59.3 (2.97×) | 127.6 (6.38×) | 61.49 (3.07×) | 68.15 (3.41×) |
| dsp | spectrum FFT 65536 points | MS/s | 52.12 (2.61×) | 101.5 (5.08×) | 49.92 (2.5×) | 56.48 (2.82×) |
| dsp | NBFM receiver at 2.4 MS/s | MS/s | 176.4 (73.49×) | 309.9 (129.14×) | 201 (83.75×) | 243.3 (101.37×) |
| dsp | WBFM receiver at 2.4 MS/s | MS/s | 72.63 (30.26×) | 136.8 (56.98×) | 68.73 (28.64×) | 59.97 (24.99×) |
| dsp | AM receiver at 2.4 MS/s | MS/s | 158.6 (66.09×) | 296.8 (123.66×) | 223.3 (93.06×) | 245.2 (102.17×) |
| dsp | NBFM receiver at 10 MS/s | MS/s | 252.3 (25.23×) | 434.7 (43.47×) | 319.6 (31.96×) | 332.5 (33.25×) |
| dsp | NBFM receiver at 20 MS/s | MS/s | 321 (16.05×) | 581.2 (29.06×) | 343.3 (17.16×) | 373.5 (18.68×) |
| dsp | 8 NBFM channels, per-channel filters | MS/s | 44.23 (4.42×) | 78.37 (7.84×) | 73.43 (7.34×) | 82.76 (8.28×) |
| dsp | 8 NBFM channels, shared CPU FFT | MS/s | 51.06 (5.11×) | 103.6 (10.36×) | 63.07 (6.31×) | 75.32 (7.53×) |
| dsp | 8 NBFM channels, software Vulkan | MS/s | 11.44 (1.14×) | 25.77 (2.58×) | 11.88 (1.19×) | 12.35 (1.24×) |
| dsp | 16 NBFM channels, per-channel filters | MS/s | 25.53 (2.55×) | 37.37 (3.74×) | 38.18 (3.82×) | 45.59 (4.56×) |
| dsp | 16 NBFM channels, shared CPU FFT | MS/s | 31.89 (3.19×) | 60.62 (6.06×) | 45.24 (4.52×) | 54.34 (5.43×) |
| dsp | 16 NBFM channels, software Vulkan | MS/s | 10.14 (1.01×) | 22.34 (2.23×) | 10.46 (1.05×) | 11.03 (1.1×) |
| dsp | 32 NBFM channels, per-channel filters | MS/s | 12.55 (1.25×) | 18.13 (1.81×) | 19.03 (1.9×) | 22.76 (2.28×) |
| dsp | 32 NBFM channels, shared CPU FFT | MS/s | 18.92 (1.89×) | 28.19 (2.82×) | 24.41 (2.44×) | 31.56 (3.16×) |
| dsp | 32 NBFM channels, software Vulkan | MS/s | 7.606 (0.76×) | 13.77 (1.38×) | 8.354 (0.84×) | 9.027 (0.9×) |
| dsp | Vulkan plan for 32 channels | MiB | 3.562 | 3.562 | 3.562 | 3.562 |
| dsp | Software Vulkan error vs CPU, 32 channels | ppm of peak | 0.256 | 0.256 | 0.22 | 0.22 |
| dsp | peak memory | MB | 285.6 | 352.7 | 261 | 344.7 |

### Decoders and simulated transmit paths

`[a/b]` counts packets decoded out of the packets sent. The transmit
benchmarks feed a stand-in radio. The timing rows show the size of the
worst timing error, except for the rise time itself.

| Area | Benchmark | Unit | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- | --- | --- |
| decoders | sdrdsp signal events on a 48 kS/s channel | × real time | 3,952 | 11,000 | 3,871 | 4,373 |
| decoders | sdrdsp morse events on a 48 kS/s channel | × real time | 2,818 | 7,539 | 2,881 | 3,253 |
| decoders | multimon-ng AFSK1200 (APRS) | × real time | 1,871 [60/60] | 3,806 [60/60] | 2,167 [60/60] | 2,522 [60/60] |
| decoders | Dire Wolf AFSK1200 (atest) | × real time | 75.29 [60/60] | 129.7 [60/60] | 89.43 [60/60] | 90.1 [60/60] |
| decoders | peak memory | MB | 265.9 | 270.9 | 263.4 | 269.6 |
| tx | CW keying edge error, worst over 13-30 wpm | µs | 10.28 | 10.28 | 10.28 | 10.28 |
| tx | CW key edge rise time (10-90 %) | ms | 2.918 | 2.918 | 2.918 | 2.918 |
| tx | APRS AFSK1200 bit timing at 48000 S/s | µs | 20.83 | 20.83 | 20.83 | 20.83 |
| tx | APRS AFSK1200 bit timing at 22050 S/s | µs | 22.68 | 22.68 | 22.68 | 22.68 |
| tx | tx-test CW at 2 MS/s | MS/s | 27.87 (13.93×) | 49.71 (24.85×) | 40.97 (20.49×) | 43.78 (21.89×) |
| tx | tx-test NBFM at 2 MS/s | MS/s | 28.39 (14.19×) | 51.02 (25.51×) | 39.55 (19.78×) | 42.81 (21.41×) |
| tx | tx-test CW at 4 MS/s | MS/s | 26.11 (6.53×) | 50.61 (12.65×) | 37.1 (9.28×) | 43.37 (10.84×) |
| tx | gadget transmit path at 2 MS/s | MS/s | 28.32 (14.16×) | 53.01 (26.51×) | 39.06 (19.53×) | 40.97 (20.48×) |
| tx | peak memory | MB | 133.6 | 182.1 | 129.9 | 184 |

### Buffer sizing (sdrdsp 0.5.0)

This historical comparison isolates the buffer change introduced in
0.5.0. The GNU Radio scheduler had to wake up every 0.4 ms for each 32 KiB
buffer at 10 MS/s. The source and first-stage filters now request about
20 ms of samples, bounded to 16 k–256 k items (`chains.buffer_items`).

The sandbox comparison used the same x86 machine and GNU Radio 3.10.9 for
both `sdrdsp perf --areas dsp` runs. Values are in MS/s.

| Chain | Before | After | Gain |
| --- | --- | --- | --- |
| NBFM receiver at 2.4 MS/s | 133 | 178 | 1.3× |
| WBFM receiver at 2.4 MS/s | 61 | 69 | 1.1× |
| AM receiver at 2.4 MS/s | 107 | 173 | 1.6× |
| NBFM receiver at 10 MS/s | 110 | 318 | 2.9× |
| NBFM receiver at 20 MS/s | 109 | 259 | 2.4× |
| 8 NBFM channels from 10 MS/s | 32.5 (3.3×) | 68.7 (6.9×) | 2.1× |

The following CI comparison uses the [PR 22](https://github.com/fantuznet/SDR-revival/pull/22)
quick run before the change and a full run after it. Each cell gives the
real-time factor before → after. Runner hardware and workload size also
vary between runs.

| Chain | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- |
| NBFM receiver at 2.4 MS/s | 54.7× → 125× | 58.9× → 100× | 41.6× → 90.3× | 40.7× → 104× |
| WBFM receiver at 2.4 MS/s | 37.1× → 48.0× | 36.0× → 46.4× | 24.0× → 28.8× | 20.9× → 24.1× |
| AM receiver at 2.4 MS/s | 54.5× → 104× | 60.3× → 100× | 40.8× → 81.1× | 43.7× → 106× |
| NBFM receiver at 10 MS/s | 17.6× → 26.9× | 19.5× → 32.6× | 11.8× → 27.3× | 12.2× → 35.9× |
| NBFM receiver at 20 MS/s | 8.73× → 20.1× | 8.87× → 22.4× | 6.92× → 18.1× | 7.73× → 19.0× |
| 8 NBFM channels from 10 MS/s | 2.81× → 7.60× | 2.79× → 6.21× | 2.93× → 7.60× | 2.90× → 10.0× |

At 10 MS/s, all four historical runs after the change processed eight
channels at over six times real time. A buffer of 262,144 complex float
samples takes 2 MiB per block.

### Shared CPU channelizer (sdrdsp 0.8.0)

The 0.8.0 full benchmark compared GNU Radio's per-channel filters with
the shared CPU FFT channelizer (`--accel cpu`, single-precision SciPy FFTs
on up to four threads). Each cell gives the real-time factor for one
10 MS/s input.

| Channels | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- |
| 8, per-channel | 4.41× | 6.23× | 7.70× | 7.83× |
| 8, CPU channelizer | 5.01× | 8.47× | 7.62× | 6.91× |
| 16, per-channel | 2.60× | 3.16× | 4.03× | 4.23× |
| 16, CPU channelizer | 4.05× | 5.59× | 5.37× | 4.38× |
| 32, per-channel | 1.26× | 1.54× | 2.09× | 2.20× |
| 32, CPU channelizer | 2.06× | 3.03× | 3.16× | 2.95× |

Before this change the CPU channelizer reached 3.7–5.1× at eight channels
and 1.3–2.2× at 32. The shared FFT avoids repeating the full-rate forward
transform for each channel. The cost of demodulation still grows with
channel count.

### Scans of a whole band

A scan for FM stations, DMR channels or TETRA carriers reads a short
recording of a whole band, so the wait after pressing Scan is the recording
plus the reading. These times are for the reading alone, on the same
four-core x86-64 machine with old and new code taking turns, best of two.
The scans report the same stations, channels and fields as before.

| Scan | Before | After |
| --- | --- | --- |
| FM stations: 3 s at 10 MS/s, 16 stations | 4.3 s | 2.1 s |
| DMR networks: 2.5 s at 10 MS/s, 32 channels | 4.8 s | 1.4 s |
| TETRA networks: 2 s at 2.048 MS/s, 4 carriers | 1.05 s | 0.8 s |

The time went into FFTs in double precision on one core, one block after the
other, and into a sync-word search that multiplied mostly by zero. Now
several blocks share the cores in single precision (`sdrdsp/fastfft.py`),
and the search reads one timing phase at a time.

The `scans` rows of `sdrbox perf` keep it that way: shorter recordings, the
same three scans, and a row fails when a scan gets much slower or misses a
sender. On the machine above the old code took 1.25 s (FM), 1.67 s (DMR) and
1.26 s (TETRA) for them, the new code 0.75 s, 0.47 s and 1.0 s.

<!-- /perf-results -->

## Suggestions

Measure before and after each change on the target machine.

1. **Run `volk_profile` once per machine**, as the user that runs sdrbox
   (`sudo -u sdr volk_profile`). VOLK can then choose kernels based on
   timing measurements for that CPU.
2. **Check the usbfs memory limit** with `sdrbox tune`. The packages set
   it to 0 (unlimited) by default. A low limit can cause dropped samples
   when several radios stream at high rates. See [system tuning](system-tuning.md).
3. **Use the `performance` CPU governor** while radios stream, and turn off
   USB autosuspend for the radios. Check the effect on `overflows` in
   `sdrbox bench` and `/metrics`.
4. **Decimate near the radio.** Pick the lowest sample rate that covers the
   band. Use `--channel` on recordings: a 200 kHz slice of a 20 MS/s stream
   is 1 % of the disk and of the replay time. On a Pi, use the Pi as a
   SoapyRemote node and do the wideband DSP on the i5.
5. **Spread radios across USB controllers**, not just across ports. Put the
   bladeRF on USB 3, the HackRF on its own USB 2 controller, and the RTL
   sticks together. `lsusb -t` shows the controllers.
6. **Use one wideband radio for many channels** (`sdrdsp multi` or
   OpenWebRX+). Keep the sample rate as low as the band allows. Compare
   per-channel filters with the shared CPU FFT on the target machine.
7. **Keep the message store on the SSD**, not on an SD card. It writes
   thousands of decodes a second when batched. One decode per transaction,
   as a live feed writes them, is the slow path on slow media.
8. **Choose between Debian and Ubuntu for reasons other than speed**: the
   DSP is the same code. Ubuntu 26.04 lacks the SDR++ package and Debian
   needs contrib and backports (see [install.md](install.md)).

## Regression guard

Every pull request runs the quick benchmarks on all four runners and holds
the signal side to [`perf/baselines.json`](../perf/baselines.json): one
entry per distro, processor, CPU feature level, VOLK profile and mode
(`debian-trixie-x86-64-x86-64-v4-quick`, ...).
The result's `guard` field selects a lower bound, an upper bound or a
two-sided tolerance. For signal benchmarks without an explicit guard,
`perfguard.py` defaults to a lower bound for real-time speed and an upper
bound for CPU use per channel.

| Kind | Examples | Fails when |
| --- | --- | --- |
| `min` | RX, channelizer, band scan, decoder and TX speed; packets decoded and senders found | Any packet or sender fewer. Speed below 60% of baseline by default, 50% for event decoders, 40% for whole-process decoders, 25% for the pipe and GNU Radio scheduler |
| `max` | CPU and memory costs | Above baseline by more than 60% for TX CPU, 80% for RX CPU per channel, 25% plus 40 MB for peak memory, or 10% for GPU plan memory |
| `max` | GPU channelizer error against CPU, CW key edge error, AFSK bit timing error, TX peak level and underruns | GPU error exceeds twice the baseline plus 5 ppm of peak. Other limits are the baseline plus 25 µs, 10 µs, 0.3 dB or zero extra underruns, respectively. |
| `exact` | CW rise time, baud and tone frequency, TX sample count, latency and carrier offset | Outside a two-sided tolerance around the baseline, such as ±0.2 ms for rise time or ±0.5 Hz for carrier offset |

The **machine speed index** comes from a fixed FFT and Python workload
timed during each run. The guard divides throughput by that index and
multiplies CPU cost by it. A failing check runs the benchmarks once more.
The better result for each metric counts.

The 8, 16 and 32 channel **software Vulkan** benchmarks (lavapipe, in
place of a GPU) follow neither that index nor any other number of the run.
Per unit of the index, Ubuntu's lavapipe is 1.5 times as fast on a Xeon
6975P-C as on an EPYC 7763. One baseline for every runner therefore failed
unchanged code on the slower ones
([#345](https://github.com/fantuznet/SDR-revival/issues/345)), and dividing
by the index would as well. So `software_vulkan` in the baseline file has
one row per processor model, not scaled by anything, with the median over
the runs named in it. A run is compared with the row of its own processor;
the 60% throughput floor and the 180% ceiling for CPU per channel are the
same as before. A processor that has no row yet is held to the slowest one
that has, per unit of the index, and the job summary says so.

The rows come from the logs of 290 quick runs between 24 and 26 December
2026, in which the Vulkan path did not change. Replayed through the guard,
those runs give:

| Software Vulkan rows | One baseline for all | Per processor | Processor not recorded |
| --- | --- | --- | --- |
| Unchanged code, runs that fail | 4 | 0 | 0 |
| A fifth slower, within the limit | 74 | 3 | 4 |
| Half the speed | 282 | 290 | 233 |

With the rows taken only from the earlier half of the runs, none of the
later 145 fails on unchanged code and all of them do at half the speed.

CPU benchmarks and hardware GPU measurements keep their normal scaling.
When a runner borrows a baseline from another CPU feature level or VOLK
profile, those speeds and costs still use each run's own index. The job
summary identifies the comparison and shows the baseline entry for reuse.

When a change makes something faster, or a number moves on purpose (a new
filter changes the latency, for example), record the new numbers: copy the
entry from each runner's job summary into `perf/baselines.json`, or
download the `perf-*` artifacts and run

```sh
sdrbox perf baseline perf-*.json --baseline perf/baselines.json
```

which keeps each number at its worst over the reports given, and the
software Vulkan ones at their median per processor. Rows of processors that
are not among the reports stay as they are. After a change that makes the
Vulkan path faster, or a new Mesa in the distribution, give it reports from
several runs, so that most processors get a new row. Push runs on
`main` and the weekly run do the full amount of work: they are checked
against `-full` entries when there are any and only report otherwise.

What the first numbers showed:

- Morse keying drifted: each element was rounded to whole samples on its
  own, so at 13 wpm (a dot is 4430.77 samples at 48 kS/s) the key edges
  wandered up to 96 µs from PARIS timing over a short message. Elements now
  end where the running total puts them: 10 µs worst, half a sample.
- The transmit flowgraphs lost part of the final silent block during
  resampling. A shortfall of 1,500 samples at 2 MS/s equals 0.75 ms.
  The guard checks the sample count separately from filter latency.

## Reproducing CI on your machine

```sh
sudo sdrbox perf run --label "i5 debian" --data-dir /srv/sdr
sdrbox perf compare /var/lib/sdrbox/perf/perf-*.json
```

Use `--data-dir` to measure writes on the recording volume. For a
comparison with CI, download the `perf-comparison` artifact from a
Benchmarks run. The table uses one primary report under `perf-out/` for
each platform, starting with Debian x86-64. Reports under `perf-rerun/`
are separate evidence for the regression guard. Pass the primary JSON files
to `sdrbox perf compare` with your baseline first.
For older runs where the combined artifact contains
only a heading, the individual `perf-<architecture>-<distribution>`
artifacts hold the original reports under `perf-out/`. Match full runs
with full runs and quick runs with quick runs.
