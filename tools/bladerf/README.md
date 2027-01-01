# bladeRF Classic + XB-200 bench guide

Receive only · Linux · x40 or x115 · Leo Bodnar 10 MHz on J71

Run the commands below from `tools/bladerf` in the source tree. Use an output path outside the checkout for field data. Start with `inspect` while the radio is idle. For a paired run, leave the same safely conditioned reference present throughout. The operator selects the J71 mode separately between phases. This avoids moving cables, cycling power or changing leakage between measurements.

## 1. Prepare the bench

- Keep **J62 physically disconnected** whenever the XB-200 is fitted, even for RF bypass. Never feed 10 MHz to J62. Expansion and SMB use a shared driver.
- With power off, fit the stacked boards. Connect antenna to RXANT J12 and a short 50 Ω SMA jumper from RXIF J3 to the lower bladeRF RX J53. Leave TX ports unused. For custom filtering, bridge RXFILT-ANT J9 to RXFILT J8 with a suitable filter or jumper. The built-in banks need no bridge.
- Connect directly to USB 3. Stop OpenWebRX+, CLI, scheduled probes and any other radio clients. Check station configuration for startup actions before opening any radio tool. Use an ordinary user with USB access. Store reports in a private directory.
- You need Python 3.11+, NumPy, a C compiler at `/usr/bin/cc`, libbladeRF 2.5 or later and its development headers, plus the CLI for manual inspection. Typical Debian/Ubuntu packages are `python3-numpy build-essential libbladerf-dev bladerf`. The live helper builds in an executable temporary directory. Allow at least 100 MB of temporary storage and 512 MB of free RAM. On a noexec /tmp, point TMPDIR at a private executable directory you own.
- Confirm normal installation, firmware and the correct hosted image first. For x115 the expected filename is `hostedx115.rbf`. Opening the board can cause standard libbladeRF volatile FPGA initialization from an installed image. The script has no flash, image loader, TX, trim, SMB setter or tamer setter calls. It shadows ordinary libbladeRF configuration with a comment-only file via BLADERF_SEARCH_DIR. No station configuration is edited. Run only on a trusted installation.

### Offline first

```sh
python3 qualify_bladerf.py demo --out "$HOME/bladerf-example"
python3 -m unittest -v test_qualification
```

The demo only needs Python and NumPy. The tests compile against the installed headers and link to mock_radio.c without the radio library. Never use a synthetic report for hardware sign-off.

### Inventory without streaming

Find the full serial locally with `bladeRF-cli -p`. Use a fresh directory for each inventory or baseline. The script checks the full serial on open and writes a shortened fingerprint in the report.

```sh
mkdir -p "$HOME/bladerf-results"
read -r -p 'Full 32-digit hex serial > ' SERIAL
python3 qualify_bladerf.py inspect --serial "$SERIAL" --out "$HOME/bladerf-results/inventory"
```

Read `$HOME/bladerf-results/inventory/report.md`. A SuperSpeed link alone gives no sustained throughput result. Inspect reads both modes from one handle, does no tuning or XB initialization, and stops on an unsafe J62 mode or a failed probe. No need for a connected GPSDO here.

## 2. Manual electrical gate

**Do this before making a J71 connection.** If you cannot confirm any item, stop at inventory. Software cannot measure a logic waveform or determine physical clearance.

1. Check the exact Bodnar model, selected output, 10 MHz square wave, enable, drive setting, GPS fix, GPS lock and PLL lock. Where supported use the separate read-only `sdrbox gpsdo status`. If flags conflict, holdover is possible or lock cannot be checked, postpone the paired test.
2. Use a dedicated, correctly terminated source branch and a compatible logic buffer or level converter for **1.8 V logic**. Confirm termination for the source and converter. Do not assume J71 is a 50 Ω terminator. Never connect raw Bodnar CMOS, a 3.3 V bus or a fixed pad alone. No drive-current setting guarantees safe voltage.
3. Scope the receiver end **before mating**, using the intended cable, grounding and equivalent input load. Check DC levels and edges, startup and shutdown, ringing, undershoot, overshoot and measurement margin. The complete excursion must stay **within 0–1.8 V** and meet valid input logic levels. Record worst-case minimum and maximum relative to pin 2. A peak-to-peak reading alone is insufficient.
4. With power off, verify the pin 1 mark and clearance. On the lower six-pin header use **J71 pin 2 ground and pin 1 conditioned signal**. Avoid adjacent supply pins. Prevent driving an unpowered FPGA. Recheck J62 is open. Power up in a safe sequence, confirm stability and warm up both devices. Keep this feed present during both measurements.
5. Confirm the target carrier independently. Use a stable, identifiable, unmodulated reference of known frequency and error bound, independent of this GPSDO. Avoid 10 MHz harmonics, receiver spurs, traffic, drifting beacons and FM/DAB channel centers. Check that the tone is genuinely received and disappears when the antenna path is isolated in a separate safe check. Do not generate or transmit a test signal.

## 3. Record the pair

