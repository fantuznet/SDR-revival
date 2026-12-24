# 3D reception map

Where the antenna really hears, in space: a shaded cone around it for the
space it covers, a point for every place a signal came from, and the terrain
under both. It uses every decode with a position the box stores anyway, from
any band. It tunes no radio and only receives.

![3D reception map, demo traffic: covered space over the terrain, reach by direction and antenna advice](img/reception-3d.png)

Open **Spectrum & RF → 3D reception map**. It stands next to the
[antenna survey](antenna-survey.md) because both answer the same question:
how good is this antenna, and where should it go. The survey is a timed run
with questions; this map fills itself for as long as stations run, and shows
height as well as direction.

## What you see

- **In space**: north, east, height. The blue, red and grey shape is the
  space this antenna covers: it starts at the skyline, ends at the furthest
  reception in each direction and closes at the height of the traffic. Its
  colour says what limits it: blue as far as an even antenna, red blocked
  near the antenna, grey limited by the terrain. The dashed line is how far
  an antenna that hears evenly all round would reach here.
- **Points**: one per place, at its furthest reception, coloured by how the
  signal came (below) or by kind of traffic.
- **Antenna pattern**: the sky seen from the antenna, stronger directions
  blue, weaker ones red, holes where nothing was heard, the terrain as a grey
  rim. With [GPS](gps.md) results, the satellites heard and missed since the
  last antenna change are drawn too: they send from every direction at a
  known place, so they show the sky above the traffic.
- **Reach by direction**: the same as a compass, one bar per 10°, and dotted
  the reach before the last antenna change.

Drag to turn, use the wheel or **+ / −** to zoom, and the arrow keys when the
picture has the focus. **Heights** stretches the vertical, since 12 km of
height is nothing next to 400 km of distance. **Every direction** holds all
numbers in a table. **Period**, **Traffic**, **Radio** and **Antenna setup**
choose what counts.

The Map page has the same points as an optional layer, **Received points (30
days)**, off at first ([traffic map](traffic-map.md)).

## Direct, bent or reflected

Click a point, or **Show the clearest one**. The panel cuts the terrain
between the antenna and that place, draws the straight line through it, and
lists what each way here would cost:

![A signal from behind a ridge: terrain cut, direct line, and the loss of each way against the measured one](img/reception-3d-path.png)

| Path | Meaning |
| --- | --- |
| Direct line of sight | The line is clear, with 60 % of the first Fresnel zone open |
| Over an edge (bent) | The line touches a ridge or passes a little below its top. Bending over the ridge costs under 20 dB and explains the signal |
| Beyond the terrain | Well below the skyline. It was reflected by a slope, a building or another aircraft, carried by a layer of warm air, or was simply very strong |
| Height unknown | No terrain height for a sender on the ground |

Where the decoder reports a level (ADS-B and AIS), the panel compares it with
this antenna's usual level at that distance. A signal at least 10 dB
stronger than bending allows is counted as one that came another way. The
model then names the slopes both ends can see, with the extra delay of each
echo, from [`prop reflectors`](propagation.md).

One receiver cannot prove a reflection. It measures a level, not a direction
or a delay, so the panel says what fits and what does not. Aircraft differ in
transmit power by several dB, which is why the limit is 10 dB.

## Antenna positioning

The helper assumes an antenna that hears equally well in every direction and
measures how far the real one is from that. No antenna on a roof is even; the
number is a yardstick, not a goal.

- **Percent**: the area covered, against the area if every direction did as
  well as this antenna's good ones. What the terrain takes away counts on
  neither side.
- **Blocked directions**: under 65 % of the even reach, or at least 6 dB
  weaker near the skyline, although the terrain is open. Something close to
  the antenna does that.
- **How high the shadow stands**, as an angle and in metres above the
  antenna for an obstacle 5 m and 20 m away: how much to raise the antenna.
- **Where a second, directional antenna** would open the most area.
- **Directions the terrain limits**, so nobody climbs a roof for those.

For a directional antenna it compares where it hears furthest with the
heading answered in the [antenna survey](antenna-survey.md).

