# Benchmarks: Debian vs Ubuntu, Intel vs ARM

How much radio can each machine handle, where does the time go, and what to
tune? `sdrbox perf` measures every part of the box with the same amount of
work everywhere. CI runs it on Debian 13 and Ubuntu 26.04, on x86-64 and
ARM64, and this page explains the numbers and what to do about them.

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
by side, the first one ticked as the baseline. It reads the newest 200
reports, each at most 4 MiB, and parses a file again only when it changes;
the panel says when older reports are left out. No radio is opened and
nothing is transmitted.

## What is measured

| Area | Benchmarks | Why it matters |
| --- | --- | --- |
| stream | cu8/ci8/ci16 → complex float conversion; a pipe between two processes; the GNU Radio scheduler alone | Every sample from USB is converted before any DSP. Decoder stations are `rtl_fm \| decoder` pipes. |
| dsp | window + FFT + dB at 4096 and 65536 points; the real sdrdsp NBFM/WBFM/AM receivers at 2.4, 10 and 20 MS/s; 8 NBFM channels from one 10 MS/s stream | Spectrum, waterfall, OpenWebRX-style channelisers, `sdrdsp rx` and `multi` |
| decoders | sdrdsp signal and Morse events; multimon-ng and Dire Wolf on synthetic APRS packets (each must decode every packet) | Decoder stations and replays |
| tx | Morse keying edges against PARIS timing (13–30 wpm) and their rise time; APRS AFSK1200 bit timing, baud rate and tone error; the real `tx-test` CW/NBFM and gadget transmit flowgraphs at 2 and 4 MS/s into a stand-in radio: samples out against the message length, latency, key edges after resampling, carrier offset error, peak level, speed, CPU per second of signal, time to first sample, longest stall, underruns of a radio draining a 50 ms buffer | What goes on air, and whether the computer can feed the HackRF or bladeRF without gaps |
| api | `GET /api/status`, message search, `/metrics`; one client and eight at once, against a real server on 127.0.0.1 | Dashboard refresh, Prometheus scrapes |
| storage | one decode per transaction, batches of 1000, full-text search, counts; writing a recording with `fsync` | The message store and IQ recording to the data disk |

Each number with **(n×)** is compared with what a live radio needs. For
example, "NBFM receiver at 10 MS/s: 11×" means that receiver runs 11 times
faster than an Airspy delivers samples. GNU Radio runs each block on its own
thread, so this counts the whole machine, not one core. Each report also
records the OS, kernel, CPU model, SIMD extensions, core count, memory,
Python, NumPy (and its BLAS), GNU Radio, the VOLK machine, the board, and
whether it ran in a container.

## What each radio asks of the machine (theory)

| Radio | Sample rate | On the USB link | Recording (ci16) | Bus |
| --- | --- | --- | --- | --- |
| RTL-SDR (V3, NESDR) | 2.4 MS/s | 4.8 MB/s (8-bit) | 9.6 MB/s | USB 2 |
| Airspy R2 | 10 MS/s | about 30 MB/s (12-bit packed) | 40 MB/s | USB 2 |
| HackRF One | 20 MS/s | 40 MB/s (8-bit) | 80 MB/s | USB 2 (its ceiling) |
| bladeRF x115 | 40 MS/s | 160 MB/s (12-bit in 16) | 160 MB/s | USB 3 only |

- **USB 2** moves about 35–40 MB/s in practice, per controller, not per
  port. Several RTL sticks fit on one controller. An Airspy at 10 MS/s and
  a HackRF at 20 MS/s do not fit together on the same one. The HackRF alone
  already runs at the limit of USB 2.
- **bladeRF** needs a USB 3 port. On USB 2 it is limited to a few MS/s.
- **Recording**: an SD card writes 10–40 MB/s, so on a Pi record to a USB
  SSD. A PC with an SSD gets hundreds of MB/s, so the disk does not limit
  it.
- **CPU**: an i5 core with AVX2 does several times the DSP work of a
  Cortex-A72 (Pi 4, NEON, 1.5–1.8 GHz), which in turn does about twice the
  work of the Pi 3's Cortex-A53. Raw conversion and pipes are rarely the
  limit. Channelisers at 10–20 MS/s are.

## Debian 13 vs Ubuntu 26.04

Both build GNU Radio 3.10, VOLK and NumPy from the same upstream sources,
with generic compiler flags. The heavy loops pick SIMD code at run time
(VOLK kernels, NumPy dispatch), so on the same CPU the DSP numbers should
match within the noise of a shared runner. Differences come from:

