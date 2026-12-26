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
  signal came (below), by kind of traffic, or by level. Blue is stronger and
  red weaker than this antenna's usual level at that distance, so a weak
  direction shows at every height.
- **Live now**: everything heard in the last minutes with its way of the last
  quarter of an hour, coloured by path. An aircraft that turns from blue to
  orange has just gone behind a ridge.
- **Ground in sight**: the land the antenna looks straight at is lit, and
  darker land needs that much height above it. It shows where a car, a hiker
  or a sensor can be heard directly, within 50 km.
- **Antenna pattern**: the sky seen from the antenna, stronger directions
  blue, weaker ones red, holes where nothing was heard, the terrain as a grey
  rim. With [GPS](gps.md) results, the satellites heard and missed since the
  last antenna change are drawn too: they send from every direction at a
  known place, so they show the sky above the traffic.
- **Reach by direction**: the same as a compass, one bar per 10°, and dotted
  the reach before the last antenna change.

![Ground in sight, demo landscape: the west side of a ridge is lit, the land behind it is dark](img/reception-3d-ground.png)

Drag to turn, use the wheel or **+ / −** to zoom, and the arrow keys when the
picture has the focus. **Heights** stretches the vertical, since 12 km of
height is nothing next to 400 km of distance. **Every direction** holds all
numbers in a table. **Period**, **Traffic**, **Radio** and **Antenna setup**
choose what counts. The two buttons under the zoom show the picture on the
full screen and save it as a PNG file. The file names no position, but a
street map under it does show the place: switch it off first if that matters.

