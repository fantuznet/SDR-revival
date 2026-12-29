# Receiver firmware performance trials

**Keep stock firmware on the Airspy R2.** The [R2 source preview](../firmware/airspy-r2/README.md)
tests USB fault handling and reference-clock selection without hardware.
No candidate has passed a physical R2 performance test or a rollback drill.
The preview supplies no installable firmware and authorises no hardware writes.

## What could improve

| Receiver | First experiment | Evidence that would matter |
| --- | --- | --- |
| Airspy R2 | Count and recover from failed receive transfers at the standard rates | Fewer stalled streams, shorter gaps after a fault, unchanged RF performance |
| bladeRF x115 | Filter and decimate a narrowband channel in the FPGA | Lower USB traffic and CPU usage at the same usable channel width, stopband rejection and decoder success |
| HackRF One | Record receive overruns and retune settling time before changing buffer scheduling | Lower 99th-percentile time to valid samples, no increase in loss or front-end overload |

The useful limit depends on USB service latency, filtering, ADC resolution,
host scheduling and the application. A larger FIFO tolerates a short host
stall. It cannot sustain a stream faster than the bus can drain it. An
extra 40,000 free bytes at 40 MB/s buys at most one millisecond. Extra
queueing can also delay the first samples after retuning.

## Airspy R2 design review

