# Clock reference and GPSDO status

Use **Spectrum & RF → Clock reference** to check an idle receiver against
its expected input. Select **Probe** beside one radio, or **Probe idle
radios** to check the configured local receivers in sequence. The dashboard
counts new readings and labels older results with their time. A skipped or
failed check cannot validate the previous observation. After a radio is
plugged in again its state is **unknown** until the next reading, and a
comparison based on an older reading carries its time, such as
**did not match at 01:19:47**. Probe again after connecting a clock cable.

The service reads a HackRF or an Airspy by itself about 20 seconds after it
appears, if no program has it open. It tries twice, then leaves it to the
**Probe** button. Opening the panel also reads the ones whose last reading is
more than 10 minutes old. A bladeRF is only read when you press the button,
because that opens its command line tool. `sdrbox serve --no-clock-watch`
switches the reading after plugging in off.

The receiver, GPS-disciplined oscillator (GPSDO) and GNSS receiver provide
different evidence. A signal at an input cannot establish its frequency
or prove that a particular GPSDO is locked. The probes read hardware
without transmitting, writing flash or changing power.

```sh
sdrbox clock            # read the idle radios, then report
sdrbox clock --cached   # the last reading of each radio; opens no radio
sdrbox clock --json     # the same, for scripts
sdrbox clock --gpsd 192.168.1.20:2947   # ask another gpsd
sdrbox clock --no-gpsd                  # do not connect to gpsd
sdrbox gpsdo status                     # Leo Bodnar GPS clock: lock and outputs
```

The dashboard shows the same information under **Spectrum & RF → Clock reference**.
`sdrbox firmware status` prints a `clock:` line for each radio, and
`sdrbox doctor` includes `sdrbox clock` in its report.

## What each radio runs from

Each HackRF, Airspy R2 and bladeRF gets one of these states:

| State | Meaning |
| --- | --- |
| external reference selected | The radio has selected an external input or enabled a tamer. On bladeRF Classic this describes configuration only. Signal and lock remain unverified. |
| input signal present, source unconfirmed | HackRF detected CLKIN, or the Airspy R2 still uses its crystal while an input is present. |
| set up for the reference, but no signal now | An Airspy that booted on the reference and has since lost it, or a bladeRF 2.0 micro whose ADF4002 PLL reports no lock. |
| on its own crystal | No reference in use. |
| unknown | Shown with the reason: the radio is in use, the vendor tool is missing, or the read failed. |

Each state is compared with the radio's `clock:` setting in the stations file. The comparison works in both directions:

- `clock: external` on a radio that runs from its crystal is reported as a mismatch.
- `clock: internal` with an external reference selected is also a mismatch. A `ppm:` correction could interfere with the reference.

### How each radio is read, and what that cannot tell

| Radio | Read with | Limits |
| --- | --- | --- |
| HackRF One | `hackrf_clock -i` | This only says whether a clock signal is on CLKIN now. The firmware chooses between CLKIN and its crystal each time a stream starts (`activate_best_clock_source`). The tool cannot open a radio that is streaming, so sdrbox cannot tell which clock a running stream chose. **With a PortaPack**, the PortaPack's own reference oscillator is switched onto CLKIN when no external clock is found, and `hackrf_clock` reports it as a signal too. sdrbox therefore answers "cannot tell" for a PortaPack HackRF. During a stream, the PortaPack screen shows **EXT** (the 10 MHz), **PPK** (its own oscillator) or **HRF** (the HackRF crystal). |
| Airspy R2 | `airspy_si5351c -n 0 -r`, `-n 15 -r` | Shows PLL inputs, loss of input and live PLL status. Initialization, mixed sources and ambiguous replies cannot confirm lock. The firmware chooses the input once, at power-up. The Airspy Mini has no clock input. |
| bladeRF 1 (x40, x115) | `bladeRF-cli -d '*:serial=SERIAL' -e "print vctcxo_tamer" -e "print smb_mode"` | The two queries read J71 and J62 in the same session. Neither verifies the signal or lock. |
| bladeRF 2.0 micro | `bladeRF-cli -e "print clock_ref" -e "print clock_sel"` | Shows whether REFIN feeds the ADF4002 PLL, whether that PLL reports lock, and the clock input (onboard VCTCXO or CLKIN). |

For either bladeRF family the probe requires an idle radio with a loaded
FPGA. It never sets the clock. On a Classic, substitute the actual serial
in the command above. See the [cabling diagrams](bladerf.md) before
connecting a reference.