After moving or changing the antenna, open **I moved or changed the
antenna**, give the new place a name and press **Start a new setup now**. The map
starts empty, keeps the old setup for comparison, and says after some traffic
which directions gained. A box moved by more than 100 m starts a new setup by
itself. In the antenna survey, **3D** opens one finished survey here.

## What it needs

- The box's position, set in [RF map](rf-map.md) with **Pick a spot…**.
- The [message store](../sdrbox/README.md#message-store) and a station whose
  decodes carry positions: aircraft, ships, APRS, radiosondes, or sensors
  with a GPS.
- [Terrain tiles](propagation.md) for hills, relief and paths. **RF map →
  Terrain tiles** downloads them. Without them only the Earth's curve counts,
  and the path of senders on the ground stays unknown.
- Each antenna's type, height and heading, answered once in the antenna
  survey. Until then it assumes an all-round antenna 5 m above the ground,
  and says so.

The first start reads the stored messages of the last weeks, so the map is
not empty on a box that already ran.

## Command line

```text
sdrbox reception                  reach and advice, per band and radio
sdrbox reception --days 0 --json  everything kept, as the panel gets it
```

It only reads what the running service has collected.

## How it works

Every two minutes sdrbox reads the new decodes and counts each in a cell:
radio, kind of traffic, 5° of direction, distance rings that grow by 15 %,
and a band of elevation. A cell keeps counts, the furthest position and the
level, not the messages. So the history can stay for years in
`reception.db` beside the message store, long after the store has dropped the
messages: by day for about a week, then by week, then in blocks of four weeks. It is part of
[backups](security.md#dashboard-backups) and moves to the data disk with the
messages.

The terrain comes from `sdrdsp`: one sight line per degree out to the horizon,
with the 4/3 Earth radius for radio
([propagation](propagation.md#what-the-loss-model-does)). In the picture the
Earth's curve is bent under the terrain, so a radio ray is a straight line.

A direction counts from two different senders on, so one wrong position does
not stretch the map. Positions that did not come from their sender by radio
are left out: TIS-B, ADS-R, ADS-C and MLAT aircraft, APRS objects and
packets that came through a digipeater, and repeated AIS messages. Replayed
recordings and radios on edge nodes are left out as well.

The picture is WebGL without a library, so it works offline. Without WebGL
the compass, the helper and the table still work.

## Limits

- The terrain is a surface model with 30 m cells. A chimney or a tree beside
  the antenna is not in it; that is what the helper finds.
- Standard air is assumed. On days with a strong inversion, distant points
  appear beyond the terrain although nothing reflected them.
- The path class uses the single worst ridge. Several ridges cost more, so
  the loss of bending is a lower bound there; the panel of one point adds up
  to three.
- ADS-B heights are pressure altitudes and can be off by some hundred metres.
- Short wave is not covered: positions over 800 km away are dropped.
- Checked with made-up receptions and stored decodes in tests, not yet with
  an antenna that was moved on a real roof.

## Other projects

[ADS-B 3D Antenna Range Visualizer](https://github.com/Charan-N15/ADS-B-3D-Antenna-Range-Visualizer)
draws the furthest aircraft per direction and height band from tar1090 data,
and [adsb-3d](https://github.com/hook-365/adsb-3d) shows live traffic in 3D.
tar1090 can overlay a horizon computed by HeyWhatsThat. This map adds other
bands than ADS-B, the terrain on the way of each signal, levels, the
comparison between antenna setups and the advice, without an outside service.

## API

| Request | What |
| --- | --- |
| `GET /api/reception?days=30&kind=&device=&setup=&survey=` | points, directions, sky pattern, helper, change. `days=0`: everything kept |
| `GET /api/reception/site` | terrain relief around the antenna |
| `GET /api/reception/path?lat=&lon=&alt=&kind=&device=` | one place: terrain cut, ridges, ways and their loss, reflecting slopes |
| `GET /api/reception/layer?days=30` | points and reach for the traffic map; 204 when there are none |
| `POST /api/reception/setup` | `{"label": "On the mast"}`: the antenna changed now |
| `POST /api/reception/restart` | forget everything and read the stored decodes again |

With `sdrbox serve --simulate demo` everything is made up: a valley with a
ridge to the east, an antenna that stood behind a chimney and was moved, and
a metal roof still in its way to the south-southwest.
