# Antenna survey

Which antenna hears how far, and in which direction. The survey uses the
traffic the radios decode anyway: aircraft (ADS-B), ships (AIS) and APRS
stations report their position, so each decode is a target at a known
bearing and distance from the box. The survey sorts them into 10° sectors
and plots the furthest reception in each direction. The resulting area is
an estimate. Traffic density, altitude, weather and listening time affect
it, and reception inside the outline can vary. The survey only receives.

![Antenna survey panel, demo traffic](img/antenna-survey.png)

## Why a panel of its own, not an RF map layer

The [RF map](rf-map.md) answers "where around the box is it quiet, at one
frequency", on a grid of 2 to 40 km, from open data (an estimate). The
survey answers "how far does this antenna hear, in each direction", over
hundreds of km (aircraft at 300 km are normal), from measurements, for
several radios and bands at once, and it is a run with questions, a timer
and before/after comparisons. Those do not fit one map at one frequency, so
the survey is its own panel. What the two share is the direction of a gap
near the box. The RF map's **antenna survey** checkbox lays the latest
coverage ring for this site and mode over the local map as wedges (green
heard well, orange short, red nothing heard), so a gap lines up with the
building, roof or hill next to the antenna.

## Running a survey

Open **Spectrum & RF → Antenna survey → New survey**. Set the box's
position in **RF map** first. The survey keeps that position and configured
altitude from when it starts, including after a restart. For each radio:

