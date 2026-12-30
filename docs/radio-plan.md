# Who gets which radio, and when

A box has a few radios and many things that want them: stations that run all day, a
satellite pass at three in the morning, a watch over radio networks, somebody who starts
SDR++ for ten minutes. The panel **Who gets which radio** on the Overview shows, for every
radio, who has it now, what is planned, and what will go wrong if nobody does something.
The rules below decide who wins, so the answer is the same every time.

![The panel shows a line per radio, with planned runs as blocks and a warning above](img/radio-plan.png)

Nothing needs to be switched on. The panel only shows and warns. The rules work with the
`schedules:` you have ([schedules](../sdrbox/README.md#schedules-and-satellite-passes)); there
is no second timetable.

## What the panel shows

- **Now.** The station on the radio, since when, and who started it: the box itself, a
  schedule, a rule, a person at another computer, another box from the Fleet page. When the
  radio is borrowed, it says who gets it back and at what time.
- **A program that sdrbox did not start**, such as `airspy_rx` in a shell or SDR++, on a radio
  that is free. The box sees on the USB bus that something has the radio open, without opening
  it. Linux tells the name of another user's program only to root, so it may just say "a
  program". On Windows it cannot be seen.
- **Next.** Every planned run of the next 6 hours, 24 hours or 3 days, as a block on the
  line and in the list under **Everything planned**. Point at a block, or tap it, to read
  what it is.
- **Warnings, before it happens:** a run that will be left out, with the name of the winner
  and the rule; a run whose radio is unplugged, does not answer, was freed by hand, or is open in
  another program.
- **Last changes of hands:** when each radio went from whom to whom, and who asked for it.
- **Waits, tries again:** a run that has begun but has lost its program, with the reason.

The panel is drawn on the Overview. The [Fleet page](fleet.md#planned-on-all-boxes) has a line
for every radio of every paired box, for the next 24 hours. The [kiosk](kiosk.md) and the Fleet page
ask the same question before a start (below).

## Who goes first

1. **A transmission.** It pauses what would hear it, and nothing starts until it ends
   ([TX guard](rf-frontend.md)). None of the rules below can change that.
2. **A booking by a person.**
3. **A satellite pass that somebody picked by hand** in
   [Satellites worth recording](amateur-satellites.md).
4. **Planned runs of `schedules:`**, passes included. The higher `priority:` wins, and with
   the same priority the one that starts first. This is settled up to a day ahead, so a run
   that would be in the way of a more important one does not start at all. The loser is left
   out for good: it does not start late. A run that has begun is not interrupted by a later one.
5. **[Rules](maintenance.md#rules-react-to-what-the-box-hears) that start a station** when
   something is heard. They take a radio only when it is idle or runs its start-at-boot
   station, unless the rule says `preempt: true`.
6. **Everything else**: start-at-boot stations, stations started by hand, the
   [network watch](network-watch.md). They lend the radio to those above and get it back.

### Borrow and give back

- A run remembers what ran before it and starts that again at its end. If a booking and a
  schedule follow each other, the station from before the first one comes back.
- A run that records takes its radio 8 seconds before its time, because opening the radio takes
  that long. Another run is not cut for that: right after one it starts on time.
- If somebody stops the run, frees the radio or starts something else on it, the box leaves
  the radio to them. The run then ends as "cut short after 12 min", with the name of who did it.
- A radio that was freed by hand is free again after a run.
- When the radio is unplugged at that moment, the station starts when the radio is there again. The
  same holds after a transmission and after a [station check-up](checkup.md). It stays off when
  somebody stopped it, freed the radio or started something else there in the meantime.
- A run whose program breaks off is started again every 30 seconds, at most **20 times**,
  while its window is open. Then it is given up and the radio goes back. Between two tries the
  radio stays with the run, so nothing else is started there. The box does not try during a
  transmission, and not when somebody took the radio.
- **Measuring tools leave a run alone.** The noise reading of the
  [RF map](rf-map.md), gain tuning, the bladeRF calibration, the
  [station check-up](checkup.md) and the [antenna survey](antenna-survey.md) can pause or replace
  the station on a radio, but not while a run or a booking has it. They say who has it and until when. If a run begins while a
  tool has the radio, the tool has to go, and the station it paused comes back after the run.
- The [recovery of failed stations](maintenance.md#recovery-stations-come-back-by-themselves)
  leaves a radio alone while a run or a booking has it.

A schedule that should not take a radio from what a person started gets `preempt: false`. It
then waits until the radio is idle or runs its start-at-boot station, and starts late if its
window is still open:

```yaml
schedules:
  evening-airband:
    station: airband
    at: weekdays 18:00
    duration: 2h
    preempt: false        # default: true, take the radio and give it back afterwards
```

### Another radio, or a shorter run

A run that something is in the way of is left out, unless its schedule says what else would do:

```yaml
schedules:
  sensors-hour:
    station: [ism-airspy, ism-rtl]   # the first one whose radio is free
    at: daily 03:00
    duration: 1h
    at_least: 40m                    # or record a part of it, if it is this long
```

- **`station:` takes a list**, one station for each radio. The run goes to the first one whose
  radio is free for the whole time. A radio that is not plugged in comes last. Once a run has
  stopped something on a radio, it stays there. This works for satellite passes too.
- **`at_least:`** lets a run give up its beginning or its end. It gets the longest time that its radio
  is free, when that is long enough, and the panel says "shortened, … has airspy from 03:48".
  Another free radio comes first. It does not go with `tune: true`, where another pass is chosen.
- **No return for a moment.** When the next run on a radio begins within two minutes, the station
  that lent the radio does not come back in between: its listeners would be cut off twice. The
  panel says "kept for …". If the next run does not come, the station starts at once.

## A question before a start

A start that would cut something short is not carried out at once. The dashboard, the kiosk
and the Fleet page ask first:

> **airspy is in use**
> airspy records METEOR-M2-4 (meteor-passes) until 03:14.
>
> **Leave it** · **Start it at 03:14** · **Take the radio now**

It asks when a planned run or a booking has the radio, and when somebody at **another
computer** started what runs there. A start from another box also asks about every station
that is not the one the radio starts with. What the box does by itself is never asked: the
rules above settle it. With **Start it at** the station takes over when the run ends.

## Book a radio

**Book** beside a radio keeps it for ten minutes to 24 hours, from now or from a time you
give, for one of its stations or for **a program of your own**. The form says before you
book which runs will be left out for it. **30 min more** and **End booking** are in the
same place while it runs. A booking stays over a restart of the box.

From a shell on the box:

| Command | What it does |
| --- | --- |
| `sudo sdrbox plan show [--hours 24]` | the same as the panel, as text |
| `sudo sdrbox plan book airspy --for 30m [--at 21:00] [--station NAME] [--note TEXT]` | keeps a radio |
| `sudo sdrbox plan with airspy --for 10m -- COMMAND` | keeps the radio, runs the command, gives the radio back |
| `sudo sdrbox plan end ID` | ends a booking, or calls it off |

`sdrbox plan with` is for recordings by hand. The station on the radio stops, the program
runs, and the station comes back when the program ends, also when it fails:

```sh
sudo sdrbox plan with airspy --for 15m --note "pass by hand" -- \
    airspy_rx -r pass.raw -f 137.9 -a 2500000 -t 1
```

A radio with a run in progress is not taken without `--take`. The commands ask the dashboard
on the same box, with its login token: use `sudo`, or set `SDRBOX_TOKEN`.

## For scripts

`GET /api/radioplan?hours=24` has everything the panel shows. `POST /api/radioplan/book` takes
`{"radio": "airspy", "minutes": 30}` with `start` or `end` (ISO times), `station` and `note` if
wanted; `"check": true` only says what would be left out. `POST /api/radioplan/book/{id}` with
`end` or `minutes` moves its end, `DELETE` ends it.

A script that starts a station on a radio with a run gets status 409. The header
`X-Sdrbox-Kept` says which radio and until when. The same request with
`X-Sdrbox-Radio: take` takes the radio, with `X-Sdrbox-Radio: after` the station starts when
the run ends. Until 0.24 such a start cut the run short without a word.

Bookings and the last 200 changes of hands are in `/var/lib/sdrbox/radioplan.json`
(`--radioplan-file`).

## What is not proven yet

All of this ran on simulated radios, with a test for every rule. How it behaves on real
radios is to be tried: [#451](https://github.com/fantuznet/SDR-revival/issues/451). Two
limits are known:

- A program that opens a radio **without** booking it still blocks the next run. The panel
  warns while it is open; the box does not close other people's programs.
- What a run may do when something is in its way (another radio, a shorter time) stands in its
  schedule. The box does not guess that two stations are alike.

## How others do it

| Project | Who wins |
| --- | --- |
| [OpenWebRX](https://github.com/jketterl/openwebrx/wiki/Background-decoding) | Its scheduler uses a radio only while nobody listens; a listener who picks a profile always wins |
| [Tvheadend](https://tvheadend.org/d/514-how-to-give-live-tv-a-higher-priority-than-recordings) | Every subscription to a tuner has a number, and the higher one takes the tuner (a forum post gives 150 for live TV, 300 for a normal and 400 for an important recording) |
| [SatNOGS](https://community.libre.space/t/auto-scheduler-priorities-explained/8722) | The network plans passes per station; its auto-scheduler orders satellites by a priority from 0 to 1 |

sdrbox takes the numbers from the second and the plan ahead of time from the third. The first shows
why there is a question: a person should win, but should know what they stop.
