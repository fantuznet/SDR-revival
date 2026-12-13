# Benchmarks: Debian vs Ubuntu, Intel vs ARM

How much radio can each machine handle, where does the time go, and what to
tune? `sdrbox perf` measures every part of the box with the same amount of
work everywhere. CI runs it on Debian 13 and Ubuntu 26.04, on x86-64 and
ARM64, and this page explains the numbers and what to do about them.

```sh
sudo sdrbox perf run                 # about two minutes; saved under /var/lib/sdrbox/perf
sudo sdrbox perf run --quick         # a fifth of the work
sdrbox perf compare a.json b.json    # Markdown table, the first file is the baseline
```

The dashboard's **Benchmarks** panel lists saved reports and compares them.
No radio is opened and nothing is transmitted.

## What is measured

| Area | Benchmarks | Why it matters |
| --- | --- | --- |
| stream | cu8/ci8/ci16 → complex float conversion; a pipe between two processes; the GNU Radio scheduler alone | Every sample from USB is converted before any DSP. Decoder stations are `rtl_fm \| decoder` pipes. |
| dsp | window + FFT + dB at 4096 and 65536 points; the real sdrdsp NBFM/WBFM/AM receivers at 2.4, 10 and 20 MS/s; 8 NBFM channels from one 10 MS/s stream | Spectrum, waterfall, OpenWebRX-style channelisers, `sdrdsp rx` and `multi` |
| decoders | sdrdsp signal and Morse events; multimon-ng and Dire Wolf on synthetic APRS packets (each must decode every packet) | Decoder stations and replays |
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

The CI table below shows how close the two systems come. Where they differ
by more than about 15 % on the same runner type, that is worth an issue.

## Intel vs ARM

The CI runners are 4-core x86-64 (AMD EPYC or Intel Xeon) and 4-core ARM64
(Neoverse N2). They are much faster than a Pi, so read the ARM column as
"what the code does on ARM", not "what a Pi 4 does". Run `sdrbox perf run`
on the Pi itself for its own numbers. [raspberry-pi.md](raspberry-pi.md)
gives the rule of thumb (Pi 4: a wideband radio up to about 10 MS/s, or a
few RTL decoders).

## Measured in CI

<!-- perf-results -->
The table is filled from the "perf comparison" artifact of the Benchmarks
workflow. Every pull request runs the quick version, and pushes to main and
a weekly run do the full one.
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
6. **One wideband radio, many channels** (`sdrdsp multi`, or OpenWebRX+) is
   cheaper than one radio per channel. In the "8 NBFM channels from one
   10 MS/s stream" row, the shared conversion and the first decimation are
   paid once.
7. **Keep the message store on the SSD**, not on an SD card. It writes
   thousands of decodes a second when batched. One decode per transaction,
   as a live feed writes them, is the slow path on slow media.
8. **Choose between Debian and Ubuntu for reasons other than speed**: the
   DSP is the same code. Ubuntu 26.04 lacks the SDR++ package and Debian
   needs contrib and backports (see [install.md](install.md)).

## Reproducing CI on your machine

```sh
sudo sdrbox perf run --label "i5 debian" --data-dir /srv/sdr
sdrbox perf compare /var/lib/sdrbox/perf/perf-*.json
```

`--data-dir` measures recording writes on the real data disk instead of
`/tmp`. Download the `perf-comparison` artifact from a Benchmarks run to
compare your box with the CI machines: its JSON reports go into the same
`compare` command.
