# GPS: satellites, a clock reference and the box's position

Every radio in the box that reaches 1575.42 MHz (GPS L1) can listen to GPS:
the Airspy R2 / Mini, the HackRF One, the bladeRF x115 and the RTL-SDR
sticks. GPS gives the box three things, all receive only:

- **Satellites**: which ones are heard, how strongly (C/N0), and where they
  are in the sky.
- **A clock reference for every radio**. Estimate each receiver's crystal
  error in ppm using satellite Doppler. A one-second snapshot can suffice
  with a recent ephemeris, a known position and enough strong satellites.
  No 10 MHz input is needed.
- **The box's position**: a fix from [GNSS-SDR](https://gnss-sdr.org)
  (60 s of signal), which can become the stations file's `location:` with
  one click.

Nothing here transmits, and nothing can: the GPS code only writes files and
JSON. GPS is a public broadcast.

## The antenna

GPS arrives 20 dB below the noise, so it needs an **active GPS antenna** (a
patch with a low-noise amplifier inside, powered with 3-5 V over the coax).
Puck antennas for cars cost a few francs and work well with a view of the sky.

| Radio | Antenna power | Clock without calibration | Notes |
| --- | --- | --- | --- |
| Airspy R2 / Mini | bias tee, 4.5 V | TCXO, about 1 ppm | an Airspy Mini needs `--rate 3M` |
| HackRF One | antenna port power, 3.3 V (`bias_tx`) | up to 20 ppm on boards without TCXO | the acquisition searches ±38 kHz |
| bladeRF x115 | **none** | VCTCXO, about 1-2 ppm | use a powered splitter or an external bias tee |
| RTL-SDR Blog V3 / V4 | bias tee, 4.5 V | TCXO, about 1 ppm | other sticks need an external bias tee |

**Check antenna power before upgrading or swapping antennas.** Both scheduled
and on-demand dashboard snapshots inherit `bias_tee: true` from the radio.
The GPS list can request power on additional radios. Set
`gps: {bias_tee: false}` to disable it for all GPS snapshots, including
radios with a powered default. A radio with `bias_tee: false` also stays
off when listed under GPS. Overview and Tracking warn about conflicts.
Station-specific overrides apply only to their own jobs. Before switching
power on or off, the dashboard requires a usable serial number from the
driver. A display label alone cannot identify the antenna port.

Without a power request, the dashboard sends an explicit off setting on
Airspy, HackRF and known switchable RTL sticks. The bladeRF GPS profile uses
external power. These are software requests. Hardware can retain power from
an earlier job. Verify the [bias tee](bias-tee.md) before connecting a new
load. The GPS results log retains the antenna warning from the time of the
capture, including unattended runs.

A GPS request cannot by itself establish that an RTL stick has a switch.
The dashboard checks for USB manufacturer `RTLSDRBlog` and product
`Blog V3` or `Blog V4`, or an explicit declaration on the radio. A
display label or programmable serial alone does not identify the model. Without either, it warns and omits the power request.
Standalone `sdrdsp gps record` and `snap` request power by default on Airspy
and HackRF. Pass `--no-bias-tee` to omit that request. This alone leaves
an existing switch state untouched. The dashboard command preview includes
the explicit off setting when sent. RTL now defaults to
external power. Only on a verified RTL-SDR Blog V3 or V4 with a compatible
load, specify `rtlsdr:serial=YOUR_SERIAL` and `--setting biastee=true`.
The command rejects ambiguous RTL selectors and contradictory power settings.

## One run from Overview

Open **Overview → GNSS-SDR** (`/#p-gnss-sdr`) and choose an idle radio.
Check the antenna power hint before connecting hardware. The box uses the
GPS bias tee settings above. Choose a measurement and press **Run**.

![Overview showing the GNSS-SDR command and a simulated bladeRF position fix](img/gnss-sdr.png)

- **Position fix** records GPS L1 and runs GNSS-SDR locally. The default
  recording lasts 60 seconds. The menu also offers shorter presets from
  45, 60 and 90 seconds within the operator's `gps.fix_seconds` limit.
  Decoding takes additional time. Allow roughly 500–600 MB of IQ data
  for a 60 second run plus free space for the decoder. The box checks the
  recording destination before starting. A longer capture may help a cold
  start when the antenna has a clear view of the sky.
- **Satellites and clock** takes a short snapshot without GNSS-SDR.
  This remains available if the decoder is missing. To enable position
  fixes, run `sudo sdrbox extras install more-decoders` on the box.