- **Listens to**: aircraft (ADS-B 1090 MHz), ships (AIS 162 MHz), APRS
  (144.800 MHz), GPS satellites (the sky view, below), whatever already runs
  on it (a station from the stations file that decodes one of those), or
  only a noise check. **Every source in turn** goes through all of them and
  more ([below](#every-source-in-turn)). Choices a radio
  cannot do are greyed out with the reason (the same rules as its menu).
- **take over**: a radio busy with another station is left alone unless
  this is ticked; then that station is stopped for the survey and started
  again at the end. A radio with a
  [planned run or a booking](radio-plan.md#borrow-and-give-back) is left alone
  either way.
- **Antenna**: type (collinear, ground plane, discone, whip, dipole: all
  round; yagi, LPDA, moxon, patch, helix, dish: directional), an optional
  name, for a directional one the heading it points to (degrees from north)
  and its beamwidth (a typical value is filled in), the height above ground
  and where it sits (above the roof line, below it, attic, window, indoors).

Choose the listening time (1 minute to 2 hours), **noise check**, **terrain**
and what to **compare with**. For aircraft, try 15 minutes first. The
wizard keeps the answers for next time. **Finish now and analyse** ends
listening early. The history lists elapsed listening time.

Automatic comparison searches earlier surveys at the same box coordinates
and in the same mode (real or simulated). It matches radios by device name
and the traffic types actually heard. The earlier area must be positive.
Selecting a survey explicitly uses the same rules. Keep the listening
window and radio settings similar when judging a change in antenna or gain.

### Record the receive path

Under **Antenna**, expand **Receive path (optional)**. Give the antenna a
name separately, then record which physical input, feed line and filter
are connected. **External gain (dB)** describes an amplifier or attenuator
outside the radio. Use a negative value for attenuation, zero for a known
passive path with no added gain, or leave it blank if unknown. **Calibration
ID** is a reference to your own measurement record.

These notes never switch a port or set gain, power, frequency or clocks.
The wizard remembers the last answers, so check them when moving a cable or
changing radios. Input suggestions follow the configured driver and require
manual confirmation of the actual model and wiring. The
[offline input planner](rf-frontend.md#check-the-receiver-input) checks a
frequency range independently of the survey.

The Survey JSON and `sdrbox survey show` retain these notes. Treat them as
private. The dashboard still shows both coverage areas when the path changes
and lists the changed fields. A change on one radio suppresses the steady
sender level comparison for that radio. Noise comparisons also require
matching path notes. A missing field on one side counts as a difference.
Two older surveys with no notes keep their previous comparison behavior.
Matching notes alone do not establish calibration.

For API use, this optional object belongs under
`receivers[].antenna.receive_path` in `POST /api/survey/start`. Each of
the four text fields accepts up to 64 printable characters, gain accepts
−120 to +120 dB and one survey accepts up to 64 nonempty paths.

```json
{"input":"A","feed":"10 m coax","filter":"1090 MHz","gain_db":-3,"calibration":"bench-04"}
```

### Every source in turn

An antenna is used on many bands, and how far it hears aircraft at 1090 MHz says
nothing about 70 cm. With **Every source in turn** one radio goes round everything it can
receive that tells something about the antenna. **12 of 19 sources** under the choice opens
the list to tick:

| Source | Part of a round | What it says |
| --- | --- | --- |
| Aircraft | 4 to 5 minutes | reach and gaps in every direction |
| GPS satellites | one snapshot | which part of the sky is open |
| DMR repeaters, TETRA cells | 90 s together | 70 cm and around 425 MHz along the ground |
| FM transmitters | 45 s, in 15 s slices | 88 to 108 MHz along the ground |
| VOR of airports | 75 s, in 25 s slices | 108 to 118 MHz along the ground |
| DAB+ transmitters | 45 s, 15 s for each block | 174 to 240 MHz along the ground |
| Orbcomm satellites | 45 s | 137 MHz toward the sky |
| APRS | 3 minutes | 2 m |
| Ships | 90 s | 162 MHz, where there is water |
| ACARS | 90 s | the air band |
| Weather balloons | 45 s, in 15 s slices | 400 to 406 MHz up to 30 km high |
| TETRAPOL cells (Polycom, INPT) | with the networks | how many cells, and how strong |
| Amateur beacons, time senders | 80 s for each band | 6 m, 2 m, 70 cm and 23 cm; long wave |
| FM repeaters | 45 s | 2 m and 70 cm, when somebody talks |
| Iridium, Inmarsat | 45 and 60 s | 1.6 and 1.5 GHz toward the sky |
| Short-wave beacons (NCDXF) | more than 6 minutes | how much weaker than 100 W is still heard |

The last five rows are off until you tick them: they need an antenna of their own or more
time. With the usual ones a round takes about a quarter of an hour. A longer survey has more
rounds and not longer turns, because aircraft and ships move on meanwhile. A short one gives
each source at least the time it needs to say something and leaves out those at the end of the
table; the result names them.

- **The FM and balloon bands are wider than a radio sees at once**, so each turn takes the next
  slices. For FM those with the most transmitters within 60 km on your
  [registers](rf-map.md) come first.
- **The networks** use the bands of the `netwatch:` section in the stations file, or the
  amateur repeaters from 438.2 to 439.4 MHz for DMR and 420 to 431 MHz for TETRA
  ([network watch](network-watch.md)).
- **DAB+ blocks and VOR** go by your registers and the list in the program: the frequencies with the most
  known senders within 60 km come first.
- **TETRAPOL is off until you tick it.** The survey keeps how many cells it heard and how
  strong. It shows no frequency and no place, and opens nothing.
- **Somebody else may take the radio meanwhile.** Then it stays theirs, and the turns go on when
  it is free again. A GPS snapshot takes some seconds, and the rest of its turn goes to the
  next source.
- **Weather balloons** fly mostly from an hour before to an hour after 00 and 12 UTC. At
  other times their turn usually brings nothing.

While it runs, the panel says which source has its turn and how long each one had so far.

The map and the verdict of such a radio use one kind of traffic only, the one with the most
senders, which is nearly always aircraft. The rest is in **Band by band** below the map, a few
seconds later: a card for every band with a small compass, as in [**Every band**](reception-3d.md#every-band) of the
3D map, only from what this survey heard. An earlier survey with turns at the same place is compared
too: transmitters, repeaters and cells that both heard are steady senders, so their
level shows what another antenna or cable changed.

So far this ran on made-up radios only
([#520](https://github.com/fantuznet/SDR-revival/issues/520)).

### Bands for the noise check

Each radio always checks the band of its own job. **Bands for the noise
check** adds any of 33 presets, in groups: broadcast (FM, DAB+), aviation
and marine (airband, ACARS/VDL2, marine VHF, AIS, ADS-B), amateur (6 m,
4 m, 2 m, 70 cm, 23 cm, 13 cm), utility and ISM (CB, PMR446, 433 MHz, 868 MHz,
pagers, 2.4 GHz) and satellites (Meteor/NOAA weather 137 MHz, amateur
satellites and the ISS on 2 m and 70 cm, GPS L1, GLONASS L1, Inmarsat,
Iridium, HRPT) and digital networks (TETRAPOL, which is Polycom and INPT, TETRA and DMR; levels
only, the [network watch](network-watch.md) reads what they are). A radio skips the bands it
cannot reach and says which.

Noise checks use the radio's configured [bias tee](bias-tee.md). Check the
DC warning before starting. A connected active antenna must accept the
receiver's voltage. Power may remain on after a survey. On supported
radios with no configured power request the sweep explicitly switches
the port off, even after a powered station. These checks tune the receiver
directly and do not compensate for an external upconverter's oscillator.
Noise comparisons match the driver, band, gain, sample rate and requested
antenna power. A HackRF is measured at 68 dB and on the FM band at 56, with
[its amplifier off](gain.md#a-hackrfs-gain). Up to 0.31.0 it was 48 dB, shared out
in another way, and before that 30, so old and new HackRF floors do not compare. An Airspy is measured at step 15 of its
[linearity preset](gain.md#an-airspy-has-no-gain-in-db), named beside the gain.
Up to version 0.23.0 the same 15 left its last stage at 0, so older Airspy
floors are lower and do not compare either.

A radio set to **only a noise check** needs the noise check on and at least
one band, or the result says that nothing was measured. A radio that is not
plugged in takes no part, and the result says so.

**extra bands** takes more, separated by commas or semicolons, as people
write them: `144:146` or `144-146` (plain numbers are MHz), `430M..440M`,
`137 to 138`, `144-146 MHz`, one frequency (`1090`, checked ±100 kHz), or a
preset's name (`2m`, `gps`). A band can be up to 100 MHz wide; a mistake
says what is wrong (stop under start, too wide, outside 9 kHz to 6 GHz, not
a frequency).

While it listens the map fills in every few seconds. **Finish now and
analyse** ends it early; **Abandon** stops without a result. Either way the
decoders the survey started are stopped and taken-over stations restarted.

Aircraft show an antenna best: they are in every direction. Ships are only
over water and APRS stations only where people are, so an empty direction
there is "no traffic", not a gap. Positions that did not come from the
sender itself are left out, since they do not say how far this antenna
reaches: APRS through a digipeater or the internet, aircraft from TIS-B,
ADS-R, ADS-C or MLAT, and repeated AIS messages.

### Compare signal counts by band

Use this quick check when choosing an antenna for several bands, including
ones without a decoder. **Every source in turn** measures decoded traffic
and reach. The noise check counts peaks in a short spectrum sample, so it
also sees interference. The following procedure uses the existing survey
sweep with fixed gain on each receiver. It leaves the HackRF amplifier off
and does not run an automatic gain search between bands.

1. In **New survey** choose **Only a noise check** on a free receiver.
   Verify the [antenna power settings](bias-tee.md) first. Tick **noise check**
   and choose bands under **Bands for the noise check**. For a first pass try
   FM, 2 m, 70 cm and ADS-B. For 27 MHz choose CB.
2. Press **Start survey**. When finished, take **Survey JSON** from
   [Earlier surveys](#reviewing-and-downloading-a-survey) and keep it private.
   Repeat with the other antenna or box. Record which input is A and which
   is B. Use the same bands and similar conditions.
3. Compare the two files locally. The command also accepts IDs from
   `sdrbox survey list`. Select a receiver if an export includes several.
   To compare two receivers in one survey, use its file or ID on both sides.

```sh
sdrbox survey bands roof.json
sdrbox survey bands roof.json --against window.json
sdrbox survey bands both.json --radio rtl-1 --against both.json --other-radio rtl-2 --json
```

Example from made-up readings, with the second antenna on B:

```text
MHz | A peaks / floor dBFS | B peaks / floor dBFS | B-A peaks / floor dB or reason withheld
144-146 | 7 / -82.0 | 9 / -83.4 | +2 / -1.40
```

Each tuning step lasts 0.1 s. A peak is a group of adjacent FFT bins more
than 10 dB above that step's median. B showed two more groups here. That
does not tell how many stations transmitted or prove B has more gain.
Activity varies by hour. A clock spur, local interference or a missed burst
can change the count. Repeat with A after B and compare decoded traffic
over a longer period before moving the antenna permanently.

Only identical frequency spans share a row. A dash means no reading.
A zero means the radio measured that band and found no peaks. Differences
are withheld for clipping, an ADC-limited floor, incomplete settings or
different drivers, gain, recorded gain stages, sample rate, FFT size or
requested antenna power. A [receive path](#record-the-receive-path)
mismatch also withholds the difference. The `bands` command names the
changed fields without printing their contents. Older surveys without FFT size still show their
readings. Even identical settings cannot calibrate two different boxes.
For an antenna comparison, keep the receiver, cable and location fixed.

The command only reads saved results, up to two regular files of 8 MiB each.
The table and JSON summary omit locations, labels and target IDs. Simulated
and real surveys must be compared separately.

## GPS sky view

For antennas meant for satellites, aircraft and ships say little: what
matters is how much of the sky the antenna sees. A radio with the job **GPS
satellites** takes a GPS snapshot every 90 s while the survey listens
(through the GPS feature, [gps.md](gps.md)). Each snapshot lists the
satellites above the horizon, from their orbits, with azimuth, elevation
and whether this radio heard them. Over the survey that gives, per 30° of
azimuth, the share of satellites heard and the lowest one heard. A side of
the sky where satellites keep going unheard is a blocked view (a wall, the
roof, a window frame, a hill); low satellites unheard all round mean the
antenna sees only a narrow patch of sky. The panel draws a sky plot: centre
straight up, edge the horizon, filled dots heard, hollow dots not heard.

In Europe hardly any GPS satellite stands in the north except very low ones, and every antenna
hears low ones worse. So a direction counts as blocked only when it does worse than the others at
the same height above the horizon. Otherwise it is grey: the satellites say nothing about that side.

The orbits come with the first position fix (GPS panel, **Fix**, needs
GNSS-SDR); without them the survey says so. An active GPS antenna needs
external power or a compatible [bias tee](gps.md#the-antenna). What it shows at
1575 MHz is a good guide for other satellite bands on the same antenna
mount (weather satellites, Inmarsat, Iridium), though not a measurement of
them.

## What it shows

- **Map**: per radio, an outline through the furthest target in each
  sector; range rings; for a directional antenna the declared heading
  (dotted) and the measured one; the edge ring is the best status of all
  radios per direction. Hover for every radio's range, horizon share and
  target count in that direction. A street map goes under it when the box
  has map tiles ([dashboard.md](dashboard.md#real-map-above-or-below-the-heatmap)).
- **Per radio**: verdict (good / fair / poor), decodes, targets, furthest
  and median range, covered area, gaps with their direction, the measured
  pattern, advice, and the noise check (floor in dBFS, signals, clipping).
- **All radios together**: the area they cover, how much the others add to
  the best one, and which radio reaches furthest where.
- **GPS sky view** per sky-view radio: sky plot, satellites heard, blocked
  directions, advice.
- **Compared with** an earlier survey: area before and now, directions
  better and worse, and what changed in the antenna answers.
- **Band by band**: everything the radios heard for each band apart, also when they did
  not take turns ([every source in turn](#every-source-in-turn)).
- **Every direction**: the table behind the map.

### Reviewing and downloading a survey

In **Earlier surveys**, select **Show**. Choose a receiver under **Coverage**
to see its own outline, direction ring and range scale. **All receivers**
restores the combined view. **Large map** places the results below the
map. Hover or tap a direction for ranges. When a comparison exists, enable
**previous survey (dashed)** to fit both outlines on the same scale.

After analysis, **Sectors CSV** downloads 36 rows per displayed receiver.
The columns include the sector bounds, report count (`n`), distinct targets,
measured and expected range, horizon percentage, median signal level where
available, skyline and status. The table omits coordinates and target IDs.
Review your own radio and antenna labels before sharing. The dashboard limits
the CSV to 1,048,576 characters. Select one receiver for a smaller file.

**Survey JSON** downloads the complete saved run for all receivers. Keep it
private. It can contain precise box and target positions, target IDs, radio
names and setup details. A later noise-only or GPS sky survey leaves the
latest coverage ring available to the other maps.

Coverage analysis reads up to the latest 25,000 stored ADS-B, AIS and APRS
messages in the listening window. When there are more, the saved result
and command-line analysis report the limit.

### How a sector is judged

| Status | Meaning |
| --- | --- |
| good | normal for this antenna |
| weak (short) | under half this antenna's own median range: something is in the way |
| silent (nothing heard) | no target although the neighbouring sectors hear traffic (aircraft only) |
| few | fewer than 3 distinct targets, even if each one reported many times |
| none | no traffic in that direction |

If no sector has three distinct targets, the panel still shows the measured
ranges but withholds the antenna verdict.

Each sector also has the **radio horizon** for its targets, the distance
at which they drop below the horizon from the antenna's height (4/3 earth;
aircraft at the 90th percentile of the altitudes heard there, ships with
their antenna at 10 m). With elevation tiles on the box, a raised skyline
can shorten the expected range and suggest terrain as one cause of a gap.

Before starting, follow **Check terrain tiles (50 km)** to **RF map**.
Confirm that **50 km antenna survey** is selected and that the displayed
coordinates match the box. If you were mapping another spot, choose
**Back to the box**. Select **Download missing tiles** and return to
**Antenna survey** with **terrain** checked. The survey reads local tiles only. The command
line alternative is `sdrdsp prop dem-fetch --lat .. --lon .. --radius 50k`
([propagation guide](propagation.md)).

**Partial** means a tile, height sample or skyline sector was missing.
The survey keeps a reliable site height but skips the incomplete skyline
when estimating range. If the site height itself is missing or terrain is
off, the survey uses the configured `location: alt:` or assumes sea level
when altitude is unknown. Older results without tile or gap checks can
show **unverified**.

### The advice

- a gap in one direction: building, roof, mast or tree close to the
  antenna (or hills, with terrain), and that getting the antenna above the
  obstacle is the usual fix;
- aircraft heard to under 40 % of the horizon everywhere: the whole chain is
  short (cable loss, gain, a 1090 MHz filter and LNA, an antenna for the
  band), not one direction;
- a directional antenna that hears best away from its declared heading, or
  with no front/back difference;
- an all-round antenna that leans one way: something next to it shadows the
  other side;
- indoors, attic or window: what walls and coated glass cost;
- for AIS, how much a few metres more height add to the horizon;
- the noise check: clipping (lower the gain or add a filter) and, for the
  same kind of radio on two antennas, which antenna brings more noise. A
  floor that is only the radio's own 8-bit steps is marked and not compared
  ([calibration](calibration.md)).

dBFS of different radio types do not compare, so noise is only compared
between radios of the same kind.

## In three dimensions

**3D** next to a finished survey opens its receptions in the [3D reception
map](reception-3d.md): the space it covered over the terrain, by height as
well as direction, and which signals came past a ridge. That map also keeps
collecting between surveys.

## Command line

```text
sdrbox survey list                list the surveys
sdrbox survey show ID [--json]    one survey's result, with its bands
sdrbox survey analyse --hours 6   coverage from the stored decodes of the last hours
```

`analyse` needs no wizard: it takes the stations file's stations and the
last survey's antenna answers (an all-round antenna at 5 m otherwise).

## API

| Request | What |
| --- | --- |
| `GET /api/survey` | radios and what they can do, last answers, the running survey with a live preview, the list |
| `POST /api/survey/start` | the answers (JSON as the panel sends it). `"job": "all"` takes every source in turn, `"sources": ["aircraft", "fm"]` only those |
| `POST /api/survey/finish` | stop listening now and analyse |
| `POST /api/survey/abandon` | stop without a result |
| `GET /api/survey/layer[?id=]` | coverage from the latest positioned traffic at this site in this mode, or the requested saved survey by ID. Returns 204 when the default view has no coverage |
| `GET /api/survey/{id}` | one survey in full. `"bands_due": true`: the list band by band is still being worked out |
| `DELETE /api/survey/{id}` | delete one |

Surveys are kept in `/var/lib/sdrbox/survey` (`sdrbox serve --survey-dir`),
the last 50. A survey interrupted by a restart of sdrbox is analysed with
what was heard until then.

With `sdrbox serve --simulate demo` the traffic is made up: an all-round
antenna with a house in the way to the south-east, and a directional one
that points 25° off what the answers say.
