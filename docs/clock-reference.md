# Clock reference and GPSDO status

sdrbox can tell you whether each radio is running from the 10 MHz GPS-disciplined
oscillator (GPSDO) or from its own crystal. It also shows what the box can see of the GPSDO
itself. Everything on this page is read only: sdrbox never changes a clock
setting, never transmits and never flashes anything to answer these questions.

```sh
sdrbox clock            # read the idle radios, then report
sdrbox clock --cached   # the last reading of each radio; opens no radio
sdrbox clock --json     # the same, for scripts
sdrbox clock --gpsd 192.168.1.20:2947   # ask another gpsd
sdrbox clock --no-gpsd                  # do not connect to gpsd
```

The dashboard shows the same information under **Spectrum & RF → Clock reference**.
`sdrbox firmware status` prints a `clock:` line for each radio, and
`sdrbox doctor` includes `sdrbox clock` in its report.

## What each radio runs from

Each HackRF, Airspy R2 and bladeRF gets one of these states:

| State | Meaning |
| --- | --- |
| on the external reference | The radio uses the 10 MHz input. A bladeRF 1 is in this state when its tamer is set to listen to that input. |
| reference signal present, not in use yet | A signal is on the input, but the radio has not switched to it. A HackRF switches at its next stream start. An Airspy switches only at power-up. |
| set up for the reference, but no signal now | An Airspy that booted on the reference and has since lost it, or a bladeRF 2.0 micro whose ADF4002 PLL reports no lock. |
| on its own crystal | No reference in use. |
| unknown | Shown with the reason: the radio is in use, the vendor tool is missing, or the read failed. |

Each state is compared with the radio's `clock:` setting in the stations file. The comparison works in both directions:

- `clock: external` on a radio that runs from its crystal is reported as a mismatch.
- `clock: internal` on a radio that runs from the reference is also a mismatch. Its `ppm:` correction would then be applied on top of an exact clock.

### How each radio is read, and what that cannot tell

