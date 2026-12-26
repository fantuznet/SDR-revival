# Field checklist for clock, listener, TETRA and DMR tests

Use one copy per run. Steps labelled **0.20** need SDR box 0.20.0 or later.
Record the exact build tested. Mark each result **pass**, **fail**, **inconclusive** or
**not run**. Label simulated results separately. See [evidence levels](support-levels.md).
What is still open on real radios, for every part of the box, is in [Field tests](field-tests.md).

**Clock writes are on hold.** Keep output settings, firmware, antenna,
bias power and cabling unchanged. Do not interrupt an in-service reference.
Only run the station and radio checks on equipment reserved for the test.

| Record locally | Result |
| --- | --- |
| UTC start and end, OS, kernel, architecture | |
| Package versions, source revision if applicable | |
| Clock model, USB product ID, raw bcdDevice, firmware shown by each tool | |
| Radio, driver, gain, reference source and load | |
| Expected result, actual result, reproduction count | |

On Debian, use `dpkg-query -W sdr-box sdrbox sdrdsp` and `uname -srmo`.
Keep serials, USB paths, coordinates, backups, credentials and recordings
private. Share only the observations needed to reproduce the result.

## Review saved reports offline

On Linux, [field-report.py](../scripts/field-report.py) runs with Python 3.11+
and the standard library. It works with existing SDR box 0.20.0 and
lbgpsdo 0.4.7 exports. It reads local files only. No installation, device
access, network access or elevated privileges are needed.

1. In **System → Diagnostics report**, choose **Download hardware JSON**.
   Use [the saved observations](support-levels.md) from the same run.
2. Optionally include an existing classic or Mini `lbgpsdo report --json`
   export. For a new passive sample, first verify identity locally as in
   section 1 and close other readers. Save the output to a new private
   file. Keep settings backups and `detail` output out of the report.
