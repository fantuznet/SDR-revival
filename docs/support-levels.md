# Support and qualification levels

SDR box separates **implemented** from **physically qualified**. A program can
compile, pass simulated transport tests and still need adjustment for a real
radio, USB controller, driver or antenna. The levels below make that evidence
visible instead of treating every code path as equally proven.

## Evidence levels

| Level | Meaning | Evidence |
| --- | --- | --- |
| Implemented | Code, configuration and documentation exist | review and static checks |
| Simulated | Unit, property or integration tests exercise synthetic devices or recordings | reproducible CI run |
| Packaged | Installation, upgrade and basic execution pass on a named operating system and architecture | package/image CI artifact |
| Recorded signal | A real captured signal passes through the relevant decoder path | recording provenance and test result |
| Physical device | The named hardware, firmware, driver, OS and operation have been tested | qualification record |
| Endurance | The physical configuration completes the stated duration and load without unacceptable loss or recovery failure | dated soak report and thresholds |

“Implemented” is not a promise that a physical combination has been tested.
Green **qualified** wording is reserved for a recorded physical result.
Qualification belongs to the exact device revision, firmware, driver, host,
OS/kernel and operation in the record. It is useful evidence for nearby
combinations, not an automatic guarantee for them.

## Current project evidence

[Field tests](field-tests.md) names single points that were seen to work on a real radio, with
the day and what was seen, and those that nobody has tried. The dashboard shows the same list.