The Map page has the same points as an optional layer, **Received points (30
days)**, off at first ([traffic map](traffic-map.md)). It also draws how far
the terrain lets an aircraft at 1500, 3000 and 10,000 m be seen. Traffic
missing inside such a line is the antenna's doing, not the hills'.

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
transmit power by several dB, which is why the limit is 10 dB. Two receivers
can prove one, by the arrival time
([tdoa.md](tdoa.md#prove-a-reflection)).

## Cut through one direction

Click a direction in the compass chart, or in **Every direction**. The land is
cut open that way, with the lowest direct line of sight over the skyline and
every reception near it. Points under the line came past the terrain. **First
60 km** enlarges the hills near the antenna, and a click on a point opens its
own terrain cut.

![Cut toward the east: the ridge, the lowest direct line over it, direct receptions above and others below](img/reception-3d-cut.png)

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

## Try another height or place

**Try another height or place** answers what a longer mast or another roof
would bring, before anyone climbs. Type a height above the ground, and
coordinates, a Maidenhead locator or a map link for another place; or **Pick
in the view** and click on the land. The terrain is then read from there, up
to 300 km away, with the round heights from 2 to 30 m in the same go.

![Comparison of antenna heights from 2 to 30 m: area covered for airliners and low aircraft, and ground in sight](img/reception-3d-plan.png)

- **Airliners**, at the height of the traffic heard here, and **low
  aircraft**, 1000 m above the ground at the antenna. Only the second gains
  much from height: airliners are nearly always over the hills.
- **Ground in sight**: the share of the land within 50 km that is seen
  directly. That is what counts for APRS, sensors and hand-held radios.
- The green line in the picture and in the compass chart is the new reach.
- The part of the possible range this antenna really reaches is known from
  its receptions and applied to both sides. So the comparison is about the
  place, not about a better antenna.

It knows the terrain, not the roof. When the helper has found an obstacle, the
answer adds how close it may stand to be cleared by the new height. A longer
cable costs signal and is not in the numbers.

### Find the best places nearby

**Find the best places** searches the hills around the box, 1 to 20 km far, for
the widest view with an antenna at the height in the form. The six best stand
in a table and as numbered pins in the picture, the best for low aircraft first.
Click a place in the table to compare it with the antenna as it stands.

![Numbered pins on the hills with the widest view around the antenna](img/reception-3d-spots.png)

The search looks at the highest point of every patch of land (a 25th of the
search width), then reads the terrain around the best ones in full. It counts
direct sight only: a summit in the list may have no road, no power, or an owner
who minds.

## File for Google Earth

**File for Google Earth**, under the picture, is the same map as a KML file:
the covered space in each direction, the received points at their true height
in folders per path, and the lines behind which the terrain hides aircraft
(switched off at first). It follows the period, traffic, radio and setup chosen
in the panel. Other globe and map programs that read KML can open it too.

The file holds the **exact position of the antenna**. sdrbox makes it only on
that click and sends it nowhere; think of it before passing the file on.

## Over time

**Over time** has one value a day for the level at the same distance, and one
for the area heard; older days are put together per week and per four weeks.
A dashed line marks a change of the antenna. The panel warns when both of the
last two full days are

- at least 3 dB weaker than before: water in a connector, a damaged cable, an
  amplifier without power, or a gain that was turned down; or
- down to less than 60 % of the usual area, with at least half the usual
  traffic: something new stands in the way.

It compares with at least four earlier days of the same setup, and a day
needs 200 receptions to count. The same check
is part of the box's health checks as `antenna`, a WARN, so
[alerts](maintenance.md#alerts) can report it with `level: WARN`.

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
sdrbox reception --height 15      what a mast of 15 m would bring here
sdrbox reception --height 15 --at 46.6,7.1     the same at another place
sdrbox reception --height 15 --spots 10        the best places within 10 km
sdrbox reception --kml reception.kml           the file for Google Earth
```

It only reads what the running service has collected. A period of N days is the
day that runs, in UTC, and the N days before it. `--at` takes coordinates
or a Maidenhead locator; write `--at=-33.9,18.4` when the latitude is negative.
Without `--height` the antenna is as high as now.

`--height`, `--at` and `--spots` need the box's terrain tiles, which only its service
reads: put `sudo` in front of them.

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

Aircraft report a pressure altitude, which is off by up to some hundred metres
with the weather. Many also send their GPS height. The box learns the
difference of the last three hours from those, per band of height, and
corrects the aircraft that send the pressure altitude only. GPS counts from
an ellipsoid, not from the sea like the terrain. The built-in table for that
(EGM96, public domain, US National Geospatial-Intelligence Agency, on a 2°
grid) is right to a few metres. No weather service is asked. The panel says
how large today's correction is.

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
- Until a few aircraft with a GPS height were heard, pressure altitudes count
  as they were sent. Receptions counted before this correction existed keep
  the height they had; **Read the stored decodes again** corrects those the
  message store still has.
- Radios on [edge nodes](edge-iq.md) stand at another place and are left out.
  A node that runs its own sdrbox has its own map there. The decoders of
  aircraft and ships open the USB radio themselves, so they run on the node
  anyway.
- Short wave is not covered: positions over 800 km away are dropped.
- Checked with made-up receptions and stored decodes in tests. On a real box
  the map read the stored messages, and another height took four seconds and
  the best places nearby six (2026-12-26). An antenna that was really moved
  has not been compared yet ([#274](https://github.com/fantuznet/SDR-revival/issues/274)).

## Other projects

[ADS-B 3D Antenna Range Visualizer](https://github.com/Charan-N15/ADS-B-3D-Antenna-Range-Visualizer)
draws the furthest aircraft per direction and height band from tar1090 data,
and [adsb-3d](https://github.com/hook-365/adsb-3d) shows live traffic in 3D.
tar1090 can overlay a horizon computed by HeyWhatsThat for some heights, and
[ADS-B Heatmaps](https://github.com/AD-Wright/ADS-B_heatmaps) plots signal
strength by angle, distance and altitude. This map adds other bands than
ADS-B, the terrain on the way of each signal, the comparison between antenna
setups, the planner and the advice, without an outside service.

## API

| Request | What |
| --- | --- |
| `GET /api/reception?days=30&kind=&device=&setup=&survey=` | points, directions, sky pattern, helper, change. `days=0`: everything kept |
| `GET /api/reception/site` | terrain relief around the antenna, and per antenna height how high above the ground something has to be to be in direct sight |
| `GET /api/reception/path?lat=&lon=&alt=&kind=&device=` | one place: terrain cut, ridges, ways and their loss, reflecting slopes |
| `GET /api/reception/plan?height=&lat=&lon=` | another height, here or at another place, against the antenna as it stands |
| `GET /api/reception/spots?height=&within=5` | the places within that many kilometres (0.5 to 20) with the widest view, against the antenna as it stands |
| `GET /api/reception/kml?days=30&kind=&device=&setup=` | the map as a file for Google Earth, with the exact position |
| `GET /api/reception/trend` | level and area per day, and the warning if there is one |
| `GET /api/reception/live?trail=900` | senders heard in the last minutes with their path, and their way over that many seconds |
| `GET /api/reception/layer?days=30` | points, reach and terrain limits for the traffic map; 204 when there are none |
| `POST /api/reception/setup` | `{"label": "On the mast"}`: the antenna changed now |
| `POST /api/reception/restart` | forget everything and read the stored decodes again |

With `sdrbox serve --simulate demo` everything is made up: a valley with a
ridge to the east, an antenna that stood behind a chimney and was moved, and
a metal roof still in its way to the south-southwest.