3. For a [listener test](#3-keep-an-openwebrx-listener-connected), save one
   **Download listener report** export before the station change and
   another afterwards. Rename them locally to distinguish them.

From the checkout containing the script, substitute the saved file paths.
The first command needs only the hardware export.

```sh
python3 -I scripts/field-report.py sdrbox-hardware.json
python3 -I scripts/field-report.py sdrbox-hardware.json --clock clock.json \
  --listeners before.json after.json
```

Use regular local JSON files up to 64 KiB each. Exit 2 means the inputs
could not be processed. Exit 0 means a summary was generated. Physical
qualification always requires review.

| Review | Interpretation |
| --- | --- |
| GPSDO | Compare capture times, cached age, PLL, clock GPS flag and losses separately. The redacted reports cannot establish a shared identity. Do not infer receiver fix or output accuracy. |
| Airspy | A missing device or old probe cannot identify why USB enumeration failed. Correlate the affected boot's kernel timestamps with the stream timeout interval for [#115](https://github.com/fantuznet/SDR-revival/issues/115). Leave the wiring unchanged. |
| HackRF | `present` confirms an input signal only. Record any PortaPack indication separately. A sample rate or a clean log does not verify the reference. |
| OpenWebRX+ | An observed sequence records live removal, a hold with listeners, release or timeout and a restart request or command. Verify audio and service logs separately. Demo, rollover, no shared baseline, metrics gaps or extra events are inconclusive. |

Keep simulated runs separate. Inspect `truncated`, timestamps, age and
`null` fields before drawing conclusions. An empty history cannot anchor
a comparison, and identical event prefixes cannot rule out a service restart.
Review the summary before sharing it.

## 1. Read the reference on Debian

[Hardware #191](https://github.com/fantuznet/SDR-revival/issues/191) ·
[Lock disagreement #207](https://github.com/fantuznet/SDR-revival/issues/207) ·
[Telemetry #208](https://github.com/fantuznet/SDR-revival/issues/208)

- [ ] Use one clock and one reader at a time. Run `sdrbox gpsdo status`
  as the regular user. Confirm the expected model and identity locally.
  If the serial is missing, duplicated or unexpected, save the observation
  and stop. For `0000000000`, follow
  [clocks without a usable serial](clock-reference.md#leo-bodnar-gps-reference-clock).
  Record USB resets separately.
- [ ] For an LBE-1418, compare report 9 settings with an independent
  reading, ideally the vendor utility. Close one tool before opening the
  next. Record the configured outputs, drive and enable state before and
  after testing. Stop on any unexpected change.
- [ ] Record the GPS flag, PLL lock and loss counter independently. Check
  whether the dashboard and CLI agree at the same time. Raw USB `0x0117`
  appears as 1.17 in SDR box 0.19.1. A different display alone cannot
  establish a firmware change.
- [ ] On an LBE-1418 or Mini, try the passive **Spectrum & RF → Clock
  reference → Read satellites** or `sdrbox gpsdo telemetry`. An empty
  sample is possible on a healthy LBE-1418. Record it as unavailable.
- [ ] Skip this step under a passive USB policy.
  The optional `sdrbox gpsdo telemetry --ask` sends up to three receiver
  queries without changing settings. Use it only on a known compatible
  unit. Skip it on firmware 1.05. In **0.20** the dashboard also offers
  **Ask receiver once** on eligible clocks with editing enabled. Note the fix type, validity, satellites
  used and seen, or the reason no data was available. A decoded message
  can report an invalid fix. See [telemetry](bodnar-telemetry.md).
- [ ] Log the observed [reference at each radio](clock-reference.md)
  separately. A GPS fix, a PLL flag and a configured 10 MHz output cannot
  verify the signal at a radio. A PortaPack can supply its own clock.
  If already streaming, note EXT, PPK or HRF on its screen. Leave unknown
  values unknown. Do not reconnect an Airspy to investigate USB failures
  during this run.

## 2. Check the companion tools

[Desktop #10](https://github.com/fantuz/lbgpsdo/issues/10) ·
[Windows #17](https://github.com/fantuz/lbgpsdo/issues/17) ·
[Receiver controls #23](https://github.com/fantuz/lbgpsdo/pull/23)

Record Linux, Windows and macOS separately. Use the matching
[companion build](https://github.com/fantuz/lbgpsdo/releases) and
verify its checksum. Use a verified local
serial in place of `SERIAL`. Keep simulation off for physical checks.

- [ ] LBE-1418 or Mini. Record `lbgpsdo --version`, `lbgpsdo list`,
  `lbgpsdo status -s SERIAL --check` and
  `lbgpsdo detail -s SERIAL --json`. Keep the full output local.
  Compare settings again after closing the desktop app.
- [ ] If receiver queries are allowed, compare
  `lbgpsdo status -s SERIAL --receiver --check` with the previous check.
  A valid receiver fix can override the clock GPS flag in this second
  check. The PLL must still be locked. Record both results and any
  disagreement. Exit 0 means the selected check passed, 3 means unlocked.
- [ ] For a passive desktop check, first verify that `lbgpsdo-gui --help`
  lists `--passive`. If it does, start `lbgpsdo-gui --passive`. Check the
  title, status and disabled receiver and write controls. Older desktops
  can query the receiver at startup, so use the passive CLI on 0.4.7.
- [ ] If receiver queries are allowed, use a desktop build containing #23.
  Confirm the selected clock,
  output settings, loss counter and live GPS and PLL indications.
  The app can query compatible receivers automatically. On an LBE-1418
  with firmware 1.05, wait over a minute after detection. Both **Read
  receiver now** and **every minute** should be disabled and the age
  should say **not available on this clock**. On a supported clock the
  controls should be usable. Never unplug a live reference to test this.
- [ ] LBE-1420, 1421 or 1423. Use `lbe142x list`,
  `lbe142x status -s SERIAL --check` and
  `lbe142x detail -s SERIAL --json`. Check the numbered status report
  (0x4B) on Windows separately from the classic clock. Compare only
  [fields supported by that model](bodnar-142x.md). On Linux **0.20**,
  save a redacted [independent comparison](bodnar-comparison.md) with
  the companion tool.
- [ ] For a separate **simulated** desktop run, use
  `lbgpsdo-gui --smoke-test` or `lbgpsdo-gui --simulate fw105`.
  Keep real clocks disconnected from the simulator host. Simulation in
  the classic utility does not apply to the separate `lbe142x` CLI.

## 3. Keep an OpenWebRX+ listener connected

Passed on one box on 2026-12-26
([#204](https://github.com/fantuznet/SDR-revival/issues/204)). Repeat it after a
change of OpenWebRX+ or of the radios.

- [ ] Reserve two radios, A and B. Confirm **Live removal** is on and
  [listener hold](openwebrx-devices.md#fewer-restarts) is enabled.
  Check `stat -c '%U %a' /etc/sdrbox/openwebrx-login` for `sdr 600`.
  Leave the file contents private.
- [ ] Listen on A, record the start time and select **Free** on B.
  Expect a live removal message and continuous audio on A. Check
  `journalctl -u sdrbox-openwebrx-restart --since '10 minutes ago' --no-pager`
  against the test timestamps. There should be no restart during removal.
- [ ] Start B's station again while A is listening. Expect **Change held**.
  Disconnect the test listener. Verify one restart and B's return.
  In a separate isolated run, hold the listener to check the configured
  timeout (ten minutes by default). Record any interruption before the expected restart.
- [ ] In **0.20**, use **Download listener report** in the OpenWebRX+
  bridge and compare the [event sequence](openwebrx-devices.md) with
  the journal. A restart request alone cannot confirm that audio stopped.
- [ ] Restore the original station allocation. Log radio stream timeouts
  separately from bridge restarts.

## 4. Validate a TETRA recording before adding another protocol

[Real carrier #200](https://github.com/fantuznet/SDR-revival/issues/200) ·
[TETRA guide](tetra.md)

- [ ] Run **Decoders → TETRA networks → Self-test** for a synthetic baseline.
- [ ] Use an authorised TETRA test signal or recording. Select **Scan a
  recording** for a 3–4 second sample or **Monitor live** on an idle
  receiver, then stop it and confirm the radio is released. TETRAPOL
  cannot serve as a TETRA test source.
- [ ] Record gain, sample rate and reference evidence. Verify repeated
  synchronisation, the expected MCC/MNC and valid SYSINFO on the same
  carrier. Compare with an independent decoder where available.
- [ ] Check that the absolute difference from an independently established
  GPSDO reference is at most **0.5 ppm**. In **0.20**, use
  [tetra verify](tetra.md#compare-a-scan-with-an-independent-gpsdo-reading)
  with a saved scan to compare individual carriers. If the reference is unverified,
  report the frequency result as inconclusive. Keep only permitted
  broadcast metadata in the report.

## 5. Check the DMR monitor on a known repeater

[Known repeater #235](https://github.com/fantuznet/sdr-revival/issues/235) ·
[DMR guide](dmr.md)

This needs SDR box 0.21.0 or later.

- [ ] Run **Decoders → DMR networks → Run self-test** for a synthetic
  baseline.
- [ ] Record 3–4 seconds around an amateur DMR repeater while it is in
  use. Look up its frequency and colour code beforehand.
- [ ] Select **Find channels**. The repeater must appear at its frequency
  with the published colour code. Compare the busy time slot with a DMR
  radio.
- [ ] Record radio, gain, sample rate, level and readable share. Keep the
  recording private and report only these numbers.
- [ ] Press **Monitor** on the same radio with the repeater inside the
  slice, and let it run for an hour. The repeater must be in **Channels
  heard live** with the same colour code, and its call time must be
  plausible. Press **Stop** and confirm that the radio is released.

## Deferred tests

Clock writes, loss-of-signal tests, replugging and firmware changes need
a separate maintenance decision. Before approving a write, identify one
device and one supported change, isolate all downstream equipment, verify
termination, save a fresh backup and agree on recovery and independent
measurement. A future test must verify read-back, output behaviour, exact
restoration and lock recovery. Stop on any mismatch. No physical write or
recovery result follows from this checklist.