With streaming stopped, use a serial-specific CLI session for manual selection where necessary. Consult the [reviewed J71 procedure](../../docs/bladerf.md#add-a-gps-reference-on-j71). Read `print smb_mode` and `print vctcxo_tamer`. J62 input overrides the tamer for source interpretation. Output is also a stop condition with this stack. Disabled or Unavailable is accepted at open. Unknown blocks acquisition. After XB initialization the driver must report Unavailable.

**Before** — confirm J71 tamer Disabled. Close the CLI. Pick a known RF carrier, gain, source uncertainty including drift, and tolerance. This example uses shell prompts for an existing carrier in the 144–148 MHz bank. There is no assumed local reference.

```sh
read -r -p 'Independent carrier in integer Hz > ' HZ
read -r -p 'Carrier name and verification method > ' SOURCE
read -r -p 'Worst-case source uncertainty in Hz > ' UNC
python3 qualify_bladerf.py before --serial "$SERIAL" --out "$HOME/bladerf-results/pair01" \
  --carrier-hz "$HZ" --source "$SOURCE" --uncertainty-hz "$UNC" \
  --filter 144 --gain 30 --limit-ppm 0.10
```

| Filter argument | Supported nominal RF | Receive path |
| --- | --- | --- |
| 50 | 50–54 MHz | XB-200 mixer, 6 m bank |
| 144 | 144–148 MHz | XB-200 mixer, 2 m bank |
| 222 | 222–225 MHz | XB-200 mixer, 222 MHz bank |
| custom | 1–299 MHz | XB-200 mixer, J9–J8 required |
| bypass | 301–3700 MHz | Native RF through XB-200 bypass, including 70 cm |

These are conservative script limits. Verify actual filter passband and choose a tone away from its edges. A bypass result cannot qualify the mixer. Use separate pairs per path. The manual prompt `xb 200 enable` requests normal libbladeRF expansion initialization for that handle. This reserves the shared expansion driver and initializes switches. Only RX0 is streamed. Live runs set volatile RX frequency, rate, bandwidth, manual gain and path. They leave the final RX settings in place. No automatic source switching, GPSDO programming or recovery is attempted.

**After** — only after a complete baseline, with the feed stable, manually select the 10 MHz tamer in the idle CLI. Verify mode and close the CLI. Wait for observed settling, record elapsed time in the notes, confirm GPS and PLL again and keep everything else unchanged. The program never selects the mode. A 1 PPS reading is recognized for inventory and rejected for this 10 MHz comparison.

```sh
python3 qualify_bladerf.py after --serial "$SERIAL" --out "$HOME/bladerf-results/pair01"
```

Read `$HOME/bladerf-results/pair01/report.md`. Keep the private session JSON unchanged between phases. Failed after-runs may be retried against a still-valid baseline. Start fresh for changed conditions or completed pairs. Repeat pairs over time to check reproducibility. When finished, with streaming stopped, manually return the tamer to Disabled before removing the reference. Power down safely before changing wiring.

## 4. Interpret the report

- **USB** uses the project's 10 MS/s for 60 s by default, or a 10 s screen with `--quick`. Full length is 600 million complex samples, 2.4 GB of payload counted in memory, 40 MB/s nominal excluding metadata and USB framing. Actual delivered rate includes stream startup. Each read checks status, actual count and FPGA timestamp continuity. The duration guard is 95% of target through 115% plus 5 seconds. Any reported overrun or gap stops the run. Payload throughput says nothing about the reference frequency.
- **Carrier** uses two center frequencies 125 kHz below and above nominal at 2 MS/s. Each four-second IQ recording skips its first second and supplies three one-second Hann FFTs with a log-parabolic peak fit. The search spans ±5 kHz around the expected signed offset. Clipping, a weak peak, competitors within 12 dB outside the central nine bins or more than 3 Hz spread invalidate the run. A strong unrelated tone can still fool an estimator. Confirm source identity independently.
- **Decision** uses median indicated RF minus nominal RF and signed ppm relative to nominal. The after-run absolute error plus guard must meet the chosen limit. The drop in absolute error must exceed both guards combined. Each guard adds supplied source uncertainty, 2 Hz engineering allowance and maximum deviation from the median. A target below this resolution is inconclusive. The default 0.10 ppm is an adjustable bench criterion, not a manufacturer specification. An already accurate baseline can yield no resolved change.
- **Evidence** distinguishes GPSDO indicators, receiver mode, and observed frequency accuracy. Even a successful pair provides bounded evidence only over the observation window. It cannot prove continuous GPS discipline, absolute traceability, receiver lock or phase alignment. Retained VCTCXO trim and temperature drift can bias comparisons.
- **Exit codes** are 0 for a completed inventory, baseline, demo, template or improving pair, 3 for a complete pair outside the target or inconclusive, and 1 or 2 for invalid input or failure. Inspect the report for any stopped phase. Each helper has a combined 64 KiB diagnostic limit. Compilation has 45 seconds and acquisition has twice the USB test length plus 90 seconds. Session input is limited to 64 KiB. The two temporary IQ files occupy 64 MB in total and are removed when the run exits normally or raises an exception. Review free-text notes and diagnostics before sharing.

## Remaining work for issue #11

[PR #230](https://github.com/fantuznet/SDR-revival/pull/230) introduced the Classic clock probe. See the [cabling guide](../../docs/bladerf.md) and [clock interpretation](../../docs/clock-reference.md). The [project device check](../../scripts/02-check-devices.sh) uses a native 433.92 MHz default for bladeRF. This kit tunes the selected reference path and checks timestamps through the native API.

The kit leaves the installation checks, doctor, project device check and OpenWebRX+ to the operator. Record the actual 6 m, 2 m and 70 cm receive observations separately for [issue #11](https://github.com/fantuznet/SDR-revival/issues/11). No transmission test is included.

Hardware references include Nuand's [tamer warning](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___v_c_t_c_x_o___t_a_m_e_r.html), [Classic schematic, sheet 3](https://www.nuand.com/bladerf.pdf#page=3), [SMB restrictions](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___s_m_b___c_l_o_c_k.html), [SMB readback implementation](https://github.com/Nuand/bladeRF/blob/master/host/libraries/libbladeRF/src/driver/smb_clock.c) and [XB-200 implementation](https://github.com/Nuand/bladeRF/blob/master/host/libraries/libbladeRF/src/expansion/xb200.c).