- **Python version** (Debian 13 ships 3.13). It shows in the API, storage
  and event-decoder numbers, which are Python code, not in GNU Radio blocks.
- **NumPy's BLAS** (OpenBLAS on both, possibly a different build). It shows
  in the FFT rows.
- **Kernel and its USB stack**. This does not show here, because no radio is
  opened. On real hardware, `sdrbox bench --together` measures it.

The CI table below shows how close the two systems come. Compare them on
the same CPU only: the x86 runners are not always the same model (the
"Machines" lines say which). Where the two systems differ by more than
about 15 % on the same CPU, that is worth an issue.

## Intel vs ARM

The CI runners are 4-core x86-64 (AMD EPYC or Intel Xeon, whichever the
runner gets) and 4-core ARM64 (Neoverse N2). They are much faster than a Pi, so read the ARM column as
"what the code does on ARM", not "what a Pi 4 does". Run `sdrbox perf run`
on the Pi itself for its own numbers. [raspberry-pi.md](raspberry-pi.md)
gives the rule of thumb (Pi 4: a wideband radio up to about 10 MS/s, or a
few RTL decoders).

## Measured in CI

<!-- perf-results -->
From the quick pass on [PR 22](https://github.com/fantuznet/SDR-revival/pull/22)
(2026-12-13, a fifth of the full work, 4-core runners). In the ratio
columns, above 1 means faster. For latencies (ms) the ratio is inverted, so
above 1 is still better. `(n×)` is the margin over one live radio of that
kind, and `[a/b]` counts packets decoded out of those sent.

| Area | Benchmark | Unit | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM | Ubuntu/Debian x86 | ARM/x86 (Debian) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| api | GET status (dashboard refresh) | req/s | 1,676 | 1,293 | 891 | 854 | 0.77 | 0.53 |
| api | GET message search | req/s | 590 | 470 | 343 | 332 | 0.80 | 0.58 |
| api | GET Prometheus /metrics | req/s | 2,200 | 1,586 | 955 | 944 | 0.72 | 0.43 |
| api | GET status, 8 clients at once | req/s | 1,577 | 1,096 | 845 | 809 | 0.69 | 0.54 |
| storage | store one decode per transaction | msg/s | 5,629 | 13,741 | 5,228 | 5,419 | 2.44 | 0.93 |
| storage | store decodes in batches of 1000 | msg/s | 106,454 | 89,160 | 66,984 | 61,348 | 0.84 | 0.63 |
| storage | full-text search in 10400 decodes | ms | 0.59 | 0.74 | 1.08 | 1.12 | 0.80 | 0.55 |
| storage | counts per kind and station | ms | 2.31 | 2.92 | 4.14 | 4.09 | 0.79 | 0.56 |
| storage | write a recording to the data disk | MB/s | 194 (1.21×) | 1,895 (11.8×) | 322 (2.01×) | 330 (2.06×) | 9.77 | 1.66 |
| stream | convert cu8 to cf32 | MS/s | 1,562 (651×) | 1,072 (447×) | 985 (410×) | 1,340 (558×) | 0.69 | 0.63 |
| stream | convert ci8 to cf32 | MS/s | 1,474 (73.7×) | 1,637 (81.9×) | 1,247 (62.3×) | 2,004 (100×) | 1.11 | 0.85 |
| stream | convert ci16_le to cf32 | MS/s | 1,477 (36.9×) | 1,495 (37.4×) | 1,247 (31.2×) | 1,769 (44.2×) | 1.01 | 0.84 |
| stream | pipe between processes | MB/s | 1,916 (12.0×) | 1,068 (6.67×) | 1,320 (8.25×) | 1,383 (8.64×) | 0.56 | 0.69 |
| stream | GNU Radio source to sink | MS/s | 370 (9.24×) | 481 (12.0×) | 237 (5.94×) | 239 (5.98×) | 1.30 | 0.64 |
| dsp | spectrum FFT 4096 points | MS/s | 103 (5.13×) | 91.3 (4.57×) | 51.0 (2.55×) | 67.9 (3.39×) | 0.89 | 0.50 |
| dsp | spectrum FFT 65536 points | MS/s | 71.3 (3.56×) | 53.1 (2.66×) | 40.0 (2.00×) | 54.4 (2.72×) | 0.74 | 0.56 |
| dsp | NBFM receiver at 2.4 MS/s (rtlsdr) | MS/s | 131 (54.7×) | 141 (58.9×) | 99.8 (41.6×) | 97.7 (40.7×) | 1.08 | 0.76 |
| dsp | WBFM receiver at 2.4 MS/s (rtlsdr) | MS/s | 89.1 (37.1×) | 86.3 (36.0×) | 57.6 (24.0×) | 50.2 (20.9×) | 0.97 | 0.65 |
| dsp | AM receiver at 2.4 MS/s (rtlsdr) | MS/s | 131 (54.5×) | 145 (60.3×) | 97.9 (40.8×) | 105 (43.7×) | 1.11 | 0.75 |
| dsp | NBFM receiver at 10 MS/s (airspy) | MS/s | 176 (17.6×) | 195 (19.5×) | 119 (11.8×) | 122 (12.2×) | 1.11 | 0.68 |
| dsp | NBFM receiver at 20 MS/s (hackrf) | MS/s | 175 (8.73×) | 177 (8.87×) | 138 (6.92×) | 155 (7.73×) | 1.01 | 0.79 |
| dsp | 8 NBFM channels from one 10 MS/s stream (airspy) | MS/s | 28.1 (2.81×) | 27.9 (2.79×) | 29.3 (2.93×) | 29.0 (2.90×) | 0.99 | 1.04 |
| decoders | sdrdsp signal events on a 48 kS/s channel | x realtime | 10,477 | 7,570 | 4,195 | 4,257 | 0.72 | 0.40 |
| decoders | sdrdsp morse events on a 48 kS/s channel | x realtime | 9,326 | 6,870 | 3,794 | 3,914 | 0.74 | 0.41 |
| decoders | multimon-ng AFSK1200 (APRS) | x realtime | 1,861 [12/12] | 1,931 [12/12] | 1,416 [12/12] | 1,579 [12/12] | 1.04 | 0.76 |
| decoders | Dire Wolf AFSK1200 (atest) | x realtime | 150 [12/12] | 84.2 [12/12] | 87.9 [12/12] | 88.6 [12/12] | 0.56 | 0.59 |

| Column | Machine |
| --- | --- |
| Debian x86 | Debian 13, Python 3.13.5, AMD EPYC 9V45 (Azure), VOLK avx512cd |
| Ubuntu x86 | Ubuntu 26.04.1, Python 3.14.4, Intel Xeon 6975P-C (AWS), VOLK avx512dq |
| Debian ARM, Ubuntu ARM | Neoverse N2 (Azure Cobalt), NEON + SVE2, VOLK neonv8 |

All four run GNU Radio 3.10.12.0 and kernel 7.0.

### What the numbers say

- **Debian vs Ubuntu, on the same hardware (the ARM pair):** the receive
  chains, decoders and API are within about 10 % of each other, which is
  the noise of a shared runner. Ubuntu's newer NumPy is faster at raw
  conversion (ci8 +60 %) and at small FFTs (+33 %). Debian is ahead on
  wideband FM (+15 %). Python 3.13 vs 3.14 makes no difference to the
  Python parts (API, store, sdrdsp events). The choice of distribution does
  not decide how many radios the box can run.
- **The x86 pair is not a fair Debian vs Ubuntu test.** GitHub gave Debian
  an AMD EPYC and Ubuntu an Intel Xeon. Their differences (DSP ±10 %, API
  and Python decoders −25 % on the Xeon, disk results that differ ten
  times) follow the machine, not the OS. Run both systems on your own i5
  for a fair test.
- **ARM vs x86:** a Neoverse N2 core gives 65–80 % of the x86 speed in the
  GNU Radio chains (VOLK has good NEON kernels) but only 40–55 % in Python
  code (API, store, sdrdsp's own event decoders). A Pi 4's Cortex-A72 is
  several times slower than an N2, so use these columns for the shape of
  the gap and `sdrbox perf run` on the Pi for its own numbers.
- **Every machine has room for the radios one at a time.** The slowest
  receive chain (NBFM at a HackRF's 20 MS/s) still runs about 7× faster than
  real time on ARM. Conversion and pipes have 30–600× margin. multimon-ng
  and Dire Wolf decode every packet at more than 80× real time.
- **The weak spot was many channels from one wide stream.** 8 NBFM
  channels from 10 MS/s reached only about 2.8× real time, the same on all
  four machines. That sameness was the clue: the limit was not the CPU but
  the GNU Radio scheduler. Each block's default output buffer is 32 KiB
  (4,096 complex samples, 0.4 ms at 10 MS/s), so at MS/s rates the
  scheduler wakes every block thousands of times a second and the fan-out
  to 8 channels spends its time waking threads. Since 0.5.0 sdrdsp sizes the
  buffers of sources and first-stage filters to about 20 ms of samples
  (`chains.buffer_items`, 16 k to 256 k items). The table above predates
  that change; see [Buffer sizing](#buffer-sizing-sdrdsp-050) for the
  before/after numbers. A polyphase channelizer was also tried and was
  slower than eight translating filters with large buffers.

### Buffer sizing (sdrdsp 0.5.0)

Same machine (sandbox x86, GNU Radio 3.10.9), `sdrdsp perf --areas dsp`,
MS/s, before and after:

| Chain | Before | After | Gain |
| --- | --- | --- | --- |
| NBFM receiver at 2.4 MS/s | 133 | 178 | 1.3× |
| WBFM receiver at 2.4 MS/s | 61 | 69 | 1.1× |
| AM receiver at 2.4 MS/s | 107 | 173 | 1.6× |
| NBFM receiver at 10 MS/s | 110 | 318 | 2.9× |
| NBFM receiver at 20 MS/s | 109 | 259 | 2.4× |
| 8 NBFM channels from 10 MS/s | 32.5 (3.3×) | 68.7 (6.9×) | 2.1× |

On the four CI machines (full Benchmarks run on the change, real-time
factor, before → after; columns as in the table above):

| Chain | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- |
| NBFM receiver at 2.4 MS/s | 54.7× → 125× | 58.9× → 100× | 41.6× → 90.3× | 40.7× → 104× |
| WBFM receiver at 2.4 MS/s | 37.1× → 48.0× | 36.0× → 46.4× | 24.0× → 28.8× | 20.9× → 24.1× |
| AM receiver at 2.4 MS/s | 54.5× → 104× | 60.3× → 100× | 40.8× → 81.1× | 43.7× → 106× |
| NBFM receiver at 10 MS/s | 17.6× → 26.9× | 19.5× → 32.6× | 11.8× → 27.3× | 12.2× → 35.9× |
| NBFM receiver at 20 MS/s | 8.73× → 20.1× | 8.87× → 22.4× | 6.92× → 18.1× | 7.73× → 19.0× |
| 8 NBFM channels from 10 MS/s | 2.81× → 7.60× | 2.79× → 6.21× | 2.93× → 7.60× | 2.90× → 10.0× |

ARM gains the most: with the scheduler overhead gone, a Neoverse N2 now
matches x86 on the receive chains.

The more samples a second, the bigger the gain. Each buffer costs at most
256 k × 8 bytes = 2 MB of RAM per block, a few MB per job.

### Shared CPU channelizer (sdrdsp 0.8.0)

Many NBFM channels from one 10 MS/s stream, real-time factor on the four
CI machines (full Benchmarks run on the change): GNU Radio's per-channel
filters against the shared FFT channelizer on the CPU (`--accel cpu`,
scipy FFTs in single precision on up to 4 threads).

| Channels | Debian x86 | Ubuntu x86 | Debian ARM | Ubuntu ARM |
| --- | --- | --- | --- | --- |
| 8, per-channel | 4.41× | 6.23× | 7.70× | 7.83× |
| 8, CPU channelizer | 5.01× | 8.47× | 7.62× | 6.91× |
| 16, per-channel | 2.60× | 3.16× | 4.03× | 4.23× |
| 16, CPU channelizer | 4.05× | 5.59× | 5.37× | 4.38× |
| 32, per-channel | 1.26× | 1.54× | 2.09× | 2.20× |
| 32, CPU channelizer | 2.06× | 3.03× | 3.16× | 2.95× |

Before this change the CPU channelizer was 3.7–5.1× at 8 channels and
1.3–2.2× at 32. Per-channel filters cost a full-rate filter per channel;
the shared FFT costs the same for 1 or 100 channels, so it pulls ahead as
channels grow: from about 8 on x86 and 16 on ARM. Without a GPU, `auto`
switches to it from 12 channels (`SDRDSP_FASTCONV_MIN`). At 32 channels the
32 demodulators after the channelizer are the limit, not the filtering.
The "GPU" rows of these runs are lavapipe (Vulkan on the CPU) and say
nothing about a real GPU's speed.

<!-- /perf-results -->

## Suggestions

These hold whatever the numbers say, from most to least effect:

1. **Run `volk_profile` once per machine**, as the user that runs sdrbox
   (`sudo -u sdr volk_profile`). VOLK then uses the fastest kernel of this
   CPU instead of a generic guess. This speeds up the filters and the FM
   demodulators in every GNU Radio job, on Intel and especially on ARM.
2. **Lift the usbfs memory limit** (`usbcore.usbfs_memory_mb=0` on the
   kernel command line, or 1000). The default 16 MB drops samples with an
   Airspy, a HackRF or a bladeRF at full rate, and more so with several at
   once. The Pi image already does this. Do the same on the PC.
3. **Use the `performance` CPU governor** while radios stream, and turn off
   USB autosuspend for the radios. Both remove the dropouts that show up as
   `overflows` in `sdrbox bench` and in `/metrics`.
4. **Decimate near the radio.** Pick the lowest sample rate that covers the
   band. Use `--channel` on recordings: a 200 kHz slice of a 20 MS/s stream
   is 1 % of the disk and of the replay time. On a Pi, use the Pi as a
   SoapyRemote node and do the wideband DSP on the i5.
5. **Spread radios across USB controllers**, not just across ports. Put the
   bladeRF on USB 3, the HackRF on its own USB 2 controller, and the RTL
   sticks together. `lsusb -t` shows the controllers.
6. **One wideband radio, many channels** (`sdrdsp multi`, or OpenWebRX+)
   saves USB bandwidth and radios. Since sdrdsp 0.5.0, 8 channels from a
   10 MS/s Airspy run 6–10× faster than real time on the CI machines,
   x86 and ARM. Each channel still filters the full-rate stream, so the
   cost grows with the number of channels: keep the radio's rate as low as
   the band allows.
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
Each sdrdsp result says how it may move (its `guard` field):

| Kind | Numbers | Fails when |
| --- | --- | --- |
| speed | realtime factor of every RX chain, channelizer, decoder and TX chain | below 60 % of the baseline (50 % or 40 % for millisecond-short and whole-process decoder runs, 25 % for the kernel pipe and the GNU Radio scheduler alone) |
| cost | CPU cores per channel (RX), per second of signal (TX); peak memory per area; GPU memory of a 32-channel plan | above the baseline plus 60 % (TX CPU), 80 % (RX CPU per channel), 25 % + 40 MB (memory), 10 % (GPU plan) |
| exact | CW key edge error and rise time, AFSK bit timing, baud and tone error, TX samples out, latency through the filters, carrier offset error, peak level, underruns, GPU-vs-CPU channel error | further from the baseline than a fixed amount (for example 25 µs for key edges, 0.5 Hz for the carrier, 0.3 dB for the peak, no underrun at all) |

Speeds and CPU costs are first divided (or multiplied) by the run's
**machine speed index**, a fixed FFT and Python workload timed in the same
run, so a slower runner is not read as a slower change. A failing check
runs all benchmarks once more and the better of the two runs counts. A
runner that lands on another CPU level than recorded is compared with the
entry of the same runner and mode, speeds scaled by the speed index. The
job summary shows every number against its baseline and ends with the
baseline entry of the run.

When a change makes something faster, or a number moves on purpose (a new
filter changes the latency, for example), record the new numbers: copy the
entry from each runner's job summary into `perf/baselines.json`, or
download the `perf-*` artifacts and run

```sh
sdrbox perf baseline perf-*.json --baseline perf/baselines.json
```

which keeps each number at its worst over the reports given. Push runs on
`main` and the weekly run do the full amount of work: they are checked
against `-full` entries when there are any and only report otherwise.

What the first numbers showed:

- Morse keying drifted: each element was rounded to whole samples on its
  own, so at 13 wpm (a dot is 4430.77 samples at 48 kS/s) the key edges
  wandered up to 96 µs from PARIS timing over a short message. Elements now
  end where the running total puts them: 10 µs worst, half a sample.
- The transmit flowgraphs end about 0.4 ms (1500 samples at 2 MS/s) early:
  the resamplers drop their last partial block. Every message ends with
  0.3–0.5 s of silence, so nothing on air is lost; the guard keeps it from
  growing.

## Reproducing CI on your machine

```sh
sudo sdrbox perf run --label "i5 debian" --data-dir /srv/sdr
sdrbox perf compare /var/lib/sdrbox/perf/perf-*.json
```

`--data-dir` measures recording writes on the real data disk instead of
`/tmp`. Download the `perf-comparison` artifact from a Benchmarks run to
compare your box with the CI machines: its JSON reports go into the same
`compare` command.