| Classic J62 SMB mode | How to interpret J71 |
| --- | --- |
| `Input` | J62 selects external 38.4 MHz even when the J71 tamer is disabled. |
| `Disabled`, `Output` or `Unavailable` | A J71 value of `10 MHz` or `1 PPS` selects external discipline. `Disabled` means the onboard oscillator. An unreadable tamer leaves the source unknown. |
| Missing, ambiguous or unsupported response, or CLI failure | The current source is unknown. An older reading may appear with its timestamp. |

The XB-200 can reserve J62, which explains `Unavailable`. The J71 tamer
remains usable. A frequency printed for SMB **output** only describes what
the port supplies. Older cached Classic readings that lack the J62 check
are discarded on upgrade.

None of these tools can open a radio that another program is streaming from. A radio that sdrbox cannot open because it is in use does not lose its state: sdrbox shows the **last reading** with its time and why it is old, for example `last known, read 14:02:11; now radio in use by sdrdsp (pid 4242)`. sdrbox reads only radios that nothing has open. When run as a normal user, `sdrbox clock` cannot see processes that belong to the sdrbox service, so a read can fail on a radio the service is using. It then falls back to the last reading in the same way.

A reading does not outlive the USB connection it was made on. An Airspy R2 picks its clock at power-up, and cables are often moved together with the radio. When the radio was plugged in after its last reading, sdrbox shows `unknown` and names the old result in the detail, for example `plugged in again at 01:23:50, after this reading (on its own crystal)`. The time comes from Linux (`power/connected_duration` in sysfs). Where the system does not give it, the last reading stays with its time.

SoapyHackRF's `getHardwareInfo()` also has a "clock source" entry. It reads the Si5351C status register once, when a program opens the radio. It is not a sensor, and another program cannot read it while a stream runs, so sdrbox does not use it.

## When the 10 MHz goes away

**An Airspy R2 that started on the 10 MHz stops when the 10 MHz goes away.** Its program
ends, and the radio answers no program any more, although `lsusb` still lists it. This was
seen on 2026-12-26, when the GPS clock lost its power. The HackRF kept receiving in the same
test. It looks for the clock at each start.