**Command details** shows the selected `sdrdsp gps snap` options and the
GNSS-SDR invocation with local paths and identifiers omitted. The dashboard
builds the command from the configured radio and a fixed set of choices.
It accepts no shell input, configuration uploads or output paths.

Overview starts immediately or explains why the receiver is busy. **Stop**
targets the displayed run, including a capture started on Tracking. Check
the timestamp, satellite count, position or clock estimate after the run.
**Simulated** results exercise the interface without a radio or GNSS-SDR.
Open **Sky plot and calibration** to inspect signal levels and explicitly
save a position or eligible correction. Running a capture alone leaves
the station configuration unchanged. A real fix in another country than the
saved position does stop transmitting, until you save the right position or
dismiss the fix ([countries.md](countries.md#when-the-gps-says-something-else)).

## In the dashboard

The **GPS** panel shows:

- a sky plot showing satellites above the horizon, filled in green when the
  last snapshot heard them. Hover over a satellite for C/N₀ when available.
  Before a sky prediction is possible, the first fix may supply an **NMEA
  GSV** receiver view. The antenna survey needs predicted satellites too,
  so it excludes this view from its coverage estimates.
- per radio: satellites heard, the clock error measured against GPS (with
  its uncertainty) next to the `ppm:` the radio runs with, and when it was
  last measured;
- **Measure clock**: one second of L1 on that radio, now;
- **Get position**: 60 s of L1 and a GNSS-SDR fix;
- **Apply ±x ppm**: writes the measured clock error into the radio's `ppm:`
  in the stations file (needs `sdrbox serve --allow-edit`). The button
  appears for a difference greater than 0.05 ppm on an idle radio with
  an internal clock and a serial number.
- **Use as station location** saves the fix through the same permissions
  and storage as the [RF map](rf-map.md). The dashboard location file can
  be writable even when editing the stations file is disabled.

For a real fix the panel compares the last reading with the saved station.
Within 100 m it shows only that the two are close. A larger offset is a
reason to check reception and where the antenna stands. One reading cannot
establish movement. The comparison skips failed fixes, readings older than
10 minutes and dates over a minute ahead of the browser clock. It keeps
no track and leaves the saved station in place unless you explicitly save.

### A station that moves

For a car, a boat or a camper, tick **This station moves**. The box then takes its place from
GPS all the time, and the map, distances, passes of satellites and the lists of what is near
follow. It is off until you tick it, and `sdrbox serve --lock-location` keeps it off.

It needs a GPS receiver that [gpsd](https://gpsd.io) reads, such as a USB receiver for a few
francs:

```bash
sudo apt install gpsd
```

A gpsd on another computer works too: `gpsd: {host: 192.0.2.10}` in the stations file. A
position fix that a radio makes here (**Get position**) counts as well, but it takes that radio
for a minute, so it does not replace a receiver. Windows has no gpsd of its own.

| Part | While the station moves |
| --- | --- |
| Place in use | changes in steps of at least 100 m, seen in two readings, so that the noise of a GPS at rest changes nothing |
| Map, distances, directions, repeaters near you | from the place now |
| Satellite passes, schedules, weather | worked out again every 10 km |
| Aircraft decoder readsb | asks gpsd for the place by itself, without a restart |
| Other decoders with a place (dump1090, AIS-catcher, the box's own aircraft decoder) | start again after 40 km, which takes a few seconds. They can place ships and aircraft on the ground within 83 km of the place they know |
| 3D reception map, antenna survey, comparison with online data | belong to one place. They count nothing under way, also not later from the message log, and go on ten minutes after the station stopped. A survey that runs ends when it drives off |
| Transmitting | the rules go on with the **saved** position, and a fix in another country [stops it](countries.md#when-the-gps-says-something-else). Save the new position to go on there |

Without a fix the last place holds for a day, then the saved position. Ten minutes within
100 m of the saved position and the box counts as home again, at exactly that position.

**Where you drove stays with you.** The box writes no track. It keeps one place, the last, in a
file of its own. The weather is asked for with the place rounded to half a degree, about 50 km,
instead of 1 km. The other questions are those in [privacy.md](privacy.md).

`GET /api/moving` says where the box is, how sure that is, how old, and whether it moves.
`PUT /api/moving` with `{"on": true}` is the tick. The code is
[moving.py](../sdrbox/src/sdrbox/moving.py). Not yet tried on the road:
issue [#576](https://github.com/fantuznet/sdr-revival/issues/576).

### What else is kept

The last real fix is also kept in `gps-fix.json` next to that file, for the
[check before transmitting](countries.md#when-the-gps-says-something-else).

For an external 10 MHz reference (`clock: external`), an ephemeris-based
measurement within 0.2 ppm displays **within tolerance**. This checks
frequency error only. The API retains `locked` for this tolerance check.
A rough Doppler estimate
displays **lock unknown**. The radio's `ppm:` stays 0.

Apply uses a single reading from the current server session, valid for
30 minutes. A restart, a new snapshot or a successful save retires it.
History remains visible. To apply a correction, measure again with a recent
ephemeris. The decoder must match at least two satellites and report a
clock uncertainty of at most 0.05 ppm. Failed and simulated captures are
excluded. Before writing, sdrbox rechecks the receiver identity, whether
the radio is free and whether its settings still match the stations file.
The dashboard sends the reading's `apply_receipt` with the device name so
a new automatic snapshot cannot silently replace the value you clicked.

### Set the RF map origin from the dashboard

1. Open **Tracking → GPS**. On an idle radio with a safely powered GPS
   antenna and a clear sky view, select **Get position**. Allow time for
   recording and decoding. A disabled button can mean a busy radio or
   missing GNSS-SDR.
2. Check the radio, age, coordinates and satellite count. A single reading
   cannot establish repeatability. For multiple readings, the horizontal
   spread describes their scatter, not absolute accuracy. A failed attempt
   leaves the previous fix visible with a reason. Retry before saving.
3. Select **Use as station location**, then **Open RF map**. **Clock
   reference only** means the last fix can help clock measurements but
   has not been saved as the station location. Only save a fix from an
   antenna located at this station.
4. Select **Measure clock** again after the first fix to use the newly
   decoded ephemeris. Apply a correction only after checking repeatability.

### How GNSS-SDR output is checked

The decoder prefers valid console positions from a successful run. If its
console format changes, the same recording can still yield a fix from the
receiver's checksummed GPGGA or GNGGA sentences. The panel labels this
source **NMEA GGA** and shows the median horizontal dilution of precision
(HDOP). Lower HDOP indicates better satellite geometry. It has no unit and
does not measure position error in metres.

The fallback requires at least four satellites, valid UTC time, geographic
coordinates, usable HDOP and a GNSS solution. It adds geoid separation to
altitude above mean sea level for the ellipsoidal height. Only a complete
checksummed GSV sequence supplies satellite details. The reader skips dumps
above 1 MiB and sentences over 160 bytes, keeping up to 4,096 GGA positions.
It uses a fresh output filename when the work directory contains an earlier
dump. This is another way to read GNSS-SDR output, with the same GPS L1
signal and receiver requirements.

## Whenever a radio is idle

`sdrbox serve` takes a snapshot on every idle radio that reaches L1, every
30 minutes by default. "Idle" means no station runs on it, no view holds it
(live spectrum, TX console) and no other program has it open. A snapshot
borrows the radio the way the live spectrum does (lease `gps capture`) and
gives way at once when a station starts on that radio.

When a radio hears four or more satellites, it also records a 60 s fix now
and then (every 12 h by default). Each fix leaves the broadcast ephemeris it
decoded in `<data dir>/gps/nav`, which every later clock snapshot uses.

```yaml
gps:
  radios: [hackrf, airspy]   # default: every radio that reaches L1
  every: 30m                 # snapshots per idle radio; 0 = only on demand
  fix_every: 12h             # position fixes; 0 = only on demand
  fix_seconds: 60
  bias_tee: [hackrf, airspy] # radios with an ACTIVE GPS antenna (or: true)
  keep_iq: false             # keep the recordings in <data dir>/recordings/gps
  enabled: true              # false: no background snapshots at all
```

`sdrbox serve --no-gps` leaves the panel and the snapshots out.

Results go to `<data dir>/gps/results.jsonl`. The service and `sdrbox gps status`
use `SDR_DATA` in `/etc/sdr-box.conf` by default. If the service uses
`--data-dir`, pass the same folder to `sdrbox gps status --data-dir`.

Every precise clock measurement is also appended to the calibration log, so
`sdrbox calibrate log` shows each crystal's drift per day next to the DAB+
and carrier measurements, and the Calibration panel draws it.

```sh
sdrbox gps status            # last snapshot per radio and the latest fix
sdrbox gps status --json
```

## How the clock measurement works

Each satellite's signal arrives shifted by its own motion (up to ±5 kHz) and
by the radio's clock error, which is the same for every satellite. The
broadcast ephemeris, the box's position and the time predict the first part
to a fraction of a hertz. What is left over, common to all satellites, is
the radio's error: a radio whose clock runs fast by *e* tunes *e* × 1575.42
MHz too high, so every satellite shows up that much lower.

`sdrdsp gps satellites` finds the satellites by FFT correlation, then
measures each Doppler finely over 0.8 s (despread in half-millisecond
blocks, squared to remove the navigation data, FFT and a parabola through
the peak). Checked on the CTTC recording that GNSS-SDR publishes (a USRP
on a roof in Castelldefels, 2013): the four satellites with an ephemeris
agreed with each other to 0.03 Hz once the time was right, which is
0.00002 ppm; with the time 36 s off the result moved by 0.008 ppm. The
host's NTP time is plenty. The position matters even less: 100 m changes
nothing visible.

Without an ephemeris (before the first fix), the median Doppler of the
satellites heard gives a rough value, ±1-2 ppm: enough to find a HackRF's
20 ppm, not enough to calibrate it. Such values are shown as "rough" and are
not written to the calibration log.

The sign is the box's convention everywhere (`sdrdsp bench`,
`sdrbox calibrate`, the stations file): **positive = the radio's clock runs
fast**. The result is the radio's whole error, the value for `ppm:`.

Dashboard measurements and `gps snap` capture uncorrected IQ. A configured
`ppm:` or `gps snap --ppm` centres the Doppler search in software. This
prevents a driver that ignores or rounds a requested correction from
biasing the next measurement. Saved snapshots retain the search hint in
`sdrbox:gps_ppm_hint`. GNSS-SDR searches symmetrically around zero, so a
large clock offset can make position fixes slower. If the estimate is
stale, try a snapshot without the hint to use the radio's default search.

Standalone `gps record --ppm` still requests a driver correction. For
these recordings `gps satellites` adds the recorded `sdrbox:ppm` back to
the residual. If the radio ignored or rounded that setting, specify
`--applied-ppm` with the actual value, for example `--applied-ppm 0`.

## On the command line

```sh
python3 -m sdrdsp gps radios                                  # rate, gain, bias tee per radio
python3 -m sdrdsp gps record hackrf --out /srv/sdr/gps        # 1 s of L1 to SigMF
python3 -m sdrdsp gps record airspy --seconds 60 --out .      # long enough for a fix
python3 -m sdrdsp gps satellites rec.sigmf-meta --nav /srv/sdr/gps/nav --lat 46.5 --lon 7.0
python3 -m sdrdsp gps fix rec.sigmf-meta --workdir /tmp/fix   # GNSS-SDR on a recording
python3 -m sdrdsp gps snap hackrf --out /srv/sdr/gps --fix-seconds 60 --nav /srv/sdr/gps/nav
python3 -m sdrdsp gps simulate /tmp/gps --clock-ppm 4.2       # made-up recording + RINEX file
python3 -m sdrdsp gps wrap capture.dat --rate 4M --format ci16_le --time 2013-04-04T06:23:07Z
```

Every command prints one JSON document. `snap` is what sdrbox runs: record,
satellites and clock, and a fix with `--fix-seconds`. Add `--no-bias-tee`
when the antenna is powered some other way. `wrap` makes SigMF metadata for
a raw IQ file (such as GNSS-SDR's own test recordings), linking the data
instead of copying it.

GNSS-SDR comes with the `more-decoders` component (`sdrbox extras install
more-decoders`, package `gnss-sdr` on Debian 13 and Ubuntu 26.04). The
snapshots and the clock work without it; only fixes need it. sdrdsp writes
GNSS-SDR's configuration itself (file source, GPS L1 C/A, 8 channels, RTKLIB
single point) and never lets it open a radio.

## Simulated radios

With `sdrbox serve --simulate demo` the snapshots use `sdrdsp gps snap
--simulate`: a made-up constellation of 24 satellites (six planes at 55°,
with an ephemeris for the current hour), real C/A codes under the noise, and
a made-up clock error of +3.1 ppm, so the panel, the sky plot and the clock
measurement can be tried without hardware. The fix is simulated too and
marked as such; it is never offered as the station location.

## What GPS does not give here

- **A 1 PPS or 10 MHz output.** The radios cannot discipline their clocks
  from what they measure; the measured ppm corrects them in software
  (`ppm:`), and a crystal drifts with temperature, so measure again (the
  background snapshots do). For phase-coherent work (TDOA, passive radar)
  the GPSDO stays the reference ([calibration.md](calibration.md),
  [tdoa.md](tdoa.md)).
- **The host clock.** Keep NTP (chrony) for time; GPS time from a fix is
  shown in the fix but not fed to the system clock.
- **Galileo, GLONASS, BeiDou.** GPS L1 C/A only, for now.
- **Live tracking.** Fixes are made from recordings, not as a continuous
  receiver; a radio busy with GNSS-SDR all day could serve no station.
