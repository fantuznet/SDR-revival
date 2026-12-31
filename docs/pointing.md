# Point a directional antenna by hand

The dashboard's **Point** page (`/point`) helps when you hold a directional
antenna, a Yagi for example, and look for the best direction. It is made for a
phone outdoors: large numbers, a tone, and one large button. It works on a PC
too.

| Tab | What it does |
| --- | --- |
| **Hunt** | Keeps bearings. Two or more from different places cross at the transmitter |
| **Pattern** | Draws the level all around while you turn the antenna once, and says where the signal comes from, how wide the beam is and how much weaker the back is |
| **Satellite** | Shows where to point through a pass, live, with the Doppler shift |
| **Check** | Compares what you read with directions that are known, and says how far your antenna, phone and hand are off |

Outside in the dark, choose **Night** at the top of the page: it then gives off red
light only, and your eyes stay used to the dark
([colours](dashboard.md#light-dark-and-night)). For a satellite pass or a hunt after
sunset, choose it before you go out.

You turn the antenna. Nothing here drives a rotor, and nothing transmits. New to
it? The [Guide page](guide.md) leads through a hunt step by step.

> The page is tested with simulated radios, a made-up antenna and made-up
> compass readings. It has not been tried with a real Yagi and a real phone yet:
> [#414](https://github.com/fantuznet/SDR-revival/issues/414) lists what to check.

For two nearby antennas, see [level sweeps with one or two receivers and
offline phase checks](bearing.md).

## What you need

- A radio that no station uses, with the directional antenna on it, or one whose station
  [records the signal](#while-a-station-records) right now. The radio
  stays with the box, so either the cable reaches, or the box comes along: a
  laptop or a Raspberry Pi with a battery.
- A phone or PC with the dashboard open. For the phone's compass and position
  the browser wants the box's `https://` address:
  [phone location](tracks.md#phone-location-for-fox-hunts-and-rf-surveys).

## The meter

**Start** opens the live spectrum of the radio and measures one channel ten
times a second, from every sample that the radio sends (up to 3 million a
second). The large number is the level **over the noise** beside the
channel, in dB. The bar and the tone use the same scale:

- The strongest level of the last 20 seconds is always near the top, so a
  strong signal does not run off the scale.
- **Scale** 40 dB shows everything, 10 dB makes small differences plain. Use the
  fine scale to find the exact maximum.
- **Tone: signal** climbs from 300 Hz to 2 kHz as the signal gets stronger.
  **Tone: aim** climbs as you turn towards the chosen aim or satellite.

Keep the gain **fixed**, which is the default. With automatic gain the radio
evens out the very differences you are looking for. Close to a transmitter the
radio is overdriven, and then the strongest direction shows less than there is.
After half a second of that the page takes 10 dB off the gain and says so. When
that is not enough, put an attenuator in the cable.

Under **Radio and frequency**:

- **The signal: comes and goes** is for a beacon with short pulses (a tracking
  collar, for example) or for Morse. The meter then goes by the
  strongest 8 ms of each tenth of a second and holds it for 1.5 seconds, so that
  the pauses do not count as a weak direction.
- **Width** should be as wide as the signal. A wider channel lets more noise in.

Cheap radios and cheap transmitters are some kHz off. When a signal beside the
channel is the stronger one, the page says **A signal is 4.2 kHz higher** and one
tap centres the meter on it.

With the tone off, the meter pauses while the screen is off or another tab is
in front.

## Which way the antenna points

Three ways, all in degrees from true north:

- **Tap or drag** the needle on the rose. The buttons beside it move it by 1° or
  5°, and the arrow keys work too.
- **Type** the direction.
- **Use this phone's compass.** Lay the phone flat on the boom with its top edge
  forward, or hold it upright so that the back camera looks where the antenna
  points. Either way it also measures how high the antenna points. iPhones, and
  Chrome in time, ask first whether the page may use the motion sensors.

The needle follows the phone's **gyroscope**, which is quick, smooth and does not
know metal. The compass, averaged over four seconds, tells it where north is. A
phone without a gyroscope uses the compass alone. An iPhone reads its compass only
while it lies flat, so in the upright position the page asks you now and then to
lay it flat for a moment.

A level takes a moment from the antenna to the page, and Wi-Fi brings several at
once. Each one carries the time it was measured, and the page looks up where the
antenna pointed at that time.

A phone's compass counts from magnetic north. The page adds the declination of
your position (World Magnetic Model 2025).

Metal pulls a compass, and a Yagi is metal. Check it before you trust it: aim at
a direction you know, choose it under **Aim at** (the sun, a repeater, a place),
and tap **It points at … now**. The page keeps the difference as a correction
until you forget it. Correct again when you move the phone on the antenna. The
[Check tab](#check) finds the correction from several directions, which is better:
metal pulls the needle one way on one side and the other way on the opposite one.

**North up** or **Antenna up** turns the rose the way you like to read it.

## Aim at something

**Aim at** offers what the box knows, and the page then says how far to turn:

- where the bearings of the hunt cross, and the place where the next bearing
  would help most
- the sun, while it is up
- the weak side of the [3D reception map](reception-3d.md): the direction where
  a directional antenna would add the most
- repeaters and beacons from the RF map's directory, with their frequency
- a direction, a locator or coordinates that you type

## Hunt

1. Set the frequency, start the meter and turn the antenna.
2. The rose paints the level of every direction you pointed to in the last
   minute. When you swing past the signal on both sides, the page offers the
   direction around which the levels are the same to the left and to the right:
   **Strongest in the last minute at 123°**.
3. Choose the box, this phone's position, or type a locator or coordinates.
   The phone needs trusted HTTPS or localhost and permission to use location.
   If you switch to the box or type while waiting, the late phone fix is ignored.
4. Save the bearing, walk or drive to another place, and do it again.

With one bearing the page says which way to walk for the second one: to the side.
With two or more it names the place **where the next bearing helps most**, and how
much smaller the area would get. The map shows that place as a dashed circle.

One bearing taken from a reflection can ruin a crossing. From four bearings on,
the box looks for the place to which most of them point. The others are marked
**does not fit the others** and left out, but kept: you decide whether to delete
them. When no majority agrees it uses all of them and says that they disagree. In
simulated hunts with one wrong bearing among five the crossing was 280 m off in
the middle case, against 880 m without this.

The readings are the same as in the [Fox hunt panel](tracks.md#fox-hunt), and
both show them. The page opens the newest hunt until you name one. The [traffic
map](traffic-map.md) draws each bearing as a line, as wide as it is unsure,
with the crossing and the area around it.

## Pattern

Use a signal that stays on: a beacon, a repeater that is held open, or a
broadcast station. For one with pauses choose **comes and goes** first.

- **With the compass**, tap **Start** and turn once around in about a minute. Go
  on past the start: the page stops by itself. **There and back** turns once
  each way, which takes out whatever still lags behind.
- **By hand**, choose a step (10°, 15°, 30° or 45°). At each stop hold the
  antenna still and tap the large button. The last stop is the first one again.

| Number | How it is found |
| --- | --- |
| **Signal from** | The direction around which the pattern mirrors best. A Yagi is the same on both sides, and its flanks change by more per degree than its top, where fading decides which reading happens to be the highest. The noise is taken off first |
| **Sure to about** | About one standard deviation, from how much the two sides differ, the width of the beam, the step, and 5° for the hand and the compass (3° when a whole turn has corrected the compass) |
| **Beam** | Degrees between the two 3 dB points |
| **Front to back** | The strongest direction against the opposite one (± 15°). "≥" means that the back is lost in the noise |
| **Over the noise** | The strongest direction |

**A whole turn corrects the compass.** The metal of the antenna turns with the
phone, so what it adds on one side it takes away on the other. The box therefore
takes the shape of the turn from the gyroscope, and north from the average of the
compass over all sides. It says so when that moved something by more than 5°.

The page also says when the numbers deserve doubt: the signal changed while you
turned, it comes and goes, you turned too fast, the radio was overdriven, the gain
was automatic, or a second direction is almost as strong (a reflection, for
example).

How far 200 simulated sweeps each were off (root mean square, one turn in a
minute, a beam of 54°):

| Fading | Metal pulls the compass by | Middle of the 3 dB points, compass alone | Now |
| --- | --- | --- | --- |
| none | nothing | 0.4° | 0.2° |
| 1.5 dB | nothing | 4.9° | 1.9° |
| none | up to 10° | 6.5° | 0.2° |
| 1.5 dB | up to 10° | 8.0° | 2.0° |
| 1.5 dB | up to 20° | 14.5° | 1.9° |

Reflections from houses and hills are not in that test, and they cause larger
errors. With 3 dB of fading and a beam of 65° the errors reached 8.5°, and about
six in ten bearings were within the ± that the page gave.

The box keeps the last 50 sweeps. **Compare** puts one over another: another
antenna, another height, last year. The strength is only compared when radio,
gain, width and frequency were the same.

## Satellite

Choose a satellite. Before it rises the page counts down and shows where it
rises, how high it gets and where it sets. During the pass it shows direction,
height, distance and Doppler shift, and says **Turn right 12°, up 5°**. The
meter follows the Doppler shift. The grey edge of the rose is terrain that hides
the sky from the box's antenna, once the
[3D reception map](reception-3d.md) knows it.

The satellites are the amateur satellites of the
[pass planner](amateur-satellites.md), those of the traffic map (`map: satellites:`,
and those of your [schedules](../sdrbox/README.md#schedules-and-satellite-passes)) and
of the Ham info panel (`ham: satellites:`):

```yaml
map:
  satellites: [ISS, SO-50]
```

A link can open a pass: `/point?sat=ISS&freq=145800000`. The page also takes
`radio=`, `width=`, `hunt=`, `bearing=` and `mode=hunt|sweep|sat|check`.

### A dish

[Weather satellites](weather-satellites.md) at 1.7 GHz need a dish. The page knows them all, also
those that no schedule names, and one that stands still. Type two things once:

- **Dish, cm**: the rose shows its beam as a ring around the satellite, and **On the aim** then
  means that less than 1 dB is lost: within 4.5° for 80 cm, not 4° as for a Yagi.
- **Beam above the phone**: a TV dish looks some 25° higher than its face, and as much lower when it
  hangs upside down (−25). Hold the phone flat against the back of the dish. The strongest signal of a
  satellite whose place is known gives the exact number.

**Listen to** has the signals of the satellite with their width. The level is that of the whole
signal, up to 3.5 MHz. Of a signal as wide as the recording (HRPT at 2.5 MS/s) the middle counts, and
the edges stand for the noise, so the number is lower than the real one. The best direction is the same.

### While a station records

A radio that records cannot be tuned a second time. When the frequency lies inside what the station
records, the meter reads along in the file that grows, a moment behind. It takes nothing from the
recording. The gain stays that of the station. This works for stations that record
(`run: recorder`, `sdrdsp` with `command: record`), not for decoders.

The angles were compared with PyEphem over two passes: within 0.04°, 0.5 km and
5 m/s.

The page says how old the orbit is once it is more than 14 days: a low satellite
drifts away from it by some kilometres a day, which is seconds in time and some
degrees overhead. It also says when the clocks of the phone and the box differ.

## Check

How good is your bearing? Point at something whose direction is known and compare:

1. Choose it under **Aim at**: a repeater or a beacon that you receive, the sun, or
   a place. The rose does not show where it is, or everybody would find it there.
2. Find it with the antenna by its signal, or by eye.
3. Tap **Compare**. When you swung past the signal on both sides, the page also
   offers the strongest direction of the last minute.

After three checks in different directions the page says how far you are off on
average and by how much it varies. With one tap the average becomes the compass
correction, and the variation becomes the ± of new bearings in a hunt. The phone
flat on the boom, the phone upright, and directions set by hand each count on
their own. The newest 20 checks of each count.

This is also a good first step with a new antenna: nothing can go wrong, and you
learn how sure your bearings are before you look for something unknown.

## When the phone loses the box

Outdoors the Wi-Fi of the box may not reach everywhere. A bearing, a sweep or a
check that the box did not get stays in the phone's browser, also when you close
the page, and goes to the box as soon as it answers. It keeps the time when it was
taken, and nothing is saved twice.

A page that was loaded again in the middle of a sweep offers to go on where it
stopped, for half an hour.

## On the command line

```sh
sdrbox pointing list          # saved sweeps
sdrbox pointing show ID       # one of them in words (--json: everything)
sdrbox pointing pass ISS      # direction and height through the next pass
sdrbox pointing checks        # how far off you were at known directions
```

Sweeps are files in `<data dir>/pointing/`. Each one also downloads as CSV.

| Request | Answer |
| --- | --- |
| `GET /api/point?lat=&lon=` | Position, declination, sun, saved sweeps, checks |
| `GET /api/point/aims` | Known stations, the weak side, the terrain's skyline |
| `GET /api/point/passes?lat=&lon=` | The next pass of each satellite |
| `GET /api/point/pass?sat=ISS` | `[time, azimuth, elevation, km, km/s away]` every few seconds |
| `POST /api/point/sweep` | Keeps `samples: [[bearing, level, noise, seconds], …]` and answers with the result. A sample may go on with the gyroscope's angle and the compass's bearing. `signal: "pulsed"` for one that comes and goes; `hot` is the share of overdriven readings; a `key` that is known already is not saved again |
| `GET`, `DELETE /api/point/sweep/ID` | One sweep; `ID.csv` for a table |
| `POST /api/point/check` | Keeps `{true, measured, correction, by, label}` and answers with all checks and what they say |
| `DELETE /api/point/check/ID` | Forgets one |

Without `lat` and `lon` the box's own position counts.

## How other projects do it

- [SDR ProTrack](https://www.rtl-sdr.com/sdr-protrack-an-android-radio-direction-finding-app-for-rtl-sdr-with-directional-antenna/)
  is an Android app for an RTL-SDR and a Yagi. It uses the phone's compass and
  points to the strongest signal. Here the radio may be any of the box's, and
  the phone needs no app.
- [Hackaday's field test of an HB9CV antenna](https://hackaday.com/2025/05/21/field-testing-an-antenna-using-a-field)
  draws the polar pattern from readings taken by hand and typed into a
  spreadsheet. The **Pattern** tab is that procedure without the spreadsheet.
- [gr-radiationpattern](https://github.com/luelista/gr-radiationpattern) turns
  the antenna with a stepper motor and records the level with GNU Radio. More
  exact, and it needs the turntable.
- [df-aggregator](https://github.com/ckoval7/df-aggregator) collects bearings
  from several direction finders and draws an ellipse around where they cross.
  The hunt here weighs each bearing by how sure it is and how far away it was
  taken, and leaves out those that do not fit.
- Biologists find animals with a Yagi and a radio collar. A
  [study of such bearings](https://pmc.ncbi.nlm.nih.gov/articles/PMC6058391/)
  compares ways to cross them and advises more than three. The hunt here takes the
  same idea: a bearing that is far off must not count more than one that is just
  out.
- [A drone that turns to find a radio tag](https://arxiv.org/abs/1808.04438)
  compares the whole turn with the antenna's pattern and not only its peak. The
  **Pattern** tab needs no known pattern: it only takes it to be the same on both
  sides.
- [Chrome's notes on device orientation](https://developer.chrome.com/blog/device-orientation-changes)
  explain why a page gets the gyroscope and the compass as two separate angles.
- [Look4Sat](https://f-droid.org/en/packages/com.rtbishop.look4sat/) shows a pass
  as a polar path on a phone. The **Satellite** tab adds the level of your own
  radio to it.
- PortaPack Mayhem's Fox Hunt and Level apps are the model for the meter and its
  tone.