The reason is in the Airspy's
[firmware](https://github.com/airspy/airspyone_firmware) (`common/airspy_core.c`): it looks
for the 10 MHz once, when it gets power. If it is there, the radio's processor and its USB
run from it too, and the processor's own crystal is switched off. Without the 10 MHz nothing
in the radio moves. No command can reach it, so no software can switch it to its crystal.

The box asks each configured radio that no program has open, every 10 seconds, the one
question that every USB device must answer (Linux only). After two looks without an answer:

- the radio's card under [Overview → Show unavailable](dashboard.md#which-receivers-are-shown),
  the health check and the panel **Clock reference** say
  since when, why, what to do, which radios are on the same clock, and which satellite pass is
  planned on this radio. An alert goes out if `alerts:` is set up. The log of the failed station
  gets the same line
- if a pass is planned on it, a second alert comes an hour before
- its stations wait, and their tries are not used up ([maintenance](maintenance.md#recovery-stations-come-back-by-themselves))

For interruptions **during normal reception**, first verify the reference
and USB power. Follow the [clock recovery steps](troubleshooting.md#an-airspy-went-silent-and-stays-so).
An enabled station can resume within half a minute if the receiver becomes
available and no other program owns it.

A switchable hub can cycle power with `power:` and `--auto-power-cycle`
([monitoring](monitoring.md)). Suspend power cycling and resets before
firmware maintenance. **If a write failed, keep the receiver connected
and contact Airspy before any retry or reset.**

**USB reset.** A radio that only hangs can come back after a reset of its USB. An Airspy whose
10 MHz is back may do so as well, but nobody has tried it yet
([#449](https://github.com/fantuznet/SDR-revival/issues/449)). By hand:

```sh
sdrbox usb-reset airspy      # or the button "Reset USB" in the panel Clock reference
```

The box does it by itself only after you switch on **USB resets** in the Automation panel, or
write `usb_reset: true` under `autopilot:`. Then it makes at most 3 tries, 30 seconds, 5 minutes
and 15 minutes apart, and none while the GPS clock says that it gives no 10 MHz. After the third it
stops, says so on the radio's card and sends one alert. The count begins again when you press a
button, or after the radio worked for half an hour. If Linux cannot reach the radio after a reset,
it can leave the USB list until you plug it in again.

A program that keeps the radio open although no samples come hides all this. `stall_timeout` ends
such a station ([station-health.md](station-health.md)), and then the box can ask.

## Is the 10 MHz right? Measure it against DAB+

The states above show which input a radio uses. They do not show whether the
10 MHz on it is correct. A stable, synchronised DAB+ ensemble can provide
an independent frequency reference. Compare the measured offset and its
uncertainty. A small offset alone cannot establish which oscillator was
selected, whether a cable carries a safe signal level or whether a GPSDO
stayed locked. Check these separately.

In **Clock reference → Measured against DAB+**, choose a channel, or **Search
all**, and press **Measure** beside a free radio. A known channel takes about
10 seconds, a search up to 90. **Cancel measurement** stops it. The same on
the command line:

```sh
sudo sdrbox calibrate ppm airspy --dab 10B --gain 36 --seconds 5
sudo sdrbox calibrate ppm hackrf --dab 10B --gain 48 --seconds 5
sdrbox clock --cached      # shows the results again, opens no radio
```

Use a channel you can receive. `sdrdsp calibrate dab airspy 10B --gain 36`
makes the same measurement but only prints it. The panel shows what
`sdrbox calibrate ppm` and the dashboard saved.

| Result | Meaning |
| --- | --- |
| follows the reference | Error and uncertainty together stay within ±0.05 ppm, and the radio reported a signal on its clock input. The R2 must also report the external source selected. |
| fits, but no proof | Within ±0.2 ppm, but a good crystal can do that too, or the clock input was not read, or it reported no reference. |
| does not follow the reference | More than 0.2 ppm off although the radio should use the reference. The health check warns as well. |
| own crystal | The radio is set to `clock: internal`. Its error is shown for comparison. |
| too uncertain | The DAB+ channel or uncertainty is missing, or the uncertainty exceeds 0.2 ppm. Try another channel, more gain or a longer capture. |
| out of date | Measured before the radio was last plugged in, or more than a day ago. |

The 0.05 ppm limit is a tenth of the 0.5 ppm that the Airspy R2's own
oscillator is specified for. A crystal can still land there by chance, so
repeat the measurement: the panel lists how many results there are and their
range. A GPS clock that lost its GPS signal a moment ago can also stay this
close for a while. The measurement therefore supports the clock's lock
indicator and does not replace it. It is most useful where that indicator is
known to be wrong ([#207](https://github.com/fantuznet/SDR-revival/issues/207)).

On the Debian box described below, an Airspy R2 and a HackRF One on the same
LBE-1418 read 0.000, +0.001 and -0.001, +0.002 ppm (± 0.002) against DAB+ 10B.
A bladeRF x115 on its own crystal read -0.252 ppm.

Give the clock time to settle, and repeat a poor result. On 2026-12-26 both
radios first read 0.26 to 0.72 ppm too low on the same LBE-1418, less and less
over a quarter of an hour. After the clock had been moved to the box's USB port
they read 0.000 and -0.003 ppm within five minutes.

## The GPSDO and GNSS receiver

| Source | What sdrbox reads | Limits |
| --- | --- | --- |
| gpsd (default `localhost:2947`) | One `?WATCH` exchange: gpsd's version and receivers, fix mode (no fix, 2D, 3D, time only), satellites used and seen, and whether a PPS arrived. When a PPS arrives, sdrbox also shows the system clock's offset from it. | Each exchange is capped at 2.5 s, 128 KiB, 16 KiB per line and 400 lines. sdrbox closes the socket on every exit path. Positions are not read. The receiver gpsd uses is the GPSDO's own receiver only if gpsd is connected to the GPSDO. gpsd knows nothing about the 10 MHz cable. |
| Kernel PPS (`/sys/class/pps`) | When each source last recorded a pulse (pps-gpio on a Raspberry Pi, a serial port's DCD line). A pulse in the last 2.5 s counts as pulsing. | Shows that pulses reach the box, not their accuracy. The kernel's `ktimer` test source is not listed. |
| USB vendor id (`/sys/bus/usb/devices`) | Leo Bodnar Electronics (`1dd2`) and u-blox (`1546`) devices, with the product name the device reports. | This inventory shows USB presence only. The separate HID reader can query recognized Leo Bodnar clocks. Leo Bodnar also uses `1dd2` for joystick boards. |
| Leo Bodnar GPS clock over USB HID (`/dev/hidraw*`) | The Precision GPS Reference Clock LBE-1418 (`1dd2:2210`) and the Mini (`1dd2:2211`) report GPS lock, PLL lock, signal-loss count, output frequencies, enables and drive level. See [Leo Bodnar GPS reference clock](#leo-bodnar-gps-reference-clock). | These flags describe the clock's reported state. Verify the receiver's fix and the signal at each connected radio separately. |

Configure gpsd in the stations file. With no `gpsd:` section, sdrbox asks `localhost:2947`:

```yaml
gpsd: localhost:2947        # or "gps.lan", "[::1]:2947"
# gpsd: false               # never connect
# gpsd: {host: 192.168.1.20, port: 2947}
```

`sdrbox check` rejects a malformed `gpsd:` section. The dashboard reuses each gpsd reading for 10 s, and only one connection to gpsd is open at a time.

## Leo Bodnar GPS reference clock

sdrbox reads and sets the Leo Bodnar
[Precision GPS Reference Clock](https://www.leobodnar.com/shop/index.php?main_page=product_info&products_id=234)
(part LBE-1418, USB `1dd2:2210`, two outputs) and the Mini (`1dd2:2211`,
one output) over USB. Both have a u-blox GPS receiver whose time pulse
drives a Silicon Labs Si5328 PLL, which makes the outputs. Leo Bodnar's
firmware is closed. Its USB HID reports were documented by
[hamarituc/lbgpsdo](https://github.com/hamarituc/lbgpsdo) and, for the
Mini, by [bvernoux/lbe-142x](https://github.com/bvernoux/lbe-142x).
sdrbox implements the same reports on its own, with no extra library.
The newer [LBE-1420, LBE-1421 and LBE-1423](bodnar-142x.md) have
read-only support. Their status reports are separate from the LBE-1418
configuration protocol. The 1423 reports lock and antenna flags only.

On an LBE-1418 or Mini, choose **Read satellites** for an on-demand
[passive sample](bodnar-telemetry.md) or use `sdrbox gpsdo telemetry`.
Some units send no satellite data by themselves. On a compatible clock
choose **Ask receiver once** with editing enabled, or run
`sdrbox gpsdo telemetry --ask` to request a fix and satellite list.
The clock lock flags and receiver fix appear separately in the sample.
An LBE-1418 on firmware 1.05 lacks room for receiver data in its reports.
It still supplies the clock flags. No poll is sent to that firmware.
The [optional comparison](bodnar-comparison.md) checks two consecutive
readings against a separately installed lbgpsdo utility.

```sh
sdrbox gpsdo status                 # GPS and PLL lock, signal losses, outputs (read only)
sdrbox gpsdo plan 10M 25M           # PLL dividers for these outputs; opens no device
sdrbox gpsdo set --out1 10M --dry-run
sdrbox gpsdo set --out1 10M --out2 25M --drive 16
sdrbox gpsdo set --enable2 off
sdrbox gpsdo backup gpsdo.json      # includes the USB model and serial
sdrbox gpsdo restore gpsdo.json --dry-run
sdrbox gpsdo restore gpsdo.json     # writes to the clock
sdrbox gpsdo identify 1             # blink output 1's LED; identify off stops it
```

`sdrbox clock` and the dashboard's **Clock reference** panel show the same
lock and output lines. With `--allow-edit` the panel also has a form to
change the outputs and drive level, with **Check plan** before **Write to
GPS clock**.

**Output frequencies.** Both outputs come from one oscillator between 4.85
and 5.67 GHz: output = oscillator / (N1_HS × NCn_LS). Output 2 must divide
that oscillator too, so not every pair works. `sdrbox gpsdo plan` searches
for dividers that give each output exactly, in whole hertz. The planner
keeps the GPS frequency already in the device when it can, and prefers
the fastest allowed phase detector. Changing
only output 1 keeps output 2's frequency when it can. One frequency outside
the oscillator range is accepted: exactly 6.1 GHz, Leo Bodnar's own setting
for 10 MHz, which a clock can have after a firmware flash. The planner never
picks it. The manual of the PLL chip does not cover it, so rely on the PLL
lock. The limits are the ones lbgpsdo uses: GPS frequency 10 kHz to 16 MHz, phase detector 10 kHz to
2 MHz, outputs 450 Hz to 808 MHz. Both sdrbox and lbgpsdo 0.4.7 accept
an output divider of 1 or an even integer, as specified for the Si5328.
An 800 MHz plan remains unverified on physical hardware.

**Drive level.** One setting for both outputs: 8, 16, 24 or 32 mA. The Precision
LBE-1418 specifies +7.7, +11.4, +12.7 and +13.3 dBm into 50 Ω at 10 MHz.
The Mini has different levels. Its display gives drive current only.
Check the level the radio's clock input accepts before raising it.

Measured on one LBE-1418 at 10 MHz with an oscilloscope, output 1 into a
50 Ω terminator:

| Drive | Peak to peak |
| --- | --- |
| 8 mA | 1.06 V |
| 16 mA | 1.56 V |
| 24 mA | 1.92 V |
| 32 mA | 2.10 V (about 0.2 to 2.2 V) |

**Always terminate the cable.** The same output at 16 mA on an open cable
peaked at about +4.2 V and -2.4 V, outside the 0 to 3.3 V a HackRF accepts.
Keep [bladeRF J71](bladerf.md#add-a-gps-reference-on-j71) on a separate,
level-converted 0–1.8 V branch. For compatible inputs sharing one output,
run one cable, join the radios' Ts
directly at its end, and put a single 50 Ω terminator on the last T. With
two channels at once on one such line, the terminated end read about 0.15
to 2.3 V, but a T in the middle about -0.7 to +3.1 V.

**GPS NOT LOCKED with a good fix.** One older LBE-1418 with a u-blox 7
receiver reports no GPS lock since an update with the vendor's Firmware
Doctor, although its receiver has a 3D fix
([#207](https://github.com/fantuznet/SDR-revival/issues/207)). In that
test the 10 MHz output moved by 1.6 ppm against an oscilloscope when
the receiver had no fix and no stored drift, and came back with the fix. An
Airspy R2 running from it measured 0.00 ppm against DAB+. On such a clock:

- Read the receiver's own fix with `sdrbox gpsdo telemetry --ask`.
  A valid fix and a negative GPS flag trigger a discrepancy warning
  ([#208](https://github.com/fantuznet/SDR-revival/issues/208)).
  The separate `lbgpsdo.py gps --poll` command from
  [fantuz/lbgpsdo](https://github.com/fantuz/lbgpsdo) includes your
  position. Keep that output private.
- Check that the PLL is locked. After a cold start of the receiver, the PLL
  once stayed unlocked for almost 20 minutes after the fix came back, and
  the output wandered. Unplugging the clock and plugging it in again, with
  the antenna connected, locked it within 12 seconds. A 13 second gap while
  swapping antennas did not unlock it.
- The health check below keeps its WARN, because it uses the clock's report.

**Stations file.** Before changing the clock, use `sdrbox check` with
the same configuration. Both `sdrbox --config FILE gpsdo` and
`sdrbox gpsdo --config FILE` select that file. Settings, restores and
LED changes require a valid, nonempty stations file (up to 1 MiB).
Use the clock's serial in `gpsdo.serial`, especially with multiple clocks.
On Linux, the open USB handle must also match the detected vendor,
product and unique serial before a settings change, LED command or
receiver poll. If the serial is duplicated or the inventory is incomplete,
stop and verify the hardware identity. If a clock is unplugged, refresh
status before proceeding. Status and offline planning remain available for
diagnosis.

**Clocks without a usable serial.** An LBE-1418 on firmware 1.17 can report
the serial `0000000000`. sdrbox follows the rule of lbgpsdo 0.4.10 for a
missing or all-zero serial. The clock has to be the only connected one of its
model, at the USB path where it was selected, and still without a usable
serial. sdrbox checks this again before every command.

- `sdrbox gpsdo telemetry --ask` and `backup` change no setting and work
  under this rule.
- `set`, `restore` and `identify` also need `--only-clock`. The panel asks you
  to confirm that this is the clock you want to change.
- With a second clock of the model connected, all of these are refused.
- A `gpsdo.serial` in the stations file still has to match.

The rule cannot tell one clock from another that was swapped in before you
selected it. Look at the clock you are about to change. This was tested with
simulated clocks only ([#299](https://github.com/fantuznet/SDR-revival/issues/299)).

**Backups.** Keep backups private. New sdrbox backups include the clock's
USB model and serial, even when printed to standard output. The backup of a
clock without a usable serial names only the model, so it still fits when the
clock reports its serial again. To inspect a
backup offline, use `lbgpsdo inspect-backup gpsdo.json`. To check it against
the connected clock without changing settings, use
`sdrbox gpsdo restore gpsdo.json --dry-run`.

Restore accepts a regular JSON file up to 16 KiB. Classic and Mini backups
from lbgpsdo 0.4.7 must match the selected clock's USB ID and unique serial
exactly. A file with `meta` must contain all settings and both identifiers, or
the USB ID and the model name if the clock reported no usable serial.
Duplicate fields, conflicting output frequencies, unknown metadata and any
`restore_warning` block restore even with `--force`. Keep a warned backup
for diagnosis. Never remove metadata to bypass these checks.

Older settings files without `meta` are still accepted. They cannot identify
the source clock. Verify the file's origin and the selected clock before
restoring. The identifiers in newer files also cannot prove authenticity.

**Writes.** sdrbox checks the whole divider plan first. It sends only what
changed, in lbgpsdo's order (dividers, drive level, output enables). It then
reads the settings back and reports an error if they differ. The device
keeps its settings when powered off. An Airspy R2 picks its clock once, at
power-up, so it needs a power cycle to use a reference that came back or
changed.

If an update fails, stop and check `sdrbox gpsdo status`. Earlier commands
may already have taken effect. The error lists completed transfers and the
result of one read-back, or reports an unknown state. The software never
retries a write automatically. The dashboard discards cached settings even
after an interrupted write.

**Which radios a cable reaches.** USB cannot tell. Say it in the stations
file. Then the health check names those radios when lock is lost, and a
change that would stop giving them 10 MHz is refused:

```yaml
gpsdo:
  serial: 0C7BB80E7123      # only needed with more than one GPS clock
  feeds:                    # output number -> radios on that cable
    1: [airspy, hackrf]
    2: [bladerf]
```

`sdrbox gpsdo set --force` overrides the refusal after a cable change.
The dashboard has no override. When a configured cable is affected, both
`set` and `restore` also require `--confirm-drive` to change drive strength,
even with `--force`. Check the input limits of **every** connected receiver.
The dashboard has a separate acknowledgement for this change. With no `feeds:`, the health check names
the radios that have `clock: external`.

**Health check.** Each check reads the clock once, reusing the panel's
reading for up to 10 s. If the system time moves backwards past a cached
reading, the next status request refreshes it. Measurements dated in the
future are excluded. It logs `GPS reference clock` PASS for a uniquely
identified clock reporting both GPS and PLL lock. It logs WARN when
either is unlocked or the status cannot be read,
when the configured clock cannot be identified, or when an output in
`feeds:` is missing, off or away from 10 MHz. Lock and settings are reported
independently if only one read succeeds. For an LBE-1423, working lock
flags can accompany a warning that the configured outputs cannot be
verified. That model supplies only lock and antenna flags.

**Permissions.** The sdr-box udev rule grants group `plugdev` read/write access
for `2210` and `2211` and read access for `2443`, `2444` and `226f`. Without it, run
`sudo sdrbox gpsdo status`. Reading needs Linux. On Windows the clock is
not read.

**Limits and evidence.** The tests use a stand-in device that applies the
commands and answers with the documented report layout. They cover the
encoding, the planner, write-and-verify, the cable guard and the read
budgets (2 s and 32 reports per status read, one device open at a time,
eight devices listed at most). On real hardware, `sdrbox clock` has read
the lock state, outputs and drive level of one LBE-1418 on Debian 13.
Changing settings, restore and the LED commands have not been run on a
physical clock with sdrbox yet. Passive satellite sampling depends on firmware and an existing UBX stream.

## Set the expected clock

With [station editing](dashboard.md#editing-stations) enabled, probe the
idle receiver. Within two minutes choose **Internal** or the external
option (**External reference** for bladeRF, **External 10 MHz** for the
others), then select **Save expectation**. This changes `clock:` in the stations
file, backs up the previous file and updates the running controller.
The comments in the file stay. An external reference
requires zero `ppm:`. The editor refuses to erase a correction, change a
busy receiver or save against a different serial or changed device settings.
A probe creates no persistent configuration change on its own.

The selector sets the reference used for comparison and calibration.
Hardware and firmware control the physical clock path. A small frequency
error on a trusted carrier is a useful independent check, even when several
sources could explain the reading.

## Checking a receiver on Debian

The [Airspy family guide](airspy-families.md) distinguishes the R2 input
from the Mini and HF+ internal clocks. A cable carrying 10 MHz, the radio's
source selection and the GPSDO's lock are three different observations.
A near-zero carrier error cannot establish any of them. For a controlled
R2 comparison, save [separate receiver and GPSDO readings](receiver-performance.md#check-the-r2-reference).

1. Start with antenna power off and disconnect unverified accessories.
   Record the receiver model, firmware, port and GPSDO output configuration.
   For a Leo Bodnar unit, record the selected output and drive strength
   as well as its frequency. The [Precision](https://www.leobodnar.com/shop/index.php?main_page=product_info&products_id=234)
   and [Mini](https://www.leobodnar.com/shop/index.php?main_page=product_info&products_id=301)
   specify different output powers into 50 Ω. Confirm the waveform and level
   under the intended load before connecting a reference. Airspy specifies
   [10 MHz, 3.3 V CMOS at startup](https://github.com/airspy/airspyone_host/wiki/Troubleshooting#how-to-check-external-clock-is-active).
2. If the Airspy fails at USB startup, read the existing kernel log before
   changing anything. Compare enumeration on the same direct USB port with
   the reference disconnected, with the radio powered down for cabling changes.

   ```sh
   sudo journalctl -k -b --no-pager | grep -Ei 'usb|airspy|xhci' | tail -60
   # After a reboot, use the previous boot if the journal retained it
   sudo journalctl -k -b -1 --no-pager | grep -Ei 'usb|airspy|xhci' | tail -60
   lsusb -d 1d50:60a1
   ```

   Device descriptor or enumeration errors occur before a dashboard probe
   can open the receiver. If the device does enumerate, stop any active
   station and check `airspy_info` and the clock panel. Distinguish a driver
   already holding the device from a disappearing USB device. The
   [R2](https://airspy.com/airspy-r2/) has an MCX reference input.
   In [R2 firmware rc10-6](https://github.com/airspy/airspyone_firmware/blob/v1.0.0-rc10-6/common/airspy_nos_conf.c#L288-L334),
   PLL B feeds the processor from either clock plan. Only the external
   plan uses PLL A for the tuner. The processor also derives its
   [USB clock](https://github.com/airspy/airspyone_firmware/blob/v1.0.0-rc10-6/common/airspy_core.c#L550-L571)
   from that signal. A bad startup reference can therefore affect USB
   before the host can read the clock registers. A reference attached
   later can appear without being selected. The Mini has no clock input.

   An R2 with firmware rc10-6, started with and without 10 MHz from an
   LBE-1418 (32 mA, terminated, about 0.1 to 2.15 V at the cable), read:

   | | Without 10 MHz | With 10 MHz |
   | --- | --- | --- |
   | `airspy_si5351c -n 0 -r` | `0x11`: no input signal | `0x01`: signal present |
   | `airspy_si5351c -n 15 -r` | `0x00`: PLLs on the crystal | `0x0c`: PLLs on the clock input |

   Start the GPS clock first and plug in the Airspy second.

   Linux [USB protocol error](https://docs.kernel.org/driver-api/usb/error-codes.html)
   `-71` (`EPROTO`) during descriptor or address setup can also result
   from device firmware, USB signalling or a missing response. An automatic
   port power cycle is a recovery attempt. It cannot establish the cause.
   Compare the same port and cable with the reference absent before changing
   USB settings or considering a firmware update.
3. For [HackRF One](https://hackrf.readthedocs.io/en/latest/external_clock_interface.html)
   check CLKIN with the radio idle. CLKIN and P22 pin 2 share a single input.
   **Never drive both simultaneously.** Confirm the PortaPack revision and
   clock routing before attaching a second source. Stock firmware chooses
   the clock at stream start. In
   [Mayhem](https://github.com/portapack-mayhem/mayhem-firmware/blob/next/firmware/application/clock_manager.cpp),
   check whether external TCXO detection is disabled. On versions with a
   source indicator, record **EXT**, **PPK** or **HRF** during reception.
   The PortaPack can supply its own oscillator when external detection fails.
   A positive `hackrf_clock -i` alone cannot distinguish these cases.

   A HackRF One (firmware v2.4.0) with a PortaPack H1, on the same LBE-1418
   line as the R2 above, read in HackRF mode:

   | | Without 10 MHz | With 10 MHz |
   | --- | --- | --- |
   | `hackrf_clock -i` | no clock signal detected | clock signal detected |
   | `hackrf_debug --si5351c -n 0 -r` | `0x51`: no input signal | `0x01`: signal present, PLLs locked |
   | `hackrf_debug --si5351c -n 16 -r` | `0x0f`: sample clock from the crystal (read before any stream) | `0x2f`: sample clock from CLKIN (read after a stream) |

   Against DAB+ 10B its timing then read 0.000 and -0.001 ppm (± 0.002).
   If a radio sees no clock while another on the same line does, first look
   for the centre pin in its adapter. A missing pin was the cause here.

   On a Mayhem setup, `1d50:6018` with product **PortaPack Mayhem** and a
   serial interface identifies a different USB mode from the HackRF One
   receiver (`1d50:6089`). Enter HackRF mode for the host probe.
4. Compare the panel result and a receive-only carrier or DAB measurement
   with the reference disconnected and with a verified reference present.
   Record signal quality and uncertainty. Keep serial numbers and unrelated
   kernel log lines private. No firmware update is required for this test.

## Where readings are kept

The last reading of each radio is kept in `/var/lib/sdrbox/clockref.json`. If sdrbox cannot read or write that file, it leaves the original alone and tries `~/.cache/sdrbox/clockref.json` instead. The `SDRBOX_CLOCKREF_CACHE` environment variable overrides both.

When readings are loaded, the newest reading of each radio wins across those files. The file holds at most 64 radios, and a file over 256 KiB is ignored. `sudo sdrbox firmware status`, `sudo sdrbox clock` and the dashboard's **Probe idle radios** button all add to it.

The periodic health check uses these readings. A radio whose last reading
(at most 7 days old) disagrees with its `clock:` setting logs a
`clock reference` WARN. Agreement gives a PASS. The health check opens
no radio. It skips disconnected or unresponsive receivers, readings from
before the radio was last plugged in, and the last failed dashboard probe
until a new successful reading. While USB is silent, the hardware report
also omits that receiver's cached clock observation.

## Dashboard and API

| Endpoint | What it does |
| --- | --- |
| `GET /api/clock` | Each configured HackRF, Airspy and bladeRF with its last reading, whether it is busy, and whether it agrees with `clock:`. Also gpsd, kernel PPS, USB devices and these limits. `proof` is each radio's last measurement against DAB+, a carrier or GPS, with its `verdict`. `measure` is empty when the radio can be measured now, else the reason. Opens no radio. |
| `POST /api/clock/probe` | Checks idle configured radios, or one with `?device=airspy`. With `?stale=true` only a HackRF or Airspy without a reading from the last 10 minutes. A concurrent probe gets 409. The response counts new readings in `observed`. |
| `POST /api/clock/expectation` | With editing enabled, send JSON containing `device`, `serial`, `previous` and `clock` after a successful probe. Both clock values must be `internal` or `external`. |
| `POST /api/gpsdo/telemetry` | Send the clock's USB `serial` for a passive satellite sample. Add `"ask": true` to explicitly poll a compatible receiver once with editing enabled. The optional field must be a JSON boolean. Both modes share a five-second cooldown (429). A busy reader returns 409. |
| `POST /api/gpsdo/settings` | With editing enabled, change a Leo Bodnar clock: JSON with any of `f1`, `f2` (frequencies such as `"10M"`), `out1`, `out2` (true or false), `drive_ma`, plus optional `serial`, `dry_run`, `confirm_drive` and `only_clock`. A shared drive change on a configured feed requires `confirm_drive: true`. A clock without a usable serial requires `only_clock: true`. Refused with 422 when the plan is impossible or `gpsdo: feeds:` protects the output. |
| `POST /api/gpsdo/identify?output=1` | With editing enabled, blink an output's LED. `output=0` stops it. |

**Probe idle radios** checks one configured local radio at a time. The
dashboard uses the serial from the resolved inventory. It skips remote
devices, labels used in place of serials, busy radios and ambiguous USB
matches. On Linux it also checks the USB holders it can see. The OS and
driver determine whether another program's handle is visible. If a radio
was busy or unplugged at the last 5-minute check, Probe looks for it again
first. "On USB but not answering" means that the driver could not open it:
usually another program has it, but a radio that hangs looks the same. A skipped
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

The tests use the vendors' documented output, taken from the hackrf, bladeRF and airspyone sources, a fake gpsd on a loopback socket, and simulated sysfs trees. The fake gpsd covers success, silence, garbage, oversized lines, floods and refused connections. A stand-in HID device covers the Leo Bodnar reports.

Simulated Classic tests cover x40 and x115, all four SMB modes, both tamer
inputs, disabled taming and failed reads. A dashboard test checks that an
incomplete second reply cannot validate a cached J62 reading. Physical
bladeRF qualification remains open in [#11](https://github.com/fantuznet/SDR-revival/issues/11).

The Debian 13 observations above cover status reads from one physical
LBE-1418 and clock selection on an Airspy R2 and a HackRF One. Clock
writes, physical LBE-142x units, gpsd receivers and PPS sources still
need field verification.
