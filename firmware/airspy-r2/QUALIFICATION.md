# Airspy R2 reception and recovery trials

**Keep the only receiver on stock firmware.** This [source preview](README.md)
has no approved installation or recovery path. Its simulations cannot qualify
a physical receiver. Keep serials, original sectors and raw recordings private.

## Before a hardware session

The 32 KiB candidate runs in an emulator. **Physical testing of the
candidate is on hold.** Use the following checks to review existing
evidence without touching the radio.

| Check | Evidence needed before proceeding |
| --- | --- |
| Identify the unit | Confirm R2 model and board revision from existing records. A shared USB ID alone is inconclusive. |
| Separate startup faults | Keep the kernel timeline from each boot with the known clock connection and USB path. If enumeration fails, mark missing receiver data as unknown. |
| Establish normal reception | Keep stock version, host, driver, rate, format, duration and gaps for a known working run. |
| Prove the return path | Require a matching spare, a vendor-confirmed recovery route without application USB and a verified return to stock on that spare. |
| Review the candidate | Require the [RAM execution and persistence checks](NO_FLASH.md#evidence-required-before-considering-a-trial) and separate approval for the exact trial. |

If stock enumeration failed with the external reference connected, keep
that observation separate from any firmware comparison. A GPSDO lock
alone cannot establish what the receiver saw at startup. Leave the
clock, power and cables unchanged while reviewing the evidence.

## Establish the baseline

Use existing [stock rc10-6](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc10-6)
reports to describe the host, USB controller, driver, CPU load, received rate,
errors and gaps. Distinguish host queue drops from missing ADC samples. A
host callback can contain many device blocks. Zero driver drops and a good
average rate can coexist with short gaps.

| I/Q rate | Real ADC rate | Raw / packed payload | Time per 4,096 real samples |
| --- | --- | --- | --- |
| 2.5 MS/s | 5 MS/s | 10 / 7.5 MB/s | 819.2 µs |
| 10 MS/s | 20 MS/s | 40 / 30 MB/s | 204.8 µs |

The last column is the nominal time to fill an alpha.2 capture half. At
140 MHz the fast case allows 28,672 M4 clock cycles including interrupt
latency, bus stalls and copying. Compare the [simulations](README.md#reproduce-on-linux)
against their own expected bytes and event counts. An instruction count and
a schedule of ideal USB transactions cannot establish real timing margin.

## Inspect an offline trace

Run this synthetic example in the lab source directory. It needs only Python.

```sh
python3 -B observations.py <<'TRACE'
{"source":"simulated","iq_rate":10000000,"si5351c_read":[16,0,0,0]}
{"t_ns":0,"epoch":1,"sequence":1,"first_sample":0,"clock":{"t_ns":0,"reg0":0,"reg15":12,"gpsdo_locked":true,"measured_hz":10000000,"loss_count":0}}
{"t_ns":409600,"epoch":1,"sequence":2,"first_sample":8192}
TRACE
```

The independent marker reveals **4,096 missing real samples** between the
two blocks even though the DMA sequence advanced by one. The report flags
`marker_ahead_of_dma`. Coalesced interrupts could explain this result.
The trace alone cannot identify the cause.

For a saved trace use `python3 -B observations.py < trace.jsonl`. Supply
UTF-8 JSON Lines for one receiver boot. Limits are 1,024 bytes per line
including the newline, 4 MiB total and 16,384 blocks. Exit 2 indicates
invalid input. Exit 0 means the trace was parsed.

- The header requires `source` (`simulated` or `recorded`) and `iq_rate`
  (2500000 or 10000000). Optional `si5351c_read` holds four startup bytes.
  The second byte retains only CLKIN loss, 0 for external or 16 for crystal.
- Each row represents 4,096 delivered real samples. Supply nondecreasing
  host time `t_ns` and a positive stream `epoch` that increases on restart.
  Optional `sequence` counts observed DMA completions modulo 2³². Optional
  `first_sample` is an independent, unwrapped ADC sample index. Never
  manufacture it from arrival times, row numbers or the DMA counter.
  Neither marker is exported by the current USB stream.
- An optional `clock` snapshot needs Si5351C registers `reg0` and `reg15`
  and its own increasing `t_ns` on the same timebase. Use the oldest
  observation time. Include independent GPSDO lock (`gpsdo_locked`),
  measured input frequency (`measured_hz`) and `loss_count` only when
  available. Snapshots expire after two seconds or a stream change.
  Receiver selection and GPSDO evidence are reported separately.
  The independent frequency check accepts 10 MHz ±2 Hz as the lab
  tolerance. An in-range reading cannot prove continuous phase lock.
  Keep measurement uncertainty alongside the trace.

### Read the clock report

- `boot_selection` describes the requested path. `boot_clock_status`
  reports the first visible startup fault or `unknown` without startup
  reads. `no_fault_observed` covers only the retained flags. The second
  read discarded all bits except CLKIN loss. The third read precedes
  PLL reset. Only the last read checks PLL lock.
- `last_receiver` describes the current receiver snapshot.
  `crystal_input_lost` means the XTAL loss bit was set with the internal
  path selected. `external_input_lost` concerns CLKIN. The external path
  needs both PLLs, the internal path only PLL B.
- `reference_blocks` describes separate GPSDO evidence. A fresh lock
  report can coexist with a receiver input fault. Neither a missing
  snapshot nor an expired one establishes the state of the clock.

A null loss total means insufficient or conflicting evidence. Zero covers
only the intervals between supplied markers. It cannot exclude corruption
within a block or loss outside the trace. Preserve independent timing
evidence across trace boundaries during long trials.

## Future trial on a spare R2

1. Require separate hardware approval and a matching spare revision.
   Establish independent recovery with Airspy even when normal USB
   enumeration fails. Require a successful rehearsal and verify the stock
   sector, serial, calibration and reception after cold start. Stop on
   uncertainty. The offline model cannot restore a device.
2. Fix the host, USB path, cable, RF source, gain stages, AGC state, clock
   source, correction and temperature range. Keep bias power off. Leave
   GPSDO settings and cabling unchanged. Use only a previously qualified
   reference. Record firmware and driver hashes for each trial.
3. Compare at least five alternating stock and candidate pairs per rate
   and format. Separate normal reception from controlled host stalls.
   Predefine the stall threshold, stress schedule and observation window.
   Count stalled streams per trial, lost or repeated samples and time to
   valid data. Count failed restarts separately. Retain every run.
4. Record median and worst paired differences, instrument uncertainty,
   CPU load and USB errors. Require delivered rate within 0.5% over at
   least 60 seconds and no new gaps under normal load. Compare weak-signal
   SNR, noise floor, spurs and decoded messages. With a calibrated carrier
   require at least 10 dB SNR and absolute error at most 0.2 ppm with no
   increase over stock.
5. Evaluate phase separately. A shared frequency reference cannot prove
   simultaneous sampling or stable phase. Use a common known signal,
   characterise path delays and measure phase drift and jumps across
   restarts. A single sinusoid can hide whole-cycle slips.
6. Repeat on another USB controller, include a 24-hour run and repeat stock
   after rollback. Reject regressions or failed recovery. Report the result
   as inconclusive if stock never exhibits the target fault or improvement
   falls within baseline variation or measurement uncertainty.

Track physical evidence in [#536](https://github.com/fantuznet/SDR-revival/issues/536)
and recovery in [#541](https://github.com/fantuznet/SDR-revival/issues/541).