The [stock release](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc10-6)
comes from `400818502ffe782d81d561122f3e4b73390564d7`. Its
[USB completion code](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/usb_queue.c#L217-L249)
can loop indefinitely on flagged transfer errors. This source observation
does not diagnose an R2 that fails to enumerate on a particular clock or
host. A streaming fix runs too late to fix an initial USB enumeration failure.

The [alpha.2 source preview](../firmware/airspy-r2/README.md) exercises
the M4 capture interrupt and M0 receive queue together on simulated
hardware. It waits for tuner setup and discards two possible startup
blocks. Two USB staging slots keep the ADC away from an active transfer.
In both raw and packed tests the host paused halfway through a read while
1,024 new blocks arrived with both slots full. The original bytes survived.
All 1,024 new blocks were dropped. A short transfer, error or unconfirmed
flush prevents further submissions until a fresh boot.

The extra copy and shorter raw transfers can reduce throughput. Interrupts
can coalesce and the simulator cannot measure actual sample loss or the
time available on a busy bus. Test both formats against stock before
drawing performance conclusions.

The [stock endpoint](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/airspy_m0/usb_endpoint.c#L46-L54)
uses one bulk IN descriptor. The [producer](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/usb_queue.c#L194-L207)
can wait for that slot. The [test model](../tests/test_airspy_usb_model.py)
bounds both waits. It drops a failed block instead of replaying a prefix
that might already have reached the host. It allows one restart before a
clean completion and requires a confirmed flush to reuse a stopped endpoint.
The deadlines use synthetic ticks. The test exercises the proposed policy,
without running the microcontroller code or modelling DMA timing.

The C preview leaves automatic restart to a later experiment. It retains
the stock [startup clock readings](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L471-L516)
for a debugger. Playback tests exercise the clock choice and calibration
branch using simulated register values. An external signal can change
after the selection. A future read-only query can only help after USB
enumeration succeeds.

### What can be learned before a hardware trial

With one receiver, leave it on the reviewed stock release. Keep any existing
stock captures and bench reports as a baseline. The [offline lab](../firmware/airspy-r2/README.md)
uses synthetic DMA registers, linked ARM handlers and a separate USB
schedule model. None of these tests boots a receiver.

The [buffer comparison](../firmware/airspy-r2/README.md#larger-buffers-and-sample-age)
estimates both lost samples and delivery delay. The
[qualification guide](../firmware/airspy-r2/QUALIFICATION.md) shows how to
analyse an offline block trace and distinguish host timing, ADC position,
receiver clock selection and independent GPSDO readings.

At 10 MS/s I/Q the ADC produces 20 million real samples per second. Each
alpha.2 block contains 4,096 real samples. That gives 204.8 µs between
blocks, or 28,672 core cycles at the nominal 140 MHz. GCC 14.2.1 emitted
code that took 6,263 instruction events for the raw handler and 13,954
for packed under Unicorn 2.1.4. Other compilers can produce different
counts. Branches, memory wait states, interrupts and competing DMA users
affect the actual cycle cost.

| 10 MS/s I/Q | Stock raw | Alpha.2 raw | Packed, both |
| --- | ---: | ---: | ---: |
| USB payload, decimal MB/s | 40 | 40 | 30 |
| Bytes per device transfer | 16,384 | 8,192 | 6,144 |
| Device completions per second, rounded | 2,441 | 4,883 | 4,883 |
| Full 512-byte packets per transfer | 32 | 16 | 12 |

Raw mode adds about 40 MB/s of M4 reads and 40 MB/s of M4 writes at
full rate. Stock packed mode already reads and rewrites the samples.
The [host library](https://github.com/airspy/airspyone_host/blob/v1.0.10/libairspy/src/airspy.c#L1828-L1863)
aggregates device transfers, so halving the raw block size need not double
application callbacks. The [ideal high-speed bulk ceiling](https://docs.kernel.org/usb/ehci.html)
of 13 packets per 125 µs is 53.248 MB/s. Other bus traffic, rearming the
single descriptor and host scheduling consume some of that margin.

Compare the two formats at 2.5 and 10 MS/s with a continuous timing marker
and the same receiver placement, gain and clock. Record service gaps and
host load with and without the other receivers sharing that USB controller.
The [host troubleshooting guide](https://github.com/airspy/airspyone_host/wiki/Troubleshooting)
and a [laptop power-state report](https://github.com/airspy/airspyone_host/issues/108)
illustrate why host conditions matter. A host drop counter alone cannot
observe ADC blocks that never reached USB.

The [libairspy start and stop sequence](https://github.com/airspy/airspyone_host/blob/229d5a5045b890621cd9cc200a19b1541c6021ae/libairspy/src/airspy.c#L1115-L1155)
enables RX before starting the I/O threads and stops the threads before
sending RX OFF. The linked M0 test models a reclaimed queue with the last
completion either observed or missing. A missing completion blocks restart
even after a late notification. No hardware drain is assumed. Test this
sequence explicitly before relying on unattended restarts. Also check
client compatibility with bias disabled. The [host bias helper](https://github.com/airspy/airspyone_host/blob/229d5a5045b890621cd9cc200a19b1541c6021ae/libairspy/src/airspy.c#L1823-L1826)
uses GPIO writes even for OFF. The lab disables raw GPIO commands and
accepts only OFF through the separate dedicated bias request.

### Why the existing community branch needs more work

An independent source review covered [firmware PR 27](https://github.com/airspy/airspyone_firmware/pull/27)
at `c0da065f4cc63814407384505cbba8a9106d09fe` and
[host PR 106](https://github.com/airspy/airspyone_host/pull/106) at
`82a3adf06fdd7d5ae69757b2e1a511949440e358`. Both were open at review.
The author reports over 24 hours of gapless 10 and 12 MS/s I/Q with
a 176 kB buffer. A [second tester](https://github.com/airspy/airspyone_firmware/pull/27#issuecomment-8084029085)
reports relief from a USB lockup. These reports concern a different
firmware branch. There is no verified physical result for SDR-revival
alpha.2 in the qualification record.

- The [DFU target](https://github.com/airspy/airspyone_firmware/blob/c0da065f4cc63814407384505cbba8a9106d09fe/airspy_rom_to_ram/Makefile#L52-L62)
  links for RAM. It does not by itself disable erase and write commands.
  The main and embedded cores are built separately. Disabling flash access
  can also remove access to the stored correction.
- The candidate changes watchdog and pin behaviour and inherits
  [different clock and tuner settings](https://github.com/airspy/airspyone_firmware/commit/3685715d6f229f685fee25e1ee1c7a2fcf989530).
  The [host library](https://github.com/airspy/airspyone_host/blob/82a3adf06fdd7d5ae69757b2e1a511949440e358/libairspy/src/airspy.c#L1148-L1153)
  can apply an environment override on open. A comparison would otherwise
  mix several causes.
- A 30 MS/s mode using 8-bit real samples is not 30 million complex I/Q
  pairs per second. Compare useful bandwidth, dynamic range, spurs and
  weak-signal decodes before deciding whether reduced precision helps.
- The stock [DFU batch script](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/airspy_rom_to_ram/dfuprog_airspy/dfuprog_airspy.bat)
  loads a programmer that writes persistent flash. The ROM USB ID
  `1fc9:000c` is shared. **Never use HackRF recovery for an Airspy.**

### Rollback rehearsal required before a candidate trial

The [vendor R2 diagram](https://airspy.com/downloads/AirSpy_NOS_R2_PinAssignment.jpg)
shows a physical boot selector. The [legacy recovery instructions](https://github.com/airspy/airspyone_firmware/wiki/Linux-how-to-flash-airspy-firmware)
describe a manual reflash. Confirm board revision and recovery materials
with [Airspy support](https://airspy.com/contact/) before scheduling any
trial. No automatic rollback exists for this preview. A program on the host
cannot switch a physical selector or reach an absent USB device.

The proposed automation stops at validation and reporting. After an
uncertain outcome preserve the original backup, require explicit independent
recovery and verify identity, bytes and calibration again after a cold boot.
The in-memory rehearsal cannot authorise a real operation.

1. Use a spare R2 of the same hardware revision. Verify an independent,
   model-specific recovery path with Airspy, including the case where
   normal USB enumeration fails. If this cannot be done, keep the trial
   off hardware. A backup by itself cannot recover an unreachable radio.
2. Save the stock version, board revision, serial, reference state, full
   affected sector, its SHA-256 and the separate raw correction record.
   Use `sdrbox firmware backup airspy` for a read-only capture. Keep a
   second copy away from the test machine. The existing
   [update safeguards](firmware.md#airspy-one-backups) cover normal USB
   operation. No experiment should change the clock source or bias tee.
3. Rebuild from clean sources in an isolated, pinned toolchain. Review the
   licence, both processor images, linker maps and USB command handlers.
   For a volatile trial, prove that no path can program or erase flash,
   including debug and boot paths. Prove the calibration still applies.
4. With separate hardware approval, demonstrate recovery to the same
   stock bytes, correction, serial and reception on the spare. Verify that
   a cold start removes a RAM image. Repeat after the trial. Stop on a
   mismatch. No automatic fallback write or repeated erase is appropriate.

## How to measure a gain

Keep the same host, cable, USB controller, driver and gain stages. Record
firmware and driver hashes, antenna path, reference, supply, temperature,
host CPU load and any clock override alongside each report. Keep full
serials and host names private. Use an idle receiver and check the station's
bias setting before opening it. A bench run uses configured device settings.

For an existing R2 named `airspy`, a receive-only stock run might be

```sh
sdrbox firmware status --offline
sdrbox bench airspy --freq 100M --rate 10M --seconds 60 --report-dir ./stock
```

Use the timestamped JSON file written under the report directory. With
two saved reports, run the following from the source checkout. Replace
the example filenames with the actual paths.

```sh
python3 scripts/compare-receiver-bench.py stock.json candidate.json
python3 scripts/compare-receiver-bench.py --check-r2 airspy stock.json candidate.json
```

The comparison runs offline and reads at most 1 MiB and 64 receiver entries
per file. It prints candidate minus stock and marks unavailable metrics
as `n/a`. A general comparison can show simulations and failures.
Exit 1 means a failed check or incomparable runs. Exit 2 means invalid input.

The optional R2 check requires two distinct, matching, non-simulated bench
runs with a reported serial and passing checks. The trial uses the
[advertised 24–1700 MHz range](https://airspy.com/airspy-r2/) even where
a driver accepts a wider range. It requires a 2.5 or
10 MS/s configuration, delivered rate within 0.5%, consistent sample
counts, the same gain stages and zero reported errors, overflows, timeouts
and loss. Run for at least 60 seconds, or 30 seconds with a calibrated
carrier. For the latter it requires at least 10 dB SNR and absolute clock
error at most 0.2 ppm without an increase over stock. Independently verify
reference lock. Some drivers cannot report all required fields.

**Exit 0 means the reports passed the selected checks.** It cannot verify
the actual installed firmware, model, reference lock, sample continuity
or rollback. Average rate can hide short gaps. The receiver bench uses
only an initial sample window for RF measurements. Record a continuous
independent timing or sequence reference and repeat RF measurements
throughout the run.

### Check the R2 reference

For a previously qualified external reference, check the physical R2
revision and the [level under load](clock-reference.md#checking-a-receiver-on-debian).
A receiver that fails to enumerate needs separate diagnosis. Do not
reconnect a suspect clock for this test.

Use a single receiver with `clock: external` and a matching `gpsdo.feeds`
entry such as `1: [airspy]`. Check the cable and the GPSDO serial against
the configuration. Save a fresh clock snapshot immediately before and
after the stock run. Use the same procedure for any separately approved
candidate trial, with different output files. Keep the raw reports private.

```sh
sdrbox clock --json > stock-before.json
sdrbox bench airspy --freq 100M --rate 10M --seconds 60 --report-dir ./stock
sdrbox clock --json > stock-after.json
```

To compare two existing trials offline, substitute the two actual bench
report paths in the final line.

```sh
python3 scripts/compare-receiver-bench.py --check-r2 airspy \
  --gpsdo stock-before.json stock-after.json candidate-before.json candidate-after.json \
  stock.json candidate.json
```

Each snapshot must be within 120 seconds of its side of the run. The
start time is estimated from completion time and elapsed stream duration.
The check requires the same receiver and Leo Bodnar clock, a live external
selection, unchanged GPSDO settings and firmware, the configured output
enabled at exactly 10 MHz, GPS and PLL
lock, and an unchanged loss counter within each pair. The LBE-1418 and
Mini supply that counter. An LBE-142x report without it is insufficient.
Cached readings, an input signal with the crystal still selected, and
ambiguous identities fail the check.

A loss counter can wrap or reset. Four observations cannot prove
continuous lock, phase coherence, correct physical wiring or a safe
signal level. Monitor the clock separately during a hardware trial.

### Proposed acceptance criteria

- Decide the primary outcome before the trial. For the R2 measure stalled
  streams per fixed set of receive faults and time until valid samples
  resume. Compare at least five alternating stock and candidate pairs at
  each supported rate. Repeat a stock run after rollback. If stock never
  exhibits the fault, report the result as inconclusive.
- Measure cold start, retune gaps, USB and ADC errors, CPU, noise floor,
  strong-signal blocking, spurious responses, weak-signal SNR and decoded
  messages from the same reference signal. Include both single-radio and
  [concurrent bench runs](bringup.md#steps-and-pass-marks). Repeat on
  independent USB controllers and include a 24-hour observation.
- Accept a change only when the primary improvement exceeds the variation
  between repeated stock runs and RF quality stays within the measured
  repeatability of the setup. Reject any new stalls, unexplained gaps,
  calibration drift, changed USB identity or failed recovery. Keep the
  original reports, distributions and all failed attempts.

## Other hardware

For the **bladeRF x115**, begin with a bit-exact software reference and
simulated FPGA filter. Test passband, alias rejection, clipping, timestamps
and FIFO pressure. The [Nuand API](https://github.com/Nuand/bladeRF/blob/35174c30b009cdb335800c411f3c14d45283f12b/host/libraries/libbladeRF/include/libbladeRF.h#L3179-L3203)
supports volatile FPGA loading. Check the [board, FPGA, FX3 and host library](firmware.md#which-fpga-image-the-pc-loads)
as a set. Confirm that the PC loads the original hosted image on restart.
A custom FPGA build requires the [appropriate Quartus tools](https://github.com/Nuand/bladeRF/blob/master/hdl/README.md).
The [x115 hardware validation](https://github.com/fantuznet/SDR-revival/issues/241)
remains separate from an FPGA performance trial.

For **HackRF One**, use [board-specific sources](https://github.com/greatscottgadgets/hackrf/blob/v2026.01.3/firmware/README)
and the [vendor recovery documentation](https://hackrf.readthedocs.io/en/latest/updating_firmware.html).
At 20 MS/s and two 8-bit components per sample, USB payload alone is
40 MB/s. Measure host scheduling and bus contention first. Keep the stock
One, Pro and PortaPack Mayhem targets separate. Never overwrite a PortaPack
installation to run this experiment. Leave amplification, bias and transmit
controls unchanged.
