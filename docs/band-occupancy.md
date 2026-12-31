# Band occupancy

Which channels of a band are in use, at which hours, over days. One radio looks at every
channel of a band again and again, the box adds the looks up by the hour, and the panel
**Band occupancy** on the [Spectrum page](dashboard.md#pages) draws them: frequency across,
time down, the brighter (on a light page the darker) the more a channel was in use.

It answers questions like: when is the 2 m repeater busy, which PMR channel is free in the
evening, does something new send at night, is this carrier on all day?

It only receives, and it notes only that a channel is in use, never what is said there.

## Start it

On the Spectrum page, under **Band occupancy**: pick a radio, pick a band or type two
frequencies, and press **Start**. It listens until you press **Stop** or another station
takes the radio. Numbers come after a minute. A day shows a rhythm, a week shows the
difference between weekdays and the weekend.

A radio that is reserved, for example for a satellite pass, is not taken without asking
([who gets the radio](radio-plan.md)).

## Every night

As a station with a schedule in the stations file it takes turns with other stations. Here
one RTL-SDR stick does 2 m from 22:00 to 06:00 and is free for something else by day:

```yaml
stations:
  2m-nights:
    device: rtl-v3
    run: sdrdsp
    command: occupancy
    span: 144M:146M
    gain: 30           # one fixed gain, or the nights do not compare
    autostart: false

schedules:
  2m-every-night:
    station: 2m-nights
    at: daily 22:00
    duration: 8h
    priority: 2        # a satellite pass with a higher number goes first
```

The hours by day are then hatched in the map: nobody listened.

More keys of the station:

| Key | Meaning | Without it |
| --- | --- | --- |
| `span` | the band, `LOW:HIGH` | needed |
| `channel` | width of a channel, 1 kHz to 10 MHz | the narrowest usual width that fits 800 channels: 6.25 kHz up to 500 kHz, 12.5 kHz up to about 10 MHz, then 25, 50, 100, 200 and 500 kHz |
| `threshold` | dB over the noise that count as in use, 3 to 40 | 6 |
| `every` | seconds per line of the job, 5 to 600 | 60 |
| `gain` | gain in dB | the radio's usual one, or what the box [tuned](gain.md) |
| `rate` | sample rate | the slowest from 2.4 MS/s |

## What it measures

The band is cut into channels of one width. The first one has its middle on the lowest
frequency of the band. A radio that cannot take the band at once goes round in slices: 2 m takes an
RTL-SDR two slices and 0.6 seconds a round, the airband (118 to 137 MHz) 11 slices and
3.3 seconds. A look lasts 0.1 seconds. In that look a channel is in use when its mean power
is 6 dB above the noise.

* **In use** is the number of looks in which the channel was in use, divided by all looks
  it got. This is the occupancy of ITU-R SM.1880.
* **Over the noise** is the strongest look, in dB.
* The noise is the level under which a fifth of the slice stays. A slice that seems much
  noisier than the quiet ones is judged by theirs, so a slice full of DAB is seen as full.
* The outer fifth of the sample rate is not used, nor the spike in the middle of every
  receiver. The middle moves with each line, so that no channel stays hidden behind it.
* The gain is **fixed**. An automatic gain turns the radio down when a strong station
  comes, and the weak channels would seem to go off the air at the same time.

## Reading the map

* **Hour of the day** lays all chosen days on top of each other, by the clock of the box.
  **Every hour in turn** has the newest on top: a row is one hour up to 8 days, 3 hours up
  to 31 days, a day up to 100 days, and a week beyond that.
* **Hatched** means that nobody listened. That is not the same as silent.
* The scale is stretched at its low end: the middle of the colours is 25 %, so that a
  channel used one minute in the hour is still seen. Any use at all is shown.
* Point at the map, tap it, or go there with the Tab key and use the arrow keys: the line
  below says the channel, the time, the share, and how long the radio measured. Page up and
  Page down go ten channels, Home and End to the ends of the band.
* Where the window has fewer pixels than the band has channels, a column shows the
  busiest of its channels.
* **Busiest channels** lists up to 15. A signal wider than a channel counts once.
* When the gain or the threshold changed in the chosen time, a line says so.

## Limits

* A wide band is sampled, not watched. With 11 slices each channel is heard about 6 % of
  the time. Over an hour that averages out for speech, but a burst every few minutes, such
  as a sensor, is mostly missed, and a burst shorter than the look counts only when it is strong.
* What the radio makes itself (carriers from its clock, mirror images, mixing products of
  strong stations) looks like a sender. A channel that is in use 100 % of the time, day and night,
  is often one of these. The [check-up](checkup.md) finds them.
* A radio that takes the whole band in one slice has no quiet slice to compare with. A
  band that is then full from end to end looks emptier than it is.
* Two channels closer than the channel width are one, and a strong station may spill into
  its neighbours.
* Levels depend on the antenna and gain. They compare within one radio, not between two.

## What is kept

The job prints one line a minute. The lines do not go into the message log. The box adds
them up in memory, and writes them every five minutes to `occupancy.db` beside the
[message store](../sdrbox/README.md#how-large-it-may-get): one packed row per radio, band
and hour. Measured with made-up busy bands: 11 kB a day for 2 m (161 channels) and
124 kB a day for the airband (761 channels), day and night. Rows older than 400 days go, and
the oldest when there are more than 20,000, about 100 MB at most. After a jump of the clock
nothing is dropped because of its age for a day.

The file is part of [backups](security.md#dashboard-backups) and moves to the data disk with the
messages. The demo mode shows made-up days, which are not kept.

## By hand and by address

```sh
python3 -m sdrdsp occupancy sim --span 144M:146M --every 5 --rounds 1    # no radio
python3 -m sdrdsp occupancy rtlsdr --span 144M:146M --gain 30
```

Every line is JSON: `first` and `step` say where the channels stand, `looked`, `on` and
`level` have one number for each channel, `noise_dbfs_hz` is the noise.

`GET /api/occupancy?days=7&band=rtl-v3:144000000:12500:161` answers with the bands that were
measured (`bands`), and for one of them (the newest without `band`):

| Field | Meaning |
| --- | --- |
| `over_days`, `by_hour` | `rows`: a base64 string per row with one byte per channel, 0 to 200 in steps of half a per cent, 255: nobody listened; `listened_s` and `noise_dbfs_hz` per row |
| `starts`, `step_h`, `until` | when the rows of `over_days` begin, how many hours each has, and where the last ends |
| `busiest` | `hz`, `share`, `level_db`, busiest `hour` and its `hour_share`, `last` |
| `gains`, `thresholds` | the settings that were used in this time |
| `radios`, `choices`, `running` | what the form offers, and what measures now |

`POST /api/occupancy/start` with `{"radio": "rtl-v3", "low": 144e6, "high": 146e6}` starts it,
and `channel`, `threshold` and `every` may be added. It stops like every station, with
`POST /api/stations/occupancy@rtl-v3/stop`.