This table is a project snapshot, not a permanent compatibility promise. The
[hardware bring-up milestone](https://github.com/fantuznet/SDR-revival/milestone/1)
and linked records are authoritative for physical results.

| Area | Implemented | Simulated / CI | Physical qualification |
| --- | --- | --- | --- |
| sdrbox controller and dashboard | implemented | Linux and Windows tests; simulated radios and browser tests | in progress |
| Debian 13 / Ubuntu 26.04 packages | implemented | clean install, upgrade and purge in containers | initial Debian 13 host operation; full workstation record pending ([#8](https://github.com/fantuznet/SDR-revival/issues/8)) |
| Live USB images | implemented | build and configuration checks; boot in QEMU, on amd64 also install | boot, installer and device records required |
| Raspberry Pi images | implemented | build and image-configuration checks, first boot on an emulated Pi 3 | Pi 3/4 boot, thermal and USB records required ([#324](https://github.com/fantuznet/SDR-revival/issues/324)) |
| Windows setup program and zip | implemented | build; install, update and uninstall; headless smoke tests; the driver step on a made-up device; aircraft on made-up signals | initial Windows 11 record with one RTL-SDR (setup, update, driver, sensors, FM, live spectrum, changing stations, an hour of aircraft, a Debian box on the Fleet page); ships, APRS, a run over days and the other radios required ([#336](https://github.com/fantuznet/SDR-revival/issues/336)) |
| RTL-SDR paths | implemented | synthetic/recorded paths in CI | initial Debian 13 evidence; complete [#9](https://github.com/fantuznet/SDR-revival/issues/9) and [#13](https://github.com/fantuznet/SDR-revival/issues/13) |
| Airspy R2 paths | implemented | synthetic/recorded paths in CI | initial Debian 13 evidence; complete [#10](https://github.com/fantuznet/SDR-revival/issues/10) and [#13](https://github.com/fantuznet/SDR-revival/issues/13) |
| [Airspy HF+](airspy-hf.md) paths | implemented | simulated radios; the driver is built and loaded in CI | never tried on a real one; required ([#563](https://github.com/fantuznet/SDR-revival/issues/563)) |
| [SDRplay RSP](sdrplay.md) paths | implemented | simulated radios; the driver cannot be built in CI, because it needs SDRplay's closed program | never tried on a real one; required ([#572](https://github.com/fantuznet/SDR-revival/issues/572)) |
| [RTL-SDR Blog V4 and HackRF Pro](more-radios.md), their wider range | implemented | simulated radios | never tried on real ones; required ([#573](https://github.com/fantuznet/SDR-revival/issues/573), [#574](https://github.com/fantuznet/SDR-revival/issues/574)) |
| HackRF One paths | implemented | simulated RX/TX guard tests | initial Debian 13 receive and 10 MHz clock evidence; of transmitting only test packets at the lowest gain ([#637](https://github.com/fantuznet/SDR-revival/issues/637)); complete [#12](https://github.com/fantuznet/SDR-revival/issues/12), [#124](https://github.com/fantuznet/SDR-revival/issues/124) and [#13](https://github.com/fantuznet/SDR-revival/issues/13) |
| bladeRF x115 paths | implemented | simulated RX/TX guard tests | initial Debian 13 receive evidence ([FPGA images](firmware.md#which-fpga-image-the-pc-loads), [TETRA](tetra.md), [DMR](dmr.md)); complete [#11](https://github.com/fantuznet/SDR-revival/issues/11), [#124](https://github.com/fantuznet/SDR-revival/issues/124) and [#13](https://github.com/fantuznet/SDR-revival/issues/13) |
| GPU receive (Vulkan) | implemented | results compared with the CPU on a software GPU | no real card measured yet ([#335](https://github.com/fantuznet/SDR-revival/issues/335)) |
| Direction finding (TDOA) | implemented | simulated recordings and nodes | no real fix yet ([#334](https://github.com/fantuznet/SDR-revival/issues/334)) |
| Multi-radio operation | implemented | simulated concurrency and fault tests | partial host evidence; complete [#8](https://github.com/fantuznet/SDR-revival/issues/8) and [#13](https://github.com/fantuznet/SDR-revival/issues/13) |

## Decoders on real signals

What the radios of one Debian 13 box received in December 2026, counted in its
message store: live runs only, no simulated or replayed ones, and nothing near
the box's own test transmissions. These are first receptions, not
qualification records: antenna, gain and firmware were not noted.

| Signal | Program | Radio | Received |
| --- | --- | --- | --- |
| Aircraft (ADS-B) | readsb | RTL-SDR, bladeRF x115 | 6,222 and 2,139 positions |
| Aircraft messages (ACARS) | acarsdec | RTL-SDR | 67 messages, six aircraft named; one message each on an Airspy R2 and a HackRF One |
| APRS packets | Dire Wolf | Airspy R2 | 176 packets from 31 senders in 40 minutes |
| Sensors on 433 MHz | rtl_433 | RTL-SDR | 17 readings from six temperature sensors in a minute and a half |
| Sensors on 433 MHz | rtl_433 | Airspy R2, HackRF One | 155 messages from 17 sensors in 6 minutes, and 87 from six in 12 minutes ([#329](https://github.com/fantuznet/SDR-revival/issues/329)) |
| FM station names (RDS) | `fm-stations` | HackRF One, Airspy R2 | three stations by name on six frequencies; none matched to a transmitter |
| Digital radio networks | `tetra`, `dmr` | bladeRF x115 | see [TETRA](tetra.md) and [DMR](dmr.md) |
| TETRAPOL networks | `sdrdsp tetrapol` | Airspy R2 | four of five carriers read in short recordings, and an hour of the network watch without lost samples ([tetrapol.md](tetrapol.md#how-far-it-is-proven)) |
| Weather satellite pictures (Meteor-M2-4) | SatDump | Airspy R2 | 1,680 frames from a pass up to 29°, decoded by hand, and 2,483 from one up to 88°, decoded by itself; 19 pictures each ([satellite-pictures.md](satellite-pictures.md)) |
| Doppler curves of amateur satellites at 437 MHz | `sdrdsp doppler`, sdrbox | Airspy R2 | ten satellites named, eight of them within 0.7 ppm of their listed frequencies ([amateur-satellites.md](amateur-satellites.md#the-doppler-shift)) |

Of the [known senders](inventions.md#known-senders) only the order is proven: a survey gave each of
twelve sources its turn on an RTL-SDR. What they say about an antenna was not compared with anything yet
([#577](https://github.com/fantuznet/SDR-revival/issues/577)).

These experiments ran on the radios and found nothing yet: `gps-tof`,
`faraday` and `meteors`. Ships (AIS), WSPR and weather balloons
have no real reception on record. Of the
[decoders for amateur satellites](amateur-satellites.md#limits) two have: the one for Morse read
the names of two satellites and a line of a third, with letters missing, and the one for pictures read 63
lines of a picture from the ISS. Packets have none.

## Hardware snapshot

On **System → Diagnostics report**, choose **Download hardware JSON**.
The dashboard saves `sdrbox-hardware.json` from memory without stopping
stations, opening USB devices or running diagnostic tools. The download
uses the dashboard's normal login policy and works with editing disabled.

- `simulated` identifies a simulated inventory. A snapshot alone cannot
  qualify hardware. A `null` field means the information was unavailable.
- Receivers follow configuration order. Each row shows the driver family,
  presence, configured ppm, expected clock and bias tee default. A station
  can override that default. The requested power setting cannot confirm
  the voltage. Record measured voltage separately.
- **Clock reference** observations come from earlier idle probes in this
  dashboard process. They can include board, firmware, host library, USB
  speed and hub count. The last accepted **Calibration** measurement
  includes the method, offset and capture rate when known. Replaced
  receivers and remote nodes do not inherit local probe results.
- The GPSDO section gives cached lock flags and output settings. Check
  the observation age before drawing conclusions. A lock report cannot
  verify a physical cable. After a service restart, observations are
  unavailable until collected again.
- Active jobs show their configured sample rate, age, restart count and
  watchdog stalls when available. Overflow and USB error counts refer to
  matching log lines since the controller started. They cannot establish
  the exact number of lost samples or sustained throughput. The hardware
  snapshot reports `usb_error_lines` as `null` during simulation and
  whenever the kernel log reader is disabled, unavailable or stopped.

The report omits device and station names, serial numbers, host names,
coordinates, reference channels, raw logs, commands and credentials.
Review the remaining metadata, such as firmware versions and output
frequencies, before attaching the file to a hardware issue. Up to 32
radios and eight GPSDOs fit in a report. Check `truncated` for omitted
rows. The dashboard limits downloads to 64 KiB each and two at once.
The [offline field report](field-checklist.md#review-saved-reports-offline)
can summarize this export alongside saved companion and listener reports.
Record the physical outcome separately.

## Physical qualification record

Add one record per tested combination. Do not replace an older result when the
OS, driver or firmware changes.

| Field | Record |
| --- | --- |
| Date and tester | ISO date; GitHub account or callsign if public |
| Device identity | model, hardware revision and redacted/partial serial |
| Host | CPU/board, RAM, USB controller and hub topology |
| Software | OS/kernel, SDR box version/commit, driver, firmware/gateware |
| Operation | station/decoder, centre frequency, sample format and rate, duration |
| Performance | sustained read rate, dropped samples, CPU/RAM, temperature |
| Recovery | unplug/replug, decoder failure, cancellation and service restart result |
| Evidence | `sdrbox doctor`, relevant logs and safe recording/checksum |
| Outcome | pass, conditional pass or fail, with explicit thresholds |

For the reference five-radio appliance, qualification is complete only after
the individual device records and an all-devices endurance run meet their
declared thresholds. See [Bring-up](bringup.md) and
[Inventory](inventory.md).
