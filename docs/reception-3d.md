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
  orange has just gone behind a ridge. One that is no longer heard stays for 5 minutes
  where it was last, as a small ring with the time since, so the places where contact ends can be
  seen. The receptions of the whole period step back behind the traffic. While nothing is
  heard they stay as they are, and the line below the picture says so: whether an aircraft
  receiver runs, and when the last aircraft was heard.
- **Play a day**: the aircraft of the last week move through the picture as they
  flew, heard and missed ([below](#play-a-day)).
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
- **Look closer**: the chapters below the picture, which open on a click: [messages
  received](#how-many-of-the-messages-arrive), [by hour of the day](#by-hour-of-the-day), [two
  antennas](#two-antennas-in-one-picture), [weather balloons](#weather-balloons) and [fixed
  senders](#senders-that-never-move). One of them, or **play a day**, draws in the picture at a time.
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
share. The next chapter puts the two beside each other.

### Aircraft that are never heard

The box can count beside an online service for a while, and then says how much too high
its own count is. It never asks that service by itself. Start it on the
[Map page](traffic-map.md): tick **Missed aircraft (online data)** and press **Compare 10 min** or
**1 hour** ([what it sends and shows there](adsb.md#what-the-antenna-misses)). An hour is
enough at most places. The result appears here under the reasons, complete 20 minutes after the end,
because the box notices only later that an aircraft was missed.

- The **ring** is what this box alone counted, the **diamond** how many of the aircraft were heard
  that adsb.fi knew, at five distances. The number at the right is the difference: at
  21 points the box counts 21 aircraft in 100 too many as heard.
- **Corrected by adsb.fi** is the share of the period shown in the panel, lowered by what the
  comparisons found at each distance. It stands beside the box's own share and never replaces it.
- **Every number** has the same by height and direction, and the last ten comparisons with date,
  length and number of aircraft.

Comparisons of one antenna setup are added up. After a change of the antenna the panel says that
the result is of the setup before, until the next comparison. With too few aircraft it says
so and shows no share.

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
within reach.

**Compare two gains, cables or antennas at the same distance, never by the share of all.** A weaker one
loses whole aircraft, and what was never heard is not in the share. Tried on a real antenna with an
RTL-SDR stick, two gains in turn, 20 minutes each, with the box's own decoder:

| Gain | Aircraft with a place | Minutes of flight | Share of all | 0 to 10 km | 10 to 25 km | 25 to 50 km |
| --- | --- | --- | --- | --- | --- | --- |
| 49.6 dB | 42 | 91 | 23 % ± 6 | 46 % | 33 % | 18 % |
| 33.8 dB | 18 | 24 | 20 % ± 11 | 31 % | 17 % | 13 % |

The share of all hardly tells them apart, the number of aircraft does. Neither had the 120 minutes that
the chapter asks for, so take the shares as a direction and not as a result. The box does not notice
another gain by itself: start a new setup for it ([below](#antenna-positioning)), or both are mixed.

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

After moving or changing the antenna, its cable, an amplifier or the gain, open **I moved or changed the
antenna**, give the new place a name and press **Start a new setup now**. The map
starts empty, keeps the old setup for comparison, and says after some traffic
which directions gained. A box moved by more than 100 m starts a new setup by
itself. In the antenna survey, **3D** opens one finished survey here.

## Two antennas in one picture

The chapter **Two antennas in one picture**, under the panel, answers what a second
antenna adds, and which part of the sky only one of them covers. An antenna here is a
radio in one antenna setup. Choose **A** and **B** from

- two radios that hear aircraft at the same time, each with an antenna of its own; or
- one radio before and after a change of its antenna, when the change was noted
  under **I moved or changed the antenna**.

On top stand one or two sentences: how many aircraft minutes B adds to those that A hears,
in which directions and beyond what distance, the same for A, and whether keeping both is
worth it. Under 3 % one of them is enough.

**Show both in the 3D picture** puts both covered spaces in the place of the one. The part
that both cover is pale. A is full with a solid edge, B striped with a dashed edge, and
the words *only A* and *only B* stand over the largest piece of each. So the two can be
told apart at night as well, when everything is red. **Space** chooses the furthest
aircraft, those heard half of the time, or 9 times of 10. **Back to one antenna** ends it.

In the chapter itself:

- **Reach by direction**: both in one compass chart, for one height of the aircraft.
- **Who hears the aircraft at every distance** (two radios of the same time): the share
  of the aircraft minutes heard by A only, by both, by B only, and by neither.
- **By direction**: the same as a table.

For two radios this is the fairest test there is. What one of them hears was certainly
there for the other one, while a radio alone can only guess from the gaps in its own
reception. A minute counts only while both were receiving something: a radio that was off,
or busy with another job, misses nothing. The minutes are counted from the day this
version runs, and again from the store when the stored decodes are read again.

Before and after a change there are no common minutes. The two saw the traffic of different
days, so small differences say nothing: compare the directions, and leave each of them running for
some days.

## Try another height or place

**Try another height or place** answers what a longer mast or another roof
would bring, before anyone climbs. Type a height above the ground, and
coordinates, a Maidenhead locator or a map link for another place; or **Pick
in the view** and click on the land. The terrain is then read from there, up
to 300 km away, with the round heights from 2 to 30 m in the same go.

![Comparison of antenna heights from 2 to 30 m: area covered for airliners and low aircraft, and ground in sight](img/reception-3d-plan.png)

- **Aircraft heard**, once enough of them were watched: how many of the aircraft that
  really fly here the antenna would hear from there. "From 15 m: 68 % of the aircraft
  minutes heard instead of 54 %" is the sentence on top.
- **Airliners**, at the height of the traffic heard here, and **low
  aircraft**, 1000 m above the ground at the antenna. Only the second gains
  much from height: airliners are nearly always over the hills.
- **Ground in sight**: the share of the land within 50 km that is seen
  directly. That is what counts for APRS, sensors and hand-held radios.
- The solid line in the compass chart is the new reach over the terrain. In the picture a dashed
  line shows how far half of the airliners would be heard from there, or the new
  reach while nobody can say that.
- The part of the possible range this antenna really reaches is known from
  its receptions and applied to both sides. So the comparison is about the
  place, not about a better antenna.

**Aircraft heard** has two numbers, such as 68 to 76 %. The first one moves the weak
sides of this antenna along, as if the same walls and masts stood around it there: the
careful answer, and the one the sentence begins with. The second gives it its
good directions all round, as if nothing stood beside it. For a directional antenna there
is only the first. **Aircraft heard by distance and direction** has both for every
distance, the directions that change most, and a compass chart. It also says how good the sum
is: for the antenna as it stands it has to give what was measured, and both numbers
stand there.

Only aircraft that were heard here at some time are in it. A place that opens a side on
which nothing is heard today brings more than the number says, and the area for airliners and low
aircraft can then grow while the share does not. Further than 50 km away other aircraft
fly, so for such a place the box says nothing about them. It takes 120 minutes of at least 10
aircraft; until then only the terrain counts, and the panel says so.

It knows the terrain, not the roof. When the helper has found an obstacle, the
answer adds how close it may stand to be cleared by the new height. A longer
cable costs signal and is not in the numbers.

### Find the best places nearby

**Find the best places** searches the hills around the box, 1 to 20 km far, for
the widest view with an antenna at the height in the form. The six best stand
in a table and as numbered pins in the picture, the best for low aircraft first.
Click a place in the table to compare it with the antenna as it stands. **Aircraft
heard** says how many of the aircraft that fly around here it would hear; the order does not
follow it.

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

## File for a 3D printer or Blender

**File for a 3D printer or Blender**, beside it, opens a row with two kinds of file. Both follow the
period, traffic, radio and setup chosen in the panel.

**A 3D printer (STL)**: one of the three shapes in one closed piece, 80 to 250 mm at its largest
side. The body is wide at the top and narrow at the antenna, so upright nearly all of it would hang
in the air, and the file has it on its head: the flat top lies on the bed, and nothing leans out
by more than 45 degrees, so it needs no support. Turned over, the print stands on the round foot
that takes the place of the antenna, and a notch in that foot points north.

- The curve of the Earth is taken off, so that the top is flat.
- Heights are stretched, or the print would be a thin plate: as much as prints well, or as in
  the picture. The scale stands in the first line of the file, such as `1 mm = 7.0 km, up 320 m`.
- What would be thinner than 1.2 mm is made that wide, and what would hang over is filled. So
  the print shows the shape, it is not for measuring.
- The hole overhead, where the antenna hears little, is there when it is wide enough to print.

**Blender and other 3D programs (glTF)**: a `.glb` file with all three shapes inside each
other, half transparent and each with its name, and an arrow to the north. One metre in the program
is 100 km, and the heights are stretched as in the picture.

Neither file holds a position, a name or an address. The hills still shape the body: somebody who
has a guess where the antenna stands could check it with a terrain model. **With terrain** puts
the land around into the `.glb` file. Anybody who knows the mountains can find the antenna with
that, so it is off at first.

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

## By hour of the day

A wall costs the same share of the aircraft at every hour. A lamp, a power supply, a solar
inverter or a transmitter next door does not. Open **By hour of the day** under the picture.
The first sentence says whether an hour stands out, for example: *Between 18:00 and 20:00 this
antenna hears 62 % of the aircraft, where 81 % would be expected from where they fly. It was
like that on 6 of 6 days.* These numbers are from the made-up traffic of the demo.

The chart has a dot for the share heard in each hour, with the range in which the true share
lies almost surely, and a dashed line for the share expected. An hour that is clearly worse has
an open dot and is hatched. The bars below show how many aircraft were there at once, as far as
this antenna knows. **Every hour in a table** holds the numbers, and **Play 18:00 to 20:00 in
the picture** shows the last such evening as it was.

What it says about the reason is only what was measured:

| Signals still heard at those hours | Aircraft at once | What it says |
| --- | --- | --- |
| as strong as usual | no more than at good hours | fits noise from something that is switched on then |
| at least 2 dB weaker | any number | less signal gets through: an amplifier, or another radio on the antenna |
| as strong as usual | more than at any good hour | the messages may drown each other |

Which device it is, no receiver can say. Switch things off one by one and look again after a
few days.

- **Like with like.** At night most aircraft may be airliners far away, by day small ones close
  by. So each hour is compared with what the same antenna hears at the other hours of aircraft
  from the same direction (15° wide), distance and elevation, and equally in sight or behind the
  terrain. Where only few flew, all directions at that distance count.
- **Chance.** The minutes of one aircraft are heard or missed together. How far that moves an
  hour is measured from how much the days differ from each other. An hour is called worse when
  its whole range (three standard deviations) lies below what was expected, by 5 percentage points
  or more, on at least three days. Hours next to each other become one stretch, over midnight too.
- **Too little.** An hour stays empty with fewer than 20 aircraft or 60 minutes of them.
- **Clock.** The box counts by hours since 1970, and the chart uses the clock of your browser. A
  change to summer time moves nothing: 18:00 stays 18:00 on both sides of it.
- **Period, Radio and Antenna setup** above the picture apply. The box keeps the counts of eight
  weeks. Without a choice, the radio with the most minutes counts.

## Play a day

Tick **play a day** under the picture. The aircraft of that day fly through the covered space,
with the way of their last eight minutes behind them: a filled dot was heard, a ring was there and
was not heard, and its way is dotted. The line above the slider counts them: *18:42, 23 aircraft
there, 17 heard, 6 missed*. Point at one for its place, height and distance, and since when it was there
and heard or not.

Choose the **Day**, the **Speed** (1, 5 or 15 minutes a second) and, with several of them, the
**Radio**. The bars over the slider show how many aircraft there were at each hour. With the
keyboard, the arrow keys move the slider and the space bar plays and pauses. When the system
asks for less motion, nothing starts by itself, and the picture steps from minute to minute.
While a day plays, the points of the whole period step back and **live now** is off. Both
return when you leave it.

**Flights stay on the box.** This is a list of who flew where and when, seen from your antenna.
The box keeps it for seven days, at most 400,000 aircraft minutes (some 14 MB), and removes the oldest
first. The map sends it nowhere. Whoever may open the dashboard can see it, and a
[backup](security.md#backups) of the box holds it like the stored messages. When the box or its radio
was off, or no aircraft came by for 20 minutes, the picture says that nothing was recorded.

## Weather balloons

An aircraft says how far the antenna hears, but not what every direction and every
height is worth: it flies level, and each one sends with another power. A weather balloon
is a better test signal. It climbs from the ground to about 30 km, slowly, and
[its sonde](inventions.md#radiosonde) sends a frame every second or oftener, always with the
same power. **Weather balloons** puts the flights together that the box heard:

- **The share of the frames received** at every height above the horizon, from the
  first degree to overhead, and one sentence with the range in which the antenna
  hears 400 MHz surely. Frames sent while the land was in the way are drawn apart, hatched.
- **Overhead**: an upright antenna hears least there. The panel says so when the share
  above 45° is clearly lower than below.
- **The flights**, each with its share, the highest and the furthest point, and how low it
  was still heard on the way up and down, beside the skyline there. **Show** draws one in the
  picture, dashed where at least a quarter of the frames of a minute were missed, with the
  point where it burst. Under it stands its height over the
  time, with what the land hid at the bottom.

A sonde sends on a fixed clock, so the decoder knows how many frames were sent between two
that it heard. What it sent before the first and after the last one stays unknown and is
not counted as missed. The true share at the edge of the reach is therefore lower.
Under 100 frames the panel gives no share. Lines that an older version stored have the way of the
balloon and no count.

To get flights, start **Weather balloons** in the [Lab](inventions.md#radiosonde) under
**Invent** with **Start live**. Most stations launch about an hour before 00 and 12 UTC. Two flights
of one day are few; the direction they take depends on the wind.

## Senders that never move

Aircraft say how the antenna hears the sky. **Fixed senders** says how it hears along the
ground, with transmitters whose place is known:

| Sender | Who says where it stands | Who listens |
| --- | --- | --- |
| FM radio | the registers of the [RF map](rf-map.md) and your own list | [FM stations](inventions.md#fm-stations) |
| Amateur repeaters with DMR or TETRA | the RF map's repeater lists | DMR networks, TETRA networks |
| APRS digipeaters | their own beacon | an APRS station |
| AIS base stations at the coast | they themselves | a station for ships |
| VOR of airports | a list that comes with the program | [known senders](inventions.md#known-senders), 108 to 118 MHz |
| DAB+ transmitters | the registers of the RF map and your own list, best with the [code of each](rf-map.md#your-own-list) | known senders, on a DAB+ block |
| Amateur beacons | their own locator, or the RF map's repeater lists | known senders, on a beacon segment |
| Amateur FM repeaters | the RF map's repeater lists, with their tone | known senders, on a band with repeaters |

For each one the box works out what should arrive, and compares it with what it heard. The
sentences and the chart answer three questions:

- **Is a band weak?** The hills are counted for every band by itself. If the antenna
  hears nearly all FM transmitters it should and only half of the repeaters on 70 cm, look at the
  antenna, its cable and the receiver for 70 cm, and at the list: a repeater may be switched off.
  A band needs at least five senders for that.
- **Is a direction weak?** **By direction** counts in eight directions how many are heard of
  those that should be. Where three or more in one direction have a level, it also says how much
  weaker or stronger than usual they arrive.
- **What is heard although the land hides it?** A reflection, special weather, or a wrong
  place on the list.

| In the table | What it means |
| --- | --- |
| heard | at least once in the period |
| not heard, and it should be | at least 10 dB to spare, a radio listened on its frequency, and nothing came |
| not heard, uncertain | less than 10 dB to spare, or another network was heard on its channel |
| hidden by the land | too weak after what the hills take away |
| under a stronger station | FM: a stronger one on the same frequency or beside it |
| listened to for too short | a repeater sends only when somebody talks, so it takes an hour of listening before a silent one counts as not heard |
| never looked for | no radio listened on its frequency |

**Fixed senders** above the legend, or **Show them in the picture**, puts a pin on the land for each:
the shape says the kind. A filled pin was heard, one with a cross should have been, an
empty one cannot be expected, and a dashed one was never looked for. A ring around a filled one: heard
although hidden. A click shows the profile of its way.

All transmitters of a DAB+ network share one frequency. Each has a code of its own, so with the
codes on the list the box knows which of them it heard. Without them it names a transmitter only when
no other one on that block can be meant. An FM signal that fits no repeater on the list is not kept.

Nothing here starts a radio. For a first look, press **Find stations** in **FM stations** for a few
slices between 88 and 108 MHz, and get the register of your country in **RF map** under
**Open data**.

## Every band

The picture shows one kind of traffic best: aircraft. **Every band** puts together what the
station receives on all of them, each band and radio apart, because an antenna that hears aircraft
at 300 km can be deaf on 2 m. Every card names the band, the radio, the antenna, how long
the box listened and with which gain. Under it each source has a small compass:

- **Filled**: the share that was heard of what should be, with the whole ring for all of it. What was
  missed is hatched.
- **Outline only**: how far away it was heard, where nobody knows what should have been.
- **Triangle**: clearly weaker there than elsewhere. A zigzag: hills end it there.

![Every band, demo traffic: sentences across the bands, and cards for GPS, aircraft, balloons, satellites and FM with a small compass each](img/reception-3d-every.png)

| Source | What gives its place or direction | What was missed |
| --- | --- | --- |
| Aircraft, in the air and on the ground | their own position | minutes in direct sight and within 60 % of the usual reach |
| Ships, APRS, sensors with a GPS | their own position | |
| ACARS | the same aircraft's ADS-B position | |
| APRS digipeaters, AIS base stations | their own beacon | the [fixed senders](#senders-that-never-move) that should be heard |
| FM and DAB+ transmitters, DMR, TETRA and FM repeaters, amateur beacons, VOR | registers and lists | the fixed senders that should be heard |
| Short-wave beacons (NCDXF) | the list of the 18 | not judged: the level is how far below 100 W they are still heard |
| Time senders (DCF77, MSF, ALS162) | their published place | looks at one within 1,000 km |
| Orbcomm and Iridium satellites | their orbit, by the Doppler shift | satellites that stood above the land during a look |
| Inmarsat | a fixed place above the equator | looks while it stands above the land |
| TETRA cells and repeaters that no list names | none: level only | |
| TETRAPOL cells (Polycom, INPT) | none: level only | |
| GPS satellites | their orbit | satellites that stood above the land |
| Weather and amateur satellites | the orbit, for recorded passes | steps of 10 s with the satellite above the land |
| Weather balloons | their own position | in [their own chapter](#weather-balloons) |
| WSPR, FT8, FT4 and the like | the locator in the message, from the logs of WSJT-X, JTDX and wsprd and from [OpenWebRX+](home-assistant.md#decodes-from-openwebrx-into-the-message-log). A station that both have within a quarter of an hour counts once | |

Above the cards stand sentences that need several bands:

- **Is it the antenna or the house?** A direction that is weak on several bands points to a
  wall, a mast or trees. One that is weak on one band only points to the antenna for that band, its
  place or its cable, unless that band is much higher than the others: a wall stops high
  frequencies first. Satellites do not count as proof that a side is free, because they are heard
  over a wall.
- **What is weak?** Every antenna hears low satellites and low aircraft worse, and in Europe the
  GPS satellites in the north all stand low. So a direction is compared with what the others
  hear at the same height above the horizon, and it is called weak only when chance cannot
  explain it. Where there is nothing to compare with, the list says nothing.
- **What did the change bring?** Transmitters, repeaters and cells always send with the same
  power. When at least four were heard with this antenna setup and with the one before, on the same
  radio at the same place, their level says how many dB the change brought, also where nobody knows
  where they stand.
- **Is it the gain?** When a band ran with two gains, the levels are mixed, and the sentence
  says so.

The table at the end lists the sources that brought nothing, says whether nobody listened or
somebody did in vain, and names what to start. To let one radio go through them, use [every source
in turn](antenna-survey.md#every-source-in-turn) in the antenna survey.

Levels are those of each decoder and not calibrated: compare them within one band.

What FM transmitters, repeaters and coast stations should sound like is worked out by
`sdrdsp`. When that is busy or fails, the rest of the list stands and a line says what is missing and why.

**What stays out.** Between 380 and 400 MHz the box counts how many cells it heard and how strong,
and nothing else: no place, frequency or name. No single radio of a network is counted, nothing
encrypted is opened, and the list itself asks no online service. Only a look at Orbcomm or Iridium
makes the box ask CelesTrak for their orbits, as the pass planner does. When what was heard fits no
satellite, or several equally well, the look counts and nothing is judged.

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
sdrbox reception --bands          every band and source: heard, missed, time, gain
sdrbox reception --height 15      what a mast of 15 m would bring here
sdrbox reception --height 15 --at 46.6,7.1     the same at another place
sdrbox reception --height 15 --spots 10        the best places within 10 km
sdrbox reception --kml reception.kml           the file for Google Earth
```

It only reads what the running service has collected. A period of N days is the
day that runs, in UTC, and the N days before it. `--at` takes coordinates
or a Maidenhead locator; write `--at=-33.9,18.4` when the latitude is negative.
Without `--height` the antenna is as high as now. The column `heard` is the share of the
aircraft minutes, with the weak sides the antenna has now and with nothing beside it.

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
  [ADS-C reports](ais-acars.md#aircraft-positions-in-ads-c-reports) can arrive
  by relay, so they stay out of this map even when the aircraft also sent ADS-B.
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

### How often from another place, and with a second antenna

The planner takes every cell of those minutes, the place of its aircraft and the way over the
terrain from the new antenna. The loss of that way and the limits of this antenna give a
chance to be heard, and the same sum gives the chance from where the antenna stands. The
minutes really heard then move by the difference of the two. So the present place gives
exactly the measured share, and an error that is the same on both sides falls out. "Nothing
beside it" lifts each direction that is more than 3 dB weaker than the better ones at
its elevation to what those usually have. Against made-up antennas, behind a hill
and with a deaf side, both came out within 4 points of the truth.

Two radios are compared aircraft by aircraft and minute by minute, about 20 minutes late, when it
is known how each silence ended. Each radio stores an aircraft once a minute, so up to 30
seconds apart is the same minute, and a radio heard an aircraft all the time between two
receptions up to 100 seconds apart. The box keeps the counts per day, for 10° of direction
and six rings of distance. How much of the air only one of them covers is the volume
between both surfaces.

### What should arrive from a fixed sender

The power on the list, or 25 W where none says it, plus 2 dB for the antenna here, less the
loss in free space and the cheapest way over the land: direct or bent, reflected, or scattered in the
air ([the land around](#the-land-around)). Bent counts up to three ridges and what low masts lose
along the ground. The mast is taken as 50 m for FM, 15 m for a repeater, 10 m for a digipeater and 20 m
for a base station. Against it stands the noise of a residential area after
ITU-R P.372 and a receiver with 6 dB. FM needs 25 dB over
that, TETRA and AIS 12 dB, DMR and APRS 10 dB. What is left is the number of dB to spare.

The level of a decoder is not calibrated. So the box takes the difference between measured and worked
out for each sender of a band, and compares it with the middle of all of them, from five on. A direction
is the middle of its own, from three on.

An FM transmitter is recognised by its RDS code on its frequency, a repeater by its frequency and
colour code. A digipeater is heard when it was the last to repeat a packet, or by its own beacon.
One that moved by more than 2 km is left out. A slice of an FM or DMR scan counts as listened to
in its inner 90 %, and not at all when it held more signals than the experiment examines.

The counts stay in `reception.db` like those of the map: per day, then per week and per four
weeks, for each sender and radio.

### How the messages are counted

An airborne aircraft normally sends its position every 0.4 to 0.6 s and
its velocity every 0.4 to 0.6 s. See DO-260B, table 2-79, and the
[ICAO Annex 10 text](https://antena.fe.uni-lj.si/literatura/Razno/Avionika/modes/an.2002.wp.7702.dcwp.appC.en.pdf),
sections 3.1.2.8.6.4.2 and 3.1.2.8.6.4.5. Section 3.1.2.8.6.4.7 lists the exceptions.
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

### How a comparison with adsb.fi is counted

Both counts are about the same minutes and the same space: the minutes in which the service answered,
above the horizon of flat ground, up to 400 km. An aircraft counts once a minute, as heard when
this radio had a position of it in that very minute. The Map page counts any message within
30 seconds, so its share can be a little higher. Left out on both sides are aircraft that send
no position, and minutes in which the radio heard nothing at all.

The box keeps the sums per comparison, distance, direction and height, never an aircraft of the
service, and they go into no other count: not into the covered space, the shares or the decoder.
Of older comparisons than the last 20 of a setup it keeps the sum. The corrected share takes
the box's own share at each distance times what the comparisons found there, and leaves
out distances with too few aircraft. Comparisons in a terminal (`sdrbox adsb online`) are not
kept, and **Read the stored decodes again** forgets all of them.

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
- Fixed senders: trees, houses and the weather are not in the loss, and a mast can be higher than
  assumed. Where no list gives the power, a strong or weak sender looks like a good or bad direction.
  Lists have errors: look at a single missing sender with suspicion, and at several
  in one direction with interest. A VOR may have been switched off since the list was made. Only what a sender
  or an open list says of itself is used, nothing is decrypted, and
  between 380 and 400 MHz nothing is listed.
- Weather balloons: the height above the horizon and the distance change together, so a low
  share near the horizon can also be the distance. `GET /api/reception/balloons` has the share by
  distance too.
- Weather balloons and fixed senders were checked with made-up flights and transmitters only, not yet
  on a real antenna. The same goes for the [known senders](inventions.md#known-senders)
  ([#577](https://github.com/fantuznet/SDR-revival/issues/577)).
- Short wave is not in the picture: positions over 800 km away are dropped. **Every band** lists the
  WSPR and FT8 stations by direction, and does not judge them, because there the ionosphere
  decides what arrives.
- **Every band** was checked with made-up receptions only, not on a real antenna
  ([#520](https://github.com/fantuznet/SDR-revival/issues/520)). The time listened counts from the
  version that brought it. Where the radio or its decoder sets the gain by itself, it says
  "automatic" and not which gain that was.
- The share heard, the reasons and what more signal would bring were checked against
  made-up antennas and one hour of a real one, which stood partly hidden.
  No antenna or cable has been changed yet to see whether the promised gain comes
  ([#464](https://github.com/fantuznet/SDR-revival/issues/464)).
- How often aircraft would be heard from another height or place was checked against
  made-up antennas only. Bending counts the single worst ridge, a longer cable and what
  stands beside the antenna there are not in it. No antenna has been moved yet to see whether
  the number comes true.
- Two antennas were compared with made-up receptions only, not with a second real radio.
  What neither of them ever heard is unknown, so "heard by neither" is too low. The 20
  minutes before a restart of the service are not compared.
- An hour of the day can only be worse than the other hours. Noise that is there all day
  lowers all of them and shows nothing here. On made-up traffic with a known answer, no undisturbed
  hour was called worse in 870 comparisons. A loss of 3 dB in two evening hours was found after 6
  days in 12 of 12 runs, one of 2 dB after 14 days. At night with few aircraft it takes longer: 6 dB
  over midnight was found in 15 of 24 runs. No real source of noise has been found with it yet.
- **Play a day** shows only aircraft that this box heard at some time. Whether one was missed is known
  when it is heard again, so the last quarter of an hour can still change. Between two receptions
  it flies straight on.
- adsb.fi knows only what the receivers of its members hear. Low aircraft in a valley can be missing
  there too, and then the corrected share is still too high. The counting was checked against a
  made-up sky whose truth is known, not yet against a real antenna.
- The file for a 3D printer was checked by its geometry on 130 made-up bodies: closed, no part
  inside out, no overhang over 45 degrees. None has been printed yet. The `.glb` file passes the
  [validator of Khronos](https://github.com/KhronosGroup/glTF-Validator) and has not been opened in
  Blender yet.
- An aircraft that is missed because two messages came at once looks like one that is
  usually heard there. Above busy airspace that share grows. [Counting the
  messages](#how-many-of-the-messages-arrive) tells the two apart, with the box's own decoder.
- The share of the messages received was checked with made-up traffic, and counted once on a real
  antenna for two hours of aircraft: it fell with the distance from 43 to 16 % and rose with the
  level, as it should. A whole day and ships are still to come
  ([#473](https://github.com/fantuznet/SDR-revival/issues/473), which lists the checks for all
  the chapters). It cannot say whether two messages at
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
side in tables, which gave the idea for the chapter on two antennas.
[graphs1090](https://github.com/wiedehopf/graphs1090) plots messages and
aircraft over time, and [signalstats1090](https://pypi.org/project/signalstats1090/) also levels and
distances. They show how many messages came, not how many of those that were sent. For the land,
[SPLAT!](https://www.qsl.net/k/kd2bd/splat.html) and the [Meshtastic Site
Planner](https://github.com/meshtastic/meshtastic-site-planner) built on it draw
coverage maps with the full Longley-Rice model, one frequency per run; use them
to plan a transmitter. For single bands, others draw what an antenna hears by direction:
[SatNOGS stations](https://community.libre.space/t/station-demoded-data-az-el-plot-with-data-until-2019-09-18/4709)
over azimuth and elevation, [gpsprof](https://man.archlinux.org/man/gpsprof.1.en) of gpsd for GPS
satellites, and [WSPR](https://wspr.bsdworld.org/examples/F4WFX.html) to compare antennas on short wave.
We found none that puts the bands of one antenna side by side with what each missed.
This map adds other bands than
ADS-B, the terrain on the way of each signal, the comparison between antenna
setups, the planner and the advice, without an outside service.

## API

| Request | What |
| --- | --- |
| `GET /api/reception?days=30&kind=&device=&setup=&survey=` | points, directions, sky pattern, helper, change. `days=0`: everything kept |
| `GET /api/reception/space?days=30&kind=&device=&setup=` | aircraft heard and missed: by distance, reason and direction, the distance at which half and 9 of 10 are heard at 13 heights, the gain pattern, and what 3, 6 and 10 dB more would bring |
| `GET /api/reception/two?days=30&a=&b=` | two antennas, each `setup.radio` (`2.rtl`; empty: two radios of today, or one before and after its change): both covered spaces, what only one of them covers, and for two radios of the same time the minutes heard by one, both or neither |
| `GET /api/reception/hours?days=30&device=&setup=&zone=Europe/Zurich` | by hour of the day on the clock of `zone` (without it, that of the box): share heard and expected with its range, level against the usual, aircraft at once, the stretches that are clearly worse, and the finding in words |
| `GET /api/reception/day` | the last seven days per radio: aircraft minutes there and heard for every hour since 1970, and the times when nothing was recorded |
| `GET /api/reception/day?hour=499500&device=` | the flights of that hour as differences from minute to minute: seconds, east and north of the antenna in steps of `xy_km`, height in steps of `alt_m`, heard or missed |
| `GET /api/reception/count?days=30&kind=&device=&setup=` | share of the messages of aircraft and ships that arrived: by distance, direction and level, and why the others are lost. `null` where nothing was counted |
| `GET /api/reception/never?days=30&kind=&device=&setup=` | the box's own count beside that of the comparisons with adsb.fi, by distance, height and direction, and the last comparisons. Asks nobody but the box |
| `GET /api/reception/site` | terrain relief within 50 km, and per antenna height how high above the ground something has to be to be in direct sight. `fresh=true`: look for new tiles first |
| `GET /api/reception/land?height=&other=10&relief=true` | the land up to 200 km around for an antenna `height` metres up and a station `other` metres above the ground: heights, ridges, scatter angle and echoes per place, packed as base64 (`sdrdsp/propagation/land.py` says how). `relief=false`: without the heights |
| `GET /api/reception/path?lat=&lon=&alt=&kind=&device=` | one place: terrain cut, ridges, ways and their loss, reflecting slopes. For a station on the ground `agl=` (its antenna in metres) in place of `alt=`, `freq=` in Hz, and `bands=` for the loss on up to 12 frequencies |
| `GET /api/reception/plan?height=&lat=&lon=` | another height, here or at another place, against the antenna as it stands; `heard`: the share of the aircraft minutes from there, by distance and direction, or `unsure`: why nobody can say |
| `GET /api/reception/spots?height=&within=5` | the places within that many kilometres (0.5 to 20) with the widest view, against the antenna as it stands |
| `GET /api/reception/kml?days=30&kind=&device=&setup=` | the map as a file for Google Earth, with the exact position |
| `GET /api/reception/balloons?days=30&device=&setup=` | weather balloons: frames received and sent by height above the horizon and by distance, and the flights |
| `GET /api/reception/balloon?id=` | the way of one flight, a point a minute, with the frames since the point before and what the land hides |
| `GET /api/reception/fixed?days=30&device=&setup=` | senders that never move: per band and direction how many should be heard and are, and for each sender the way, the loss, the dB to spare, the level and when it was heard |
| `GET /api/reception/bands?days=30&setup=` | every band and radio: antenna, seconds listened, gains, and per source heard and due by direction and height above the horizon, reach, level; `findings` across bands, and `idle`: the sources without a result |
| `GET /api/reception/solid?format=stl&shape=half&size=120&stretch=0` | the covered space for a 3D printer: `shape` is `far`, `half` or `most`, `size` the largest side in mm (40 to 400), `stretch=0` as tall as prints well. Takes `days`, `kind`, `device` and `setup` too |
| `GET /api/reception/solid?format=glb&stretch=12&terrain=false` | all three shapes for Blender and other 3D programs. `terrain=true`: with the land, which shows where the antenna stands |
| `GET /api/reception/trend` | level and area per day, and the warning if there is one |
| `GET /api/reception/live?trail=900` | senders heard in the last minutes with their path, and their way over that many seconds. Without `trail` only the aircraft of the last minute. With no sender: `receiving` (does an aircraft receiver run; null without a station for it) and `last` (time of the last aircraft of the last day) |
| `GET /api/reception/layer?days=30` | points, reach and terrain limits for the traffic map; 204 when there are none |
| `POST /api/reception/setup` | `{"label": "On the mast"}`: the antenna changed now |
| `POST /api/reception/restart` | forget everything and read the stored decodes again |

With `sdrbox serve --simulate demo` everything is made up: a valley with a
ridge to the east, an antenna that stood behind a chimney and was moved, and
a metal roof still in its way to the south-southwest.
