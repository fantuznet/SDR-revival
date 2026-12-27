# 3D reception map

Where the antenna really hears, in space: the body of air it covers, how often
aircraft are heard in it, which ones it misses and why, a point for every place
a signal came from, and the terrain under all of it. It uses every decode with a
position the box stores anyway, from any band. It tunes no radio and only receives.

![3D reception map, demo traffic: three shells of covered space over 200 km of terrain, reach by direction and antenna advice](img/reception-3d.png)

Open **Spectrum & RF → 3D reception map**. It stands next to the
[antenna survey](antenna-survey.md) because both answer the same question:
how good is this antenna, and where should it go. The survey is a timed run
with questions; this map fills itself for as long as stations run, and shows
height as well as direction.

## What you see

- **In space**: north, east, height. The **covered space** is a body that starts at
  the skyline and closes at the height of the traffic, with lines of equal height
  on it. Its outer shell ends at the furthest reception in each direction and
  height. Inside it lie the space where [half of the
  aircraft](#how-often-what-is-missed-and-why) are heard, and innermost the
  one where 9 of 10 are. The outer shell's colour says what limits it: blue as far as an
  even antenna, red blocked near the antenna, grey limited by the terrain. The dashed
  line is how far an antenna that hears evenly all round would reach here.
- **Missed aircraft**: a ring for every place where one flew and was not heard,
  coloured by the reason. **Every band** draws the reach of each kind of traffic at once,
  from sensors to aircraft.
- **Points**: one per place, at its furthest reception, coloured by how the
  signal came (below), by kind of traffic, or by level. Blue is stronger and
  red weaker than this antenna's usual level at that distance, so a weak
  direction shows at every height.
- **Live now**: everything heard in the last minutes with its way of the last
  quarter of an hour, coloured by path. An aircraft that turns from blue to
  orange has just gone behind a ridge.
- **Land**: the terrain up to 200 km around, plain by height or coloured by
  what a signal from there meets on its way ([below](#the-land-around)).
- **Antenna pattern**: the sky seen from the antenna, stronger directions
  blue, weaker ones red, holes where nothing was heard, the terrain as a grey
  rim. With [GPS](gps.md) results, the satellites heard and missed since the
  last antenna change are drawn too: they send from every direction at a
  known place, so they show the sky above the traffic. The ways of recorded
  [satellite passes](amateur-satellites.md#the-doppler-shift) are drawn on it as well. Under it stands the pattern **as a data
  sheet shows it**: gain in dB from above and from the side, to compare with the one
  the antenna was sold with.
- **Reach by direction**: the same as a compass, one bar per 10°, and dotted
  the reach before the last antenna change. **For aircraft at** shows one height
  instead, such as 1000 m, where half of them and 9 of 10 are heard.
- **Lowest aircraft heard**, a colour of the **Land**: how low an aircraft was still heard over
  each place, in metres above the ground there.

Drag to turn, use the wheel or **+ / −** to zoom, and the arrow keys when the
picture has the focus. Drag with the right button, with Shift held down or with two
fingers to move over the land, and **Look → angled** to come back. **From
the antenna** stands at the antenna and looks around, true to scale: what is
above the skyline is in direct sight. **Heights** stretches the vertical, since 12 km of
height is nothing next to 400 km of distance. **Every direction** holds all
numbers in a table. **Period**, **Traffic**, **Radio** and **Antenna setup**
choose what counts. Every scale carries its unit, in kilometres and metres or in
miles and feet, as the [dashboard's switch](dashboard.md#kilometres-or-miles) says. The two buttons under the zoom show the picture on the
full screen and save it as a PNG file. The file names no position, but a
street map under it does show the place: switch it off first if that matters.

The Map page has the same points as an optional layer, **Received points (30
days)**, off at first ([traffic map](traffic-map.md)). It also draws how far
the terrain lets an aircraft at 1500, 3000 and 10,000 m be seen. Traffic
missing inside such a line is the antenna's doing, not the hills'.

## The land around

**Land** colours the terrain by what the box works out for a station on the
ground at every place:

- **Ground in sight**: the land the antenna looks straight at is lit, and
  darker land needs that much height above it. It shows where a car, a hiker
  or a sensor can be heard directly.
- **How a signal gets here**, on one band: direct, bent over the terrain,
  reflected off a slope, or scattered in the troposphere, whichever costs
  least. Pale land has under 10 dB to spare, grey land is too weak.
- **Open bands**: how many of 6 m, 2 m, 70 cm and 23 cm have at least 10 dB to
  spare.
- **Reflections**: how strong the echoes from the slopes around are, where
  the direct way is blocked. Dots mark the slopes that serve most of the land.

![Land lit where the antenna looks straight at it, demo landscape: the west side of a ridge is in sight, the land behind it is dark](img/reception-3d-ground.png)

![How a signal on 2 m gets to an antenna at 46.5, 7.0: orange land is reached over ridges, pink land by reflections off slopes, grey land is too weak](img/reception-3d-land.png)

![Open bands around the same antenna, seen from above: dark blue land for all four bands, pale blue for one, grey for none](img/reception-3d-bands.png)

**Band**, **From** and **Sending** say what comes from there: ten bands from 6 m
to 23 cm with FM radio, air band, AIS, TETRA and 868 MHz sensors, a home station
of 50 W, a car, a hand-held, a sensor or a transmitter on a mast, with FM, SSB, FT8
or an FM broadcast. The line under the picture says how much of the land that
reaches, and its table how much per distance and band. Changing the band
is instant, since the ridges on a path are the same for every band.

**Click the land** for one place: the terrain cut on the way here, and per band
the best way, its loss and what is left for each kind of signal. **Turn around it**
moves the view there, **an antenna there** compares it as a place for the
antenna.

![A spot 87 km away behind two ridges: terrain cut, and per band whether FM, SSB and FT8 from there should work](img/reception-3d-spot.png)

![The view from the antenna, true to scale: aircraft above the skyline, lit ground in sight, compass degrees](img/reception-3d-inside.png)

These colours are estimates for normal air from the shape of the land alone.
They say which bands and directions are worth a try, not what will be heard
today: trees and houses take signals away, and
[inversions](propagation.md#troposphere-bending-and-ducting), sporadic E and
aircraft bring others in from much further. The pictures here are the real
terrain around the made-up position the documentation uses. Terrain © DLR
e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under
COPERNICUS by the European Union and ESA; all rights reserved.

### Get the terrain

Without tiles the panel offers **Get the terrain around the antenna**, and with
the 50 km of the antenna survey **Get the terrain to 200 km**. Nothing is
downloaded before that click. The first 50 km come in 30 m cells (about 40 MB
per tile), the country around in 90 m cells (about 5 MB per tile): some 150 MB
for 200 km in the Alps, kept on the box and read offline from then on. The
public Copernicus store on AWS learns which squares of one degree the box asks
for. **RF map → Terrain tiles** checks and clears both kinds.

With tiles for 50 km only, everything else works, and the land ends there.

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

## How often, what is missed, and why

The furthest reception is one lucky aircraft. How good an antenna is shows in how
many of the aircraft that fly past are heard. The box counts that by itself: an
airliner that was heard at 10 km height, is silent for four minutes and is heard
again flew on in between. Every such minute counts as missed, every minute with a
position as heard.

![Share of aircraft heard by distance, the reasons for the missed ones, and what 3, 6 and 10 dB more signal would bring](img/reception-3d-missed.png)

| Why it was missed | What it means |
| --- | --- |
| behind the terrain | A hill or the curve of the Earth is in the way. Only a higher or another place helps |
| weak side of the antenna | Its good directions hear aircraft at this distance, this one does not: look for a wall, a mast or a roof |
| overhead | Steeper than 45°, where an upright antenna hears least |
| too far away | Further than this antenna hears half of them, in every direction |
| usually heard there | Nothing in the way: weak transmitters, aircraft that turn their antenna away, two messages at once, interference |

**What more signal would bring** says how far half of the airliners would be heard
with 3, 6 or 10 dB more, and in how many directions the terrain ends the reach before
that. When the numbers hardly rise, no amplifier helps, only another place. For
scale, at 1090 MHz:

- 10 m of RG-58 cable lose 5 to 8 dB, after the data sheets of Belden
  [8240](https://www.tme.eu/Document/a23947d648c26b89571748cbca95b20d/8240.pdf) and
  [8259](https://www.tme.eu/Document/bb6573b142b7387ea2a6004c64d8ec45/8259.pdf).
- 10 m of LMR-400 lose some 1.4 dB
  ([data sheet](https://www.qsl.net/o/ok1mkq/technika/draty_koaxy/koaxy/tms/lmr400.pdf)).
- An amplifier makes up only for what comes after it, so it belongs at the antenna.

The cut through one direction has the same two limits as thick lines, and a ring for
each missed aircraft.

It takes 120 minutes of aircraft from 10 of them before it says anything. What
it cannot know are aircraft that were never heard at all, so the true share is lower.
How much shows one hour at a real antenna, which stands partly hidden, against
[adsb.fi](adsb.md#what-the-antenna-misses):

| Distance | Counted by the box alone | Of the aircraft adsb.fi knew |
| --- | --- | --- |
| up to 20 km | 99 % heard | 80 % |
| 20 to 50 km | 78 % | 54 % |
| 50 to 100 km | 20 % | 11 % |

So use it to compare directions, heights and antennas, and the online comparison for the plain
share.

## How many of the messages arrive

One message in a minute is enough for an aircraft to count as heard above. The chapter **Messages
received** under the map asks more: in the air an aircraft sends its position twice a second and its
speed twice a second, and a ship says where it is every 2 seconds to 3 minutes. So the box knows how
many messages were sent, and what arrives of them is the probability of reception itself.

It says, for the radio that heard most:

- **What arrives at every distance**, and what that means: a new position every so many seconds, and
  the chance of at least one within 10 seconds. A third of the messages is still a place every 1.5
  seconds.
- **Two at once, or too weak?** The share against the level of the aircraft. Where the curve is
  flat, more signal no longer helps.
- **Where the messages go**, in percent of all that were sent:

| Part | What it means |
| --- | --- |
| arrived | Read without an error, or repaired |
| lost because the signal is weak | The strongest aircraft would not lose these. A better antenna, cable or place brings some of them back |
| lost at any level | Even the strongest aircraft lose these: two messages at the same moment, interference, or a computer that is too slow. A better antenna does not bring them back, and they grow with the traffic |
| lost because the signal is too strong | Aircraft near by overdrive the radio. Shown only when it happens: try less gain |

- **By direction**, against what all directions together have at the same distances. A direction
  where only airliners far away fly is not called a weak one.
- **Ships** on 162 MHz by distance and direction. They take turns on two channels. A receiver that
  listens to one of them gets half at most, and the chapter says so when it sees that.

**Show it on the land** draws a frame for every distance and direction, filled as far as the
messages arrive: from side to side for all of them, half the width for half.

It needs the box's [own decoder](adsb.md#with-the-boxs-own-decoder) for aircraft and any AIS station
for ships. readsb and dump1090 tell only the sum of all messages, and a large part of it can be answers to
radars, which come at no known rate. Before it says anything it takes 120 minutes of flight from 10 aircraft,
or 100 reports from 5 ships. For the reasons it takes ten strong aircraft over 20 minutes, and
otherwise it says "too few" or "cannot be told yet".

| | Minutes heard ([above](#how-often-what-is-missed-and-why)) | Messages received |
| --- | --- | --- |
| Question | Was the aircraft heard at all? | How much of what it sent arrived? |
| Works with | Every decoder | The box's own decoder, and AIS |
| Good for | The edge of the reach, terrain, blocked directions | Gain, cable, amplifier, filter, interference, a busy sky |
| Blind for | Changes near the antenna: 5 and 95 of 100 messages are both "heard" | Aircraft that were never heard. Far out it looks better than it is |

Use the minutes for how far the antenna reaches, and the messages for how well it hears what is
within reach. A change of the gain or a filter should show in the messages first. Nobody has tried
that on a real antenna yet.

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
in folders per path, the lines behind which the terrain hides aircraft, and the
spaces where aircraft are heard half of the time and 9 times of 10 (the last three
switched off at first). It follows the period, traffic, radio and setup chosen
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
  [What counts as a position](#what-counts-as-a-position) lists more.
- [Terrain tiles](#get-the-terrain) for hills, relief and paths. Without them only
  the Earth's curve counts, and the path of senders on the ground stays unknown.
- Each antenna's type, height and heading, answered once in the antenna
  survey. Until then it assumes an all-round antenna 5 m above the ground,
  and says so.

The first start reads the stored messages of the last weeks, so the map is
not empty on a box that already ran.

## Command line

```text
sdrbox reception                  reach, advice, the share heard and why the rest is missed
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
Hills up to 200 km away count for the skyline when their tiles are there.

The land is 256 rings, 100 m apart at the antenna and under 3 km at the edge.
Along each of 360 directions the box looks for up to three ridges between
every ring and the antenna, the angle for scatter over the horizon and the
height of both antennas over the land between them. It keeps the shape of a
ridge without a frequency, and the browser works out the loss for a band from
it. For reflections it picks the slopes the antenna sees best, up to 100 in five
distances to 80 km, and adds up what each sends on. That takes about ten
seconds on a PC, once per antenna height, and 2 MB for the browser.

Aircraft report a pressure altitude, which is off by up to some hundred metres
with the weather. Many also send their GPS height. The box learns the
difference of the last three hours from those, per band of height, and
corrects the aircraft that send the pressure altitude only. GPS counts from
an ellipsoid, not from the sea like the terrain. The built-in table for that
(EGM96, public domain, US National Geospatial-Intelligence Agency, on a 2°
grid) is right to a few metres. No weather service is asked. The panel says
how large today's correction is.

A direction counts from two different senders on, so one wrong position does
not stretch the map.

### What counts as a position

Many decodes say where their sender is. Some do not, and the box knows it all the same:

- **APRS through a digipeater** counts at the digipeater, since that is what the antenna
  heard. Its place comes from its own beacon of the last 24 hours.
- **APRS without a position** (messages, telemetry, status) counts where the same station
  was up to 30 minutes before.
- **ACARS** texts count where the same aircraft was by its ADS-B position up to two
  minutes before, moved on with its speed. That shows the reach on the air band.
- **Aircraft on the ground** are a kind of traffic of their own, **On the ground at
  airports**: they show whether the antenna sees the runway, and would spoil the numbers
  of the sky.

With the box's own decoder aircraft also need fewer messages for a place
([windows.md](windows.md#aircraft)).

Positions that did not come from their sender by radio are left out: TIS-B, ADS-R, ADS-C
and MLAT aircraft, APRS objects and packets that a gateway passed on, and repeated
AIS messages. Replayed recordings and radios on edge nodes are left out as well.

### How often an aircraft is heard

An aircraft counts as there between two receptions up to 15 minutes apart when the way
between them fits its speed, so not when it turned or landed. Above 3000 m it is
carried on for three minutes after its last reception, and back for three before its
first, as long as the same radio heard another aircraft in that minute: a radio that was off misses
nothing. Aircraft that send no speed are counted neither as heard nor as missed. The
minutes go into the same cells as the receptions.

From them follows, for every 10° of direction and eight bands of elevation, the
distance at which half of the aircraft are heard: a logistic curve over the distance in dB,
in which a direction with few aircraft leans on its neighbours. How often counts and not how
loud, because near the limit of a receiver the reported level hardly changes with the distance. On
made-up antennas the limits came out right to 1 to 2 dB. The Delft University of Technology models
the [reception probability of
ADS-B](https://journals.open.tudelft.nl/joas/article/download/7895/6437?inline=1) in a
similar way from the data of the OpenSky network.

### How the messages are counted

The rates are in the standards. An aircraft in the air sends its position every 0.4 to 0.6 s and its
velocity every 0.4 to 0.6 s (DO-260B, table 2-79, [as shown by
ICAO](https://www2023.icao.int/NACC/Documents/Meetings/2021/ADSB/P01-OverviewADSBOut-ENG.pdf), and
[Annex 10](https://antena.fe.uni-lj.si/literatura/Razno/Avionika/modes/an.2002.wp.7702.dcwp.appC.en.pdf)).
The own decoder adds to every aircraft in `aircraft.json` how many of each it has read, as `es`:
positions in the air, positions on the ground, velocities, identities, and a mark that changes when it
follows the aircraft anew. That passes into the message store with the row of each minute, some 30 bytes.
Two rows of one aircraft on one radio give what arrived in between, and the time times four what was
sent. An aircraft that sends positions and no velocities counts with its positions alone.

Not counted are stretches in which the decoder restarted, the aircraft was on the ground or was
silent for more than 15 minutes, and messages a ground station repeats (TIS-B, ADS-R). Aircraft on
the ground are left out: they send two positions a second when they roll and one in 5 seconds when
they stand, and a row a minute does not say which.

Ships go by [ITU-R M.1371](https://www.itu.int/dms_pubrec/itu-r/rec/m/R-REC-M.1371-4-201004-S!!PDF-E.pdf),
tables 1 and 2:

| Ship | A report every |
| --- | --- |
| Class A at anchor or moored, up to 3 knots | 3 min |
| Class A up to 14, 23 and above 23 knots | 10 s, 6 s, 2 s |
| Class B up to 2 knots, faster | 3 min, 30 s |
| Class B "SO" from 14, and above 23 knots | 15 s, 5 s |

Every AIS message is stored, so the time from one report to the next over that interval is the number
that was sent. A ship that turns sends up to three times as often. Such stretches are left out, and so is a ship
within half a knot of a limit. Between two different intervals the slower one counts. So the share
is never above 100 %.

What even the strongest lose follows from a logistic curve with a ceiling over the level in steps of
3 dB. The steps where it is within 3 % of its ceiling count together, and their share is what
arrives "at any level". That rests on three assumptions:

- A message is lost to another one independently of its own level. In fact a strong message survives
  a weak one on top of it, so weak aircraft lose a little more to others than is shown here, and that
  part is counted as weak signal.
- The level is the one the decoder reports, that of the messages it could read. Near the limit the
  true mean is lower.
- Every aircraft sends at the middle of the allowed rate. Aircraft with two antennas may send every
  other message from the one on top, which is weaker here. That widens the curve and hardly moves
  its ceiling.

With made-up traffic whose losses were known, the ceiling came out right to 2 of 100 messages, also with
aircraft whose two antennas differ by 8 dB. The share of ships came out right to 1 of 100 between 10 and
70 %, and to 4 of 100 at anchor. What was never heard is missing in the share of all: with a very weak
antenna 9 % of all that the aircraft around sent really arrived, and 23 % were counted.

Estimating coverage from the reports that should have come is known from
[ships](https://www.cambridge.org/core/product/C378EFBF3F17B85243382737861E5268/core-reader) and, at
Delft, from [aircraft](https://journals.open.tudelft.nl/joas/article/download/7895/6437?inline=1).

The picture is WebGL without a library, so it works offline. Without WebGL
the compass, the helper and the table still work.

## Limits

- The terrain is a surface model with 30 m cells, 90 m beyond 50 km. A chimney
  or a tree beside the antenna is not in it; that is what the helper finds.
- The colours of the land are rougher than the cut of one place. Against that
  cut, at 250 random places around 46.5, 7.0, the loss of bending was 0.7 dB
  lower in the middle, and for four of five places between 10 dB lower and 2.5 dB
  higher on 23 cm (6 lower and 1.4 higher on 2 m). Reflections depend on how
  rough a slope is, which no terrain model knows: take them as a hint where
  to turn the antenna. None of it has been compared with stations on the air yet
  ([#382](https://github.com/fantuznet/SDR-revival/issues/382)).
- Reading the wide terrain takes about 350 MB of memory for those ten seconds.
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
- The share heard, the reasons and what more signal would bring were checked against
  made-up antennas and one hour of a real one, which stood partly hidden.
  No antenna or cable has been changed yet to see whether the promised gain comes
  ([#464](https://github.com/fantuznet/SDR-revival/issues/464)).
- An aircraft that is missed because two messages came at once looks like one that is
  usually heard there. Above busy airspace that share grows. [Counting the
  messages](#how-many-of-the-messages-arrive) tells the two apart, with the box's own decoder.
  More ideas are in [#465](https://github.com/fantuznet/SDR-revival/issues/465).
- The share of the messages received was checked with made-up traffic only. It has not been
  counted on a real antenna yet, neither for aircraft nor for ships
  ([#465](https://github.com/fantuznet/SDR-revival/issues/465)). It cannot say whether two messages at
  once, interference or a slow computer took those that are lost at any level.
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
strength by angle, distance and altitude.
[adsbcompare](https://github.com/ogadsb/adsbcompare) compares two receivers that run side by
side. [graphs1090](https://github.com/wiedehopf/graphs1090) plots messages and
aircraft over time, and [signalstats1090](https://pypi.org/project/signalstats1090/) also levels and
distances. They show how many messages came, not how many of those that were sent. For the land,
[SPLAT!](https://www.qsl.net/k/kd2bd/splat.html) and the [Meshtastic Site
Planner](https://github.com/meshtastic/meshtastic-site-planner) built on it draw
coverage maps with the full Longley-Rice model, one frequency per run; use them
to plan a transmitter. This map adds other bands than
ADS-B, the terrain on the way of each signal, the comparison between antenna
setups, the planner and the advice, without an outside service.

## API

| Request | What |
| --- | --- |
| `GET /api/reception?days=30&kind=&device=&setup=&survey=` | points, directions, sky pattern, helper, change. `days=0`: everything kept |
| `GET /api/reception/space?days=30&kind=&device=&setup=` | aircraft heard and missed: by distance, reason and direction, the distance at which half and 9 of 10 are heard at 13 heights, the gain pattern, and what 3, 6 and 10 dB more would bring |
| `GET /api/reception/count?days=30&kind=&device=&setup=` | share of the messages of aircraft and ships that arrived: by distance, direction and level, and why the others are lost. `null` where nothing was counted |
| `GET /api/reception/site` | terrain relief within 50 km, and per antenna height how high above the ground something has to be to be in direct sight. `fresh=true`: look for new tiles first |
| `GET /api/reception/land?height=&other=10&relief=true` | the land up to 200 km around for an antenna `height` metres up and a station `other` metres above the ground: heights, ridges, scatter angle and echoes per place, packed as base64 (`sdrdsp/propagation/land.py` says how). `relief=false`: without the heights |
| `GET /api/reception/path?lat=&lon=&alt=&kind=&device=` | one place: terrain cut, ridges, ways and their loss, reflecting slopes. For a station on the ground `agl=` (its antenna in metres) in place of `alt=`, `freq=` in Hz, and `bands=` for the loss on up to 12 frequencies |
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
