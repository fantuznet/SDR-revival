# Antenna survey

Which antenna hears how far, and in which direction. The survey uses the
traffic the radios decode anyway: aircraft (ADS-B), ships (AIS) and APRS
stations report their position, so each decode is a target at a known
bearing and distance from the box. Collected for a while and sorted into
10° sectors, they show each antenna's real coverage, its gaps and its
pattern, and what several antennas cover together. Receive only.

![Antenna survey panel, demo traffic](img/antenna-survey.png)

## Why a panel of its own, not an RF map layer

The [RF map](rf-map.md) answers "where around the box is it quiet, at one
frequency", on a grid of 2 to 40 km, from open data (an estimate). The
survey answers "how far does this antenna hear, in each direction", over
hundreds of km (aircraft at 300 km are normal), from measurements, for
several radios and bands at once, and it is a run with questions, a timer
and before/after comparisons. Those do not fit one map at one frequency, so
the survey is its own panel. What the two share is the direction of a gap
near the box: the RF map's **antenna survey** checkbox lays the last
survey's direction ring over the local map as wedges from the box (green
heard well, orange short, red nothing heard), so a gap lines up with the
building, roof or hill next to the antenna.

## Running a survey

Dashboard, **Antenna survey**, **New survey**. For each radio:

- **Listens to**: aircraft (ADS-B 1090 MHz), ships (AIS 162 MHz), APRS
  (144.800 MHz), whatever already runs on it (a station from the stations
  file that decodes one of those), or only a noise check. Choices a radio
  cannot do are greyed out with the reason (the same rules as its menu).
- **take over**: a radio busy with another station is left alone unless
  this is ticked; then that station is stopped for the survey and started
  again at the end.
- **Antenna**: type (collinear, ground plane, discone, whip, dipole: all
  round; yagi, LPDA, moxon, patch, helix, dish: directional), an optional
  name, for a directional one the heading it points to (degrees from north)
  and its beamwidth (a typical value is filled in), the height above ground
  and where it sits (above the roof line, below it, attic, window, indoors).

Then the time to listen (1 minute to 2 hours; aircraft need about 15 minutes
for a full ring), the **noise check** with extra bands, **terrain** and what
to **compare with** (by default the last survey with the same radios).
The answers are kept for next time.

While it listens the map fills in every few seconds. **Finish now and
analyse** ends it early; **Abandon** stops without a result. Either way the
decoders the survey started are stopped and taken-over stations restarted.

Aircraft show an antenna best: they are in every direction. Ships are only
over water and APRS stations only where people are, so an empty direction
there is "no traffic", not a gap. APRS positions that came through a
digipeater or the internet are left out (they say where the sender is, not
how far this antenna reaches).

## What it shows

- **Map**: per radio, an outline through the furthest target in each
  sector; range rings; for a directional antenna the declared heading
  (dotted) and the measured one; the edge ring is the best status of all
  radios per direction. Hover for every radio's range, horizon share and
  target count in that direction. A street map goes under it when the box
  has map tiles ([dashboard.md](dashboard.md#real-map-under-or-over-the-rf-layer)).
- **Per radio**: verdict (good / fair / poor), decodes, targets, furthest
  and median range, covered area, gaps with their direction, the measured
  pattern, advice, and the noise check (floor in dBFS, signals, clipping).
- **All radios together**: the area they cover, how much the others add to
  the best one, and which radio reaches furthest where.
- **Compared with** an earlier survey: area before and now, directions
  better and worse, and what changed in the antenna answers.
- **Every direction**: the table behind the map.

### How a sector is judged

| Status | Meaning |
| --- | --- |
| good | normal for this antenna |
| weak (short) | under half this antenna's own median range: something is in the way |
| silent (nothing heard) | no target although the neighbouring sectors hear traffic (aircraft only) |
| few | fewer than 3 targets: not enough to say |
| none | no traffic in that direction |

Each sector also has the **radio horizon** for its targets: the distance
at which they drop below the horizon from the antenna's height (4/3 earth;
aircraft at the 90th percentile of the altitudes heard there, ships with
their antenna at 10 m). With terrain tiles on the box
(`sdrdsp prop dem-fetch --lat .. --lon ..`, [propagation.md](propagation.md))
the skyline per sector shortens it, and a gap where the terrain rises is
said to be hills, not the antenna. Without tiles the ground height comes
from `location: alt:` in the stations file.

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
  same kind of radio on two antennas, which antenna brings more noise.

dBFS of different radio types do not compare, so noise is only compared
between radios of the same kind.

## Command line

```text
sdrbox survey list                list the surveys
sdrbox survey show ID [--json]    one survey's result
sdrbox survey analyse --hours 6   coverage from the stored decodes of the last hours
```

`analyse` needs no wizard: it takes the stations file's stations and the
last survey's antenna answers (an all-round antenna at 5 m otherwise).

## API

| Request | What |
| --- | --- |
| `GET /api/survey` | radios and what they can do, last answers, the running survey with a live preview, the list |
| `POST /api/survey/start` | the answers (JSON as the panel sends it) |
| `POST /api/survey/finish` | stop listening now and analyse |
| `POST /api/survey/abandon` | stop without a result |
| `GET /api/survey/layer[?id=]` | the latest finished survey in a small form for maps; 204 when there is none |
| `GET /api/survey/{id}` | one survey in full |
| `DELETE /api/survey/{id}` | delete one |

Surveys are kept in `/var/lib/sdrbox/survey` (`sdrbox serve --survey-dir`),
the last 50. A survey interrupted by a restart of sdrbox is analysed with
what was heard until then.

With `sdrbox serve --simulate demo` the traffic is made up: an all-round
antenna with a house in the way to the south-east, and a directional one
that points 25° off what the answers say.