| Radio | Read with | Limits |
| --- | --- | --- |
| HackRF One | `hackrf_clock -i` | This only says whether a clock signal is on CLKIN now. The firmware chooses between CLKIN and its crystal each time a stream starts (`activate_best_clock_source`). The tool cannot open a radio that is streaming, so sdrbox cannot tell which clock a running stream chose. **With a PortaPack**, the PortaPack's own reference oscillator is switched onto CLKIN when no external clock is found, and `hackrf_clock` reports it as a signal too. sdrbox therefore answers "cannot tell" for a PortaPack HackRF. During a stream, the PortaPack screen shows **EXT** (the 10 MHz), **PPK** (its own oscillator) or **HRF** (the HackRF crystal). |
| Airspy R2 | `airspy_si5351c -n 0 -r`, `-n 15 -r` | Shows which input the clock chip's PLLs use and whether a signal is on the clock input now. The firmware chooses the input once, at power-up. The Airspy Mini has no clock input. |
| bladeRF 1 (x40, x115) | `bladeRF-cli -e "print vctcxo_tamer"` | The tamer mode the FPGA holds now: Disabled, 1 PPS or 10 MHz. The FPGA has no lock flag for the tamer. "10 MHz" therefore means the tamer is listening to the input, not that a signal is there. sdrbox does not set the mode. Use `bladeRF-cli -e "set vctcxo_tamer 10MHz"` ([bring-up](bringup.md#radios-that-take-the-10-mhz)). |
| bladeRF 2.0 micro | `bladeRF-cli -e "print clock_ref" -e "print clock_sel"` | Shows whether REFIN feeds the ADF4002 PLL, whether that PLL reports lock, and the clock input (onboard VCTCXO or CLKIN). |

The bladeRF settings live in the FPGA. sdrbox reads them only when an FPGA is already loaded, and only from a bladeRF that `sdrbox firmware status` could open.

None of these tools can open a radio that another program is streaming from. A radio that sdrbox cannot open because it is in use does not lose its state: sdrbox shows the **last reading** with its time and why it is old, for example `last known, read 14:02:11; now radio in use by sdrdsp (pid 4242)`. sdrbox reads only radios that nothing has open. When run as a normal user, `sdrbox clock` cannot see processes that belong to the sdrbox service, so a read can fail on a radio the service is using. It then falls back to the last reading in the same way.

SoapyHackRF's `getHardwareInfo()` also has a "clock source" entry. It reads the Si5351C status register once, when a program opens the radio. It is not a sensor, and another program cannot read it while a stream runs, so sdrbox does not use it.

## The GPSDO and GNSS receiver

| Source | What sdrbox reads | Limits |
| --- | --- | --- |
| gpsd (default `localhost:2947`) | One `?WATCH` exchange: gpsd's version and receivers, fix mode (no fix, 2D, 3D, time only), satellites used and seen, and whether a PPS arrived. When a PPS arrives, sdrbox also shows the system clock's offset from it. | Each exchange is capped at 2.5 s, 128 KiB, 16 KiB per line and 400 lines. sdrbox closes the socket on every exit path. Positions are not read. The receiver gpsd uses is the GPSDO's own receiver only if gpsd is connected to the GPSDO. gpsd knows nothing about the 10 MHz cable. |
| Kernel PPS (`/sys/class/pps`) | When each source last recorded a pulse (pps-gpio on a Raspberry Pi, a serial port's DCD line). A pulse in the last 2.5 s counts as pulsing. | Shows that pulses reach the box, not their accuracy. The kernel's `ktimer` test source is not listed. |
| USB vendor id (`/sys/bus/usb/devices`) | Leo Bodnar Electronics (`1dd2`) and u-blox (`1546`) devices, with the product name the device reports. | Presence only: sdrbox does not read their lock state. Leo Bodnar also uses `1dd2` for joystick boards. |

Configure gpsd in the stations file. With no `gpsd:` section, sdrbox asks `localhost:2947`:

```yaml
gpsd: localhost:2947        # or "gps.lan", "[::1]:2947"
# gpsd: false               # never connect
# gpsd: {host: 192.168.1.20, port: 2947}
```

`sdrbox check` rejects a malformed `gpsd:` section. The dashboard reuses each gpsd reading for 10 s, and only one connection to gpsd is open at a time.

## Where readings are kept

The last reading of each radio is kept in `/var/lib/sdrbox/clockref.json`. When that file is not writable, sdrbox uses `~/.cache/sdrbox/clockref.json` instead. The `SDRBOX_CLOCKREF_CACHE` environment variable overrides both.

When readings are loaded, the newest reading of each radio wins across those files. The file holds at most 64 radios, and a file over 256 KiB is ignored. `sudo sdrbox firmware status`, `sudo sdrbox clock` and the dashboard's **Probe idle radios** button all add to it.

The periodic health check uses these readings. A radio whose last reading (at most 7 days old) disagrees with its `clock:` setting logs a `clock reference` WARN; one that agrees logs a PASS. The health check opens no radio.

## Dashboard and API

| Endpoint | What it does |
| --- | --- |
| `GET /api/clock` | Each configured HackRF, Airspy and bladeRF with its last reading, whether it is busy, and whether it agrees with `clock:`. Also gpsd, kernel PPS, USB devices and these limits. Opens no radio. |
| `POST /api/clock/probe` | Reads the idle configured radios now. Only one probe runs at a time; a second one gets 409. |

**Probe idle radios** checks one configured local radio at a time. The
dashboard uses the serial from the resolved inventory. It skips remote
devices, labels used in place of serials, busy radios and ambiguous USB
matches. On Linux it also checks the USB holders it can see. The OS and
driver determine whether another program's handle is visible. A skipped
radio shows the reason and keeps its last reading. Simulated radios
disable **Probe idle radios**.

Each vendor command targets a specific serial. Airspy and bladeRF report
their identity before a clock read. The dashboard skips the Airspy Mini,
which has no clock input. It does not read calibration flash. On a HackRF
the dashboard uses the firmware identity from the last matching cached
reading. Without that information it reports a CLKIN signal as **cannot
tell**, since a PortaPack can supply the signal itself.

The dashboard shares a 60-second budget across the vendor commands.
Starting a station preempts the probe on that radio. The dashboard stops
the running helper before releasing its lease and discards its result.
The standalone `sdrbox clock` and `sdrbox firmware status` commands still
perform general discovery. Use `sdrbox clock --cached` to avoid opening
radios from the command line.

## Evidence

The tests use the vendors' documented output, taken from the hackrf, bladeRF and airspyone sources, a fake gpsd on a loopback socket, and simulated sysfs trees. The fake gpsd covers success, silence, garbage, oversized lines, floods and refused connections. This feature has not yet been checked against a physical GPSDO, gpsd receiver or PPS source.
