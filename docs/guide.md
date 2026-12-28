# The Guide page

**Guide** (`/guide`) is a tab of the [dashboard](dashboard.md). It answers
"what can I do with this box, and where do I start?" with nine goals. Each goal is
a short path through panels that are there anyway, in an order that makes
sense.

![The Guide page: goals, and the steps to one of them (simulated radios)](img/dashboard-guide.png)

| Goal | Steps | What it takes |
| --- | --- | --- |
| **First steps** | Radios, position, country, live spectrum, a station that decodes, the map | Any supported radio with an antenna |
| **Calibrate the radios with a GPS clock** | Lock, 10 MHz to a radio, tell the box to expect it, [measure it against DAB+](clock-reference.md#is-the-10-mhz-right-measure-it-against-dab), correct the radios without a clock input, [see that the clock does not disturb the antenna](checkup.md#does-a-reference-clock-leak), follow it over days | A GPS clock with a 10 MHz output, a radio with a clock input |
| **Find the best place for the antenna** | Aircraft, gain, [survey](antenna-survey.md), [signal counts by band](antenna-survey.md#compare-signal-counts-by-band), [aircraft it misses](adsb.md#what-the-antenna-misses), [3D shape](reception-3d.md), move and compare | A 1090 MHz antenna |
| **Find a transmitter with a Yagi** | Pick the signal, draw the antenna's pattern, test how well you point, first bearing, second bearing from another place, go there, all on the [Point page](pointing.md) | A directional antenna, a phone, a radio you can carry |
| **Catch a weather satellite** | Position, antenna, timetable, [where it will fly](pointing.md#satellite), recording, [picture](satellite-pictures.md) | An antenna for 137 MHz, SatDump |
| **Hear amateur satellites and the ISS** | Position, antenna, [which passes are worth it](amateur-satellites.md#which-passes-are-worth-it), where they fly, timetable, what they sent | An antenna for 435 to 438 MHz |
| **Watch DMR and TETRA networks** | Self-test, one radio, [several radios](network-watch.md), read the result, [changes over days](network-watch.md#history-over-days), hear a [clear call](clear-traffic.md) of an amateur repeater | A radio for 400 to 470 MHz |
| **Let the box run by itself** | [Timetable](maintenance.md#schedules-on-a-box-left-alone), [who gets which radio](radio-plan.md), recovery, alerts, backup | A box that stays on |
| **Try the tools without a radio** | An [experiment](inventions.md), a made-up network, a made-up noise map | Nothing |

## How it works

1. Choose a goal. Its steps say what to do, how to see that it worked and
   what the step takes.
2. Press **Open ...** at a step. The dashboard opens the right page at the
   right panel, and a strip at the bottom of the screen goes along. It
   repeats what to do.
3. Do it. When the box sees the result, the strip says **done**, and
   **Next** leads to the step after it.

![On a phone: the goals, the steps of one goal, and the strip on the Point page after a bearing was saved (simulated radios)](img/guide-phone.png)

**Hide** folds the strip to one line, ✕ closes it. The step stands in the
address (`?guide=clock.measure`), so Back, a reload and a bookmark work. The
Guide page opens at the goal that this browser followed last.

New to the box? [Your first evening with it](first-evening.md) is the same in one read, with
what came out on real radios. If something does not work, look in
[Troubleshooting](troubleshooting.md). The page links to both.

## Field tests

The last panel of the page, **Field tests**, lists what was seen to work on a real radio and
what nobody has tried yet. You can note there what works on your box, with the day and the
radio: [field-tests.md](field-tests.md).

## Where the ticks come from

From the box, not from you. A step is done when its trace is there: a
measurement in the clock log, two bearings that cross, a finished survey, a
picture from a pass. So work from before counts too, on the first visit. A step
that was done once stays done. If it is not true at the moment, such as a GPS
clock that is unplugged, the step says so in a line that begins with "Now:".

Some steps leave no trace, such as looking at the live spectrum. There, press
**I did this**. **Not done yet** takes it back. What the box sees wins over a
tick by hand.

Looking costs little. The box reads what it has kept, at most every four
seconds and only while a Guide page or a strip is open. It opens no radio,
starts no program and asks nothing on the internet.

## What this box cannot do

A step that needs something this box does not have says **not on this box** and
why: no GPS clock on USB, no radio that reaches 137 MHz, SatDump not installed.
It does not count for the goal, and the text stays readable. The step opens by
itself when the hardware is there.

On a box with no radio connected the page starts with **Try the tools without a
radio**.

## Where it is kept

`guide.json` in the data folder (`/var/lib/sdrbox` on a packaged install):
which steps were done, when, and whether the box or you said so. No places, no
frequencies, nothing that was received. Delete the file to start again: the
steps that the box can see come back by themselves. The demo mode writes
nothing.

If another program has the file open on Windows, the Guide retries the
read for up to a second. If the file still cannot be opened at startup or
exceeds 64 KiB, the Guide leaves it untouched and warns in the log.
New ticks then last only for that session. Restore access to the file and
restart the dashboard to load the saved ticks.

`GET /api/guide` returns the goals and steps with their state. `POST
/api/guide/done` with `{"step": "listen", "done": true}` sets or takes back a
tick.

## Limits

- The ticks were tested with made-up radios and with records in the formats
  that the tools write. Nobody has followed the paths on a real box with a real
  phone yet ([issue 424](https://github.com/fantuznet/SDR-revival/issues/424)).
- The strip explains and leads. It presses no buttons and starts no radio.
- "Done" says that the step's trace is there. How good a survey or a bearing
  is, the tool itself says.

## Why it is built this way

- **A page of goals and help at the place, not a tour at the first start.**
  In a [study of tutorials in mobile apps](https://www.nngroup.com/articles/mobile-tutorials/)
  people who read one first did no better at the task than people who skipped
  it. Help at the moment of use is what the authors advise.
- **Completion comes from the system.** Grafana's
  [interactive guides](https://grafana.com/docs/plugins/grafana-pathfinder-app/latest/getting-started/)
  stand beside the page they explain and check a step by themselves where they
  can. This page does the same, with a tick by hand for the rest.
- **No new functions.** Every step opens a panel that exists. To add or change
  one, edit `sdrbox/guidepaths.py`; its check is a function in
  `guidechecks.py`. `tests/test_guide.py` fails when a step names a panel, a
  button or a document that is no longer there.
