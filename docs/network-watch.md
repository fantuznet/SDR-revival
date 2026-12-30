# DMR, TETRA and TETRAPOL networks across several radios

One radio hears a slice of a band: about 2 MHz with an RTL-SDR, 4 MHz with a
bladeRF at the rates used here. A network is wider. Its cells or sites, their
control channels and the traffic channels are spread over many MHz, and DMR and
TETRA share some bands. TETRAPOL (Polycom, INPT) has a band of its own. The **network watch** divides that between the radios you
give it, follows each network to its neighbour cells and sites, finds the
frequencies behind DMR channel numbers and shows one view per network. It also keeps
[how full each site was](#history-over-days), for a year.

It is built on the box's own [TETRA](tetra.md), [DMR](dmr.md) and
[TETRAPOL](tetrapol.md) decoders and keeps their limits: only what a network says about itself. No voice, no messages, no
radio or talkgroup numbers, no decryption. Recording clear calls and texts is a separate job:
[clear-traffic.md](clear-traffic.md). Outside the amateur bands it is an
[exception for operators who are authorized for the network](clear-traffic.md#the-exception-for-skilled-licensed-operators).

![The panel: three radios divided over two bands, two TETRA networks and one DMR network (made-up signals)](img/network-watch.png)

## What each radio does

| Job | Radios | What it is for |
| --- | --- | --- |
| **Stays** on control channels | at most all but one | They say which cells or sites exist, and to which channels they send their radios. |
| **Visits** the other channels, slice after slice | the rest | Traffic channels handed out, neighbour cells and sites, and every other channel heard before. |
| **Searches** the rest of the chosen bands | the same ones, one slice per round | Finds what nobody announced. |

One radio alone does all three in turn. It then misses what a control channel says
while it is elsewhere, so two radios are where this starts to pay.

```mermaid
flowchart LR
    subgraph radios["sdrdsp netwatch, one per radio"]
        a["radio 1<br/>stays"]
        b["radio 2<br/>visits, searches"]
        c["radio 3<br/>visits, searches"]
    end
    radios -->|"one JSON line<br/>per finding"| store["message store"]
    store --> join["one view<br/>per network"]
    join --> plan["planner:<br/>who listens where"]
    plan -->|"new slices"| radios
    join --> panel["dashboard,<br/>sdrbox netwatch show"]
```

How the box shares out the work:

* A slice that holds more control channels goes first, then one whose control
  channels were heard handing out channels. The radio that hears them best takes
  it (in steps of 6 dB), then the narrowest one, which leaves a wide radio for
  the searching.
* A radio that missed a control channel 8 times while another radio heard it
  does not get that one.
* Channels are kept off the outer 10 % of a slice on each side, where the radios'
  filters fall off, and off its centre, where many radios have a spike of their own.
* The bands you choose decide where the search looks. A network with a control
  channel in these bands is [followed](#following-a-network) wherever it leads. What
  else was heard in other bands before is left alone.
* The search covers the bands without a gap, and takes the slice first that was not
  looked at for the longest time.
* A radio with nothing else to do listens to a control channel as a second ear.

What the radios find changes the plan. The box looks every 20 seconds and moves
radios at most once in three minutes, only when that covers a channel nobody
covered, or makes a round at least a quarter shorter. A radio whose part changed
starts its program again, which takes a few seconds; the others keep listening.

### Following a network

A control channel names the cells or sites next to it, and each of those names its
own neighbours. The radios go from one to the next and visit all their channels,
also outside the bands you picked, as far as the radios tune. A neighbour cell or
site that nobody heard in 40 looks is given up: it stays in the view as "no longer
visited", and comes back when a search passes and hears it. A channel outside the bands that
nobody has heard also has to be named twice before a radio goes there: now and then a broken
message passes its check, and one wrong number would cost a visit in every round.

Untick **Follow a network out of these bands** to stay inside, or set `follow: false`
in the stations file. The radios then leave the bands only for a traffic channel
that a control channel inside them hands out. A DMR site is followed once
the [frequency behind its channel number](#dmr-channel-numbers) is known.

## Start it

On the dashboard's **Decoders** page, open **Networks across radios**, tick the
radios and the bands, and press **Start**. Beside each band stands how many channels
were heard there in the period shown. **Show the plan** says first what each radio
would do. A radio that runs another job is taken over, as with every other
Start button. One that a planned run or a [booking](radio-plan.md) has at that moment joins the
watch when the run is over. A radio leaves the watch when you stop its job, free it or start another
station on it, and the others share its work. A schedule, such as a satellite pass,
takes a radio only for its run: afterwards it is part of the watch again, unless you
pressed **Stop** meanwhile. **Stop** ends the watch on all of them.

At the command line:

```sh
sdrbox netwatch bands                     # the bands to choose from
sdrbox netwatch plan --radio nesdr --radio hackrf --band tetra-420   # starts nothing
sdrbox netwatch show --hours 24           # one view per network
sdrbox netwatch history --days 30         # each site's load, new and silent ones
sdrbox netwatch summary                   # counts only: no names, no frequencies
```

`plan` uses the radios of your stations file and what the message store has about
the last day (`--hours`). `--no-follow` keeps it inside the bands. Add `--json` for
scripts. `summary` says how complete the view is, without anything that identifies a
network, so it can go into an issue.

To start with the box, add a section to `/etc/sdrbox/stations.yaml`:

```yaml
netwatch:
  radios: [nesdr, hackrf]           # names from devices:
  bands: [tetra-420, dmr-70cm]      # the default
  dwell: 10                         # seconds per slice, 2.5 to 3600
  follow: true                      # leave the bands with a network (the default)
  autostart: true
  plans:                            # DMR channel numbers you know, by network
    31 (small): {206: 438.2125M, 207: 438.5M}
```

A radio with another autostart station keeps that one. One that appears on USB
within ten minutes of the start still joins.

### Bands

| Name | What it covers |
| --- | --- |
| `tetra-420` (default) | TETRA base stations, 420-431 MHz |
| `tetra-460` | TETRA base stations, 460-470 MHz |
| `tetra-915` | TETRA base stations, 915-921 MHz |
| `tetra-410` | 410-420 MHz: mostly the radios' side, few base stations |
| `dmr-70cm` (default) | Amateur DMR repeaters, 438.2-439.425 MHz |
| `dmr-446` | Licence-free DMR446, 446.0-446.2 MHz |
| `dmr-uhf`, `dmr-uhf-low`, `dmr-vhf` | Business DMR, 440-470, 406.1-430 and 146-174 MHz |
| `tetrapol-390` | TETRAPOL base stations (Polycom, INPT), 390-395 MHz. Read [the note on the law](tetrapol.md) first |

Write your own as `tetra:423M-428M`, `dmr:438M-440M` or `tetra+dmr:460M-470M`.
In a wide band one radio takes long: `dmr-uhf` with an RTL-SDR has 16 slices of 10
seconds. The panel says how long a round and a whole search take.
It also names the parts of a band that are not searched: those that no radio reaches, as
with an Airspy HF+ above 260 MHz, and those beyond the 64 slices of one radio. The next start
begins with the parts not seen for longest.

## What the view shows

For each network:

* its cells or sites, those heard and those only announced, and which of them
  announce each other;
* its channels: **control**, **traffic** with how often a control channel handed
  it out, **data** and **more control** for the ones a TETRAPOL cell keeps for itself, or
  **neighbour**, with the channel number for DMR and TETRAPOL;
* for each channel, which radios hear it and how well, or that a radio listened
  there in vain, or that **no radio covers it yet**;
* security class and encryption flags, as in the TETRA and DMR panels;
* the share of time slots **in use** while a radio listened there: of four slots on a
  TETRA carrier, of two on a DMR channel. A TETRAPOL channel carries one call at a time.

Channels that name no network are listed on their own.

### What another box heard

When this box [keeps the messages of a paired one](fleet.md#one-message-log), the networks
have a choice of box beside the period: this one, another, or **All boxes** together. A
network or a channel that several boxes hear is one row then, and the name of a box stands
before its radio (`attic airspy 24 dB`). So a box with a small antenna shows what the one
in the attic adds. At the command line: `sdrbox netwatch show --box attic` or
`--all-boxes`, and the same for `summary`.

It is for looking only: which radio listens where is always planned from what this box
heard. The [history](#history-over-days) and the TETRA and DMR panels stay with this box too.

The first look at another box reads its whole period: a week of a busy box took a laptop
5 seconds. A box up to version 0.24.0 hands over no more than 8 kB of a result. Busy TETRA
slices are longer, so the panel says how many came without details.

### DMR channel numbers

A Tier III control channel names channels by number: "go to 206". The frequency
behind the number is in a table programmed into the network's radios. Some sites also
send it, many do not. The box takes it from the first of these that knows it, and the
view says which one it was:

| Shown as | Where the frequency comes from |
| --- | --- |
| sent by the site | The site sends it, in its channel plan or together with a grant. |
| from your list | Your `plans:` in the stations file. The network is named as in the view, `31 (small)`. |
| from a neighbour | Another site announces this one with the number of its control channel, and that control channel is heard. |
| sent by the site (own control channel) | The site announces the number of its own control channel. |
| from call timing | Calls begin on this carrier right after the number was handed out. |
| guessed from the grid | At least three known numbers lie on one grid, so the others should too. |

"Channel 91" without a frequency means that none of them knows it yet. If two of the
first four contradict each other, the view says so and uses the surer one.

**Call timing** needs a radio on the control channel while the carrier is watched, by
the same or another radio. After a grant a call starts within a second. The box counts,
for every carrier of a site, how many calls began just after each number was handed
out, and compares that with chance. A number counts as found with at least five calls,
of which it explains 30 % or more, when a call was on the carrier after 70 % of the
times it was handed out, and when all of this fits 3,000 times better than chance and
150 times better than the next number. It uses times and numbers only: who was sent
there is not decoded.

Two cases stay open on purpose. A carrier that is busy all the time has no calls that
begin, and a number that is handed out all the time fits everywhere. Quiet hours are
better for it. In 216 simulated hours with made-up calls, among them cases with half of
the grants lost, with a radio that only passed by, and with the right number never
received, no number got a wrong carrier.

**The grid** is a guess and marked as one. It counts when three quarters of all known
numbers fit steps of 6.25 to 25 kHz. A guess that nobody hears in 40 looks is no
longer visited.

### TETRAPOL channel numbers

A TETRAPOL cell also names channels by number and never sends the frequency. The box
finds the even grid on which the numbers and the carriers it hears agree, and marks the
result as "guessed from the grid": [how](tetrapol.md#channel-numbers). It needs three numbers with
a carrier, so the first frequencies come after some channels were handed out.

### Channels handed out

A control channel sends its radios to a traffic channel with a message that also
says who is called. The decoder takes the carrier or channel number and counts it.
The address in that message is stepped over: it is not in any result, log or
stored message, and tests check that. The traffic channel is then only looked at
like any other: how full its slots are and whether they are flagged encrypted.

TETRA messages that are encrypted themselves say nothing here, so a network with
air interface encryption shows its cells but few or no channels handed out. A
TETRAPOL message that hands out a channel also says whether the call is encrypted.

## History over days

![The history: a column per three hours, one cell that went silent and one site that is new (made-up load)](img/network-history.png)

**Over days** in the panel shows, for each cell or site, the share of its time slots in
use over the last 2, 7, 30, 90 or 365 days: by the hour, by three hours, by day, or by
week beyond 100 days. A dotted line means that a radio listened and did not hear the
site. A blank means that no radio listened, which says nothing about the site.

* **new**: heard for the first time in the last 48 hours, although a radio had listened
  on that frequency before.
* **silent**: its control channel was not heard any more in at least 24 different hours
  in which a radio listened there.
* **busiest from** names the hour of the day with the highest load, averaged over the
  chosen days.

The box writes this by itself, whenever a TETRA, DMR or network watch job runs, for
TETRAPOL too. One row
per channel and hour goes into `networks.db` beside the
[message store](../sdrbox/README.md#how-large-it-may-get), some minutes after the hour
ended. At the first start it reads back the last seven days from the messages. It
keeps up to 400 days or one million rows, about 80 MB, and drops the oldest first.
After a jump of the clock by more than two days nothing is dropped because of its age for
a day, and hours written with a clock that ran ahead count for nothing once it is right.
The file holds networks, sites, frequencies, levels and load, and nothing about who called. It
is part of [backups](security.md#dashboard-backups) and moves to the data disk with the
messages. The demo mode shows made-up days.

The load is a sample: a radio that visits a channel for 10 seconds in a round sees that
part only. Over hours that averages out, for a single hour with few visits it does not.
The load of a site is the mean of the channels heard there, so a site of which only the
control channel is heard looks emptier than it is.

### Radios agree on a frequency

A TETRA main carrier states its own frequency. That gives each radio's clock error,
and the same radio's DMR and TETRAPOL channels are corrected with it for half an hour. Results
of two radios that lie less than 6.25 kHz (TETRA) or 4.5 kHz (DMR and TETRAPOL) apart are one
channel. A cheap stick can be 28 kHz off at 420 MHz, more than one channel. It learns that from
two cells in one slice that are off by the same ppm, and from one cell only when `ppm` is set.

Where no TETRA cell is near, trunked DMR sites (Tier III) and TETRAPOL carriers tell the error
too. The sites stand on multiples of 12.5 kHz, the carriers on multiples of 5 kHz, and two or
more in one slice must be off by the same. On a real stick eight DMR channels of one network
agreed within 0.12 ppm, and with what TETRA had said just before. A TETRAPOL network on steps of
12.5 kHz tells nothing.
Nine conventional repeaters in the same hour were up to 1.6 ppm away from that, so they do not
count. This only works for a radio that is less than 3 ppm off, because further away the
channel beside could be meant. A radio that hears neither needs its `ppm` set
(`sdrbox calibrate`), else its DMR and TETRAPOL channels may show up a few kHz off, as rows of
their own.

## The job on one radio

The box runs this for you. It also works by hand, without the dashboard:

```sh
python3 -m sdrdsp netwatch demo                                   # self-test, no radio
python3 -m sdrdsp netwatch rtlsdr --slice tetra:424M --slice dmr:438.8M
python3 -m sdrdsp netwatch airspy --slice tetra+dmr:460M --search tetra+dmr:452M --dwell 10
python3 -m sdrdsp netwatch airspy --slice tetrapol:391.2M --slice tetrapol:393.2M
```

A round visits every `--slice` and then one `--search` slice. Each 2.5 s block is
decoded for the systems named in the slice and printed as one JSON line per system
when it has news, when a channel is handed out, during calls, and otherwise every 30
seconds. Under `watch` a line says how many blocks it stands for and, for DMR, when the
silent ones before it were. A
stations-file entry of its own is possible too, for a radio you want to keep on
fixed slices: `{device: nesdr, run: sdrdsp, command: netwatch, slices: ["tetra:420M"]}`.

Default sample rates are 2.4 MS/s (RTL-SDR), 2.5 (Airspy R2), 4 (HackRF) and
5 (bladeRF). The HackRF itself runs at 8 MS/s, and the program halves that. At 4 MS/s the
HackRF's own filter is too wide: a station 2.4 MHz from the middle of a slice came only 8 dB
weaker, 4 MHz away from its real place, and the watch followed channels that do not exist
([#444](https://github.com/fantuznet/SDR-revival/issues/444)). For a computer or a USB port
that cannot take 8 MS/s, `--rate 4M` reads the HackRF at 4 MS/s with a narrower filter. That
keeps out 16 dB more than before and makes the edges of a slice 5 dB weaker.

A computer that cannot keep up skips samples between blocks instead of
falling behind. Each line carries `overflows`, the number of times the radio's driver
reported lost samples inside the decoded blocks since the start: above 0, a call can
be missing ([monitoring.md](monitoring.md#lost-samples)).

## API

| Request | Result |
| --- | --- |
| `GET /api/netwatch?hours=24` | networks, radios, bands and the running watch. With `box=attic` or `box=*` the networks as [another box](#what-another-box-heard), or all, heard them; `boxes` lists the names |
| `GET /api/netwatch/history?days=7` | load and presence per site over time, 1 to 400 days |
| `POST /api/netwatch/plan` with `{"radios": ["nesdr", "hackrf"], "bands": ["tetra-420"], "dwell": 10, "follow": true}` | what each radio would do; starts nothing |
| `POST /api/netwatch/start`, same body | starts, or changes the running watch; empty lists mean the `netwatch:` section |
| `POST /api/netwatch/stop` | stops it on all its radios |

Bad input gets a 422, a start while the box transmits a 409.

## Limits

* 64 slices of each kind per radio, 16 bands, 400 channels in a plan, 300 channels
  per network and seven days of results in the view. `plans:` takes 50 networks with
  1,000 numbers each.
* The history shows the 400 channels that were heard in the most hours. A year of 60 channels
  is answered in about two seconds and then kept for the hour.
* While the box transmits near a slice, the radio pauses like every other station
  ([docs/transmit.md](transmit.md)).
* Traffic channels are visited, not followed call by call. A call lasts seconds and
  a visit comes once a round, so the view says which channels a network uses and
  how much, not every call.
* Radios on one antenna splitter hear the same signals. Radios on different
  antennas do not, and the levels in the view show it.

## How far it is proven

**On real networks**, on one Debian 13 box on 26 December 2026, a holiday morning
([#354](https://github.com/fantuznet/SDR-revival/issues/354)):

* TETRA with an Airspy R2 and a HackRF One, 65 minutes: five networks within the
  first minute, 22 cells, 11 channels heard directly. The HackRF stayed on the
  control channels, the Airspy visited and searched, and a channel that both
  heard was one row. Both kept the part they had at the start, because a
  running program did not take a new plan ([#396](https://github.com/fantuznet/SDR-revival/issues/396), fixed since). Main carriers were busy in
  46 % of the looks within 30 seconds of handing out a slot of their own, and in 0.8 % at other
  times. An i5-3470 was 38 % busy on average.
* DMR with the Airspy searching, 40 minutes: one Tier III network with five sites,
  and 19 other channels. Its channels handed out could not be checked, because no
  site sent its channel plan.
* When the HackRF got another job, the watch went on without it.
* With that fixed, 52 minutes on the same two radios: three new plans in the
  first 13 minutes, and both programs had their new part within 10 seconds. A
  scheduled run took the Airspy for two minutes, the HackRF took over its work, and
  the Airspy was back in the watch within 10 seconds of the end.
* TETRA for three and a half hours on the same radios: the plan changed once, after nine
  minutes, and then stayed for three hours. A satellite pass took the Airspy, the HackRF
  took over within 25 seconds, and the Airspy came back within 30 seconds of the end.
  No samples were lost, at 49 % processor load on average.
* Following TETRA out of a chosen part of 1 MHz, 25 minutes in the evening of the same day:
  three networks led to nine cells outside of it. The radios went to all nine and heard
  three. The plan did not change once in the last 20 minutes. The box knew these networks
  from the morning.
* DMR channel numbers, 100 minutes in the same evening: the network with now six sites sends
  no plan, but [call timing](#dmr-channel-numbers) gave 10 of its 12 numbers a frequency. No
  number was contradicted. None could be compared with a source that is certain.

* Two boxes in one place on 27 December, a Windows laptop with a small antenna for an hour and
  the Debian one for two days, put together from the messages of both: every network and every
  channel heard was there once. For TETRA their frequencies were a few hertz apart in the
  middle and 382 Hz at most. For DMR it was up to 723 Hz, because the laptop's version did not
  yet [correct its stick](#radios-agree-on-a-frequency) there.

TETRAPOL ran for an hour on one radio:
[tetrapol.md](tetrapol.md#how-far-it-is-proven).

Still open: hours with more traffic, more than two real radios, a DMR number compared with
the network's own plan, and the history over days. What to check is in
[#416](https://github.com/fantuznet/SDR-revival/issues/416).

**On made-up networks**, in the automatic tests: the planner with radios of every
kind, and the whole chain with the real decoders on three simulated radios with
clock errors of their own. One test sends calls on two carriers and their grants on
the control channel, and the real decoder and the matching find both numbers.
For TETRA, osmo-tetra reads the same carriers handed
out, equally often, from the same made-up signal (a CI job). For DMR, dsd-fme does
the same (also in CI), with the frequencies sent with grants and the site's own control
channels too. No second program has read a recording of a real trunked
network yet ([#355](https://github.com/fantuznet/SDR-revival/issues/355)).

## Compared with other open-source projects

| Project | Several radios | Difference |
| --- | --- | --- |
| [trunk-recorder](https://github.com/TrunkRecorder/trunk-recorder/blob/master/docs/CONFIGURE.md) | A list of `sources`, each with its own centre and rate; systems and control channels are configured | Records calls of P25, SmartNet and DMR systems |
| [sdrtrunk](https://github.com/DSheirer/sdrtrunk/wiki/Tuners) | Tuners are a pool: a channel gets one that covers it, off the edges and the centre | Follows and plays calls, DMR, TETRA and TETRAPOL included, from control channels the user enters. A desktop application |
| [OP25](https://github.com/boatbod/op25) `multi_rx.py` | Several radios, or one wide one shared by several channels, set up in a JSON file | P25 first, some DMR. Plays voice |

Ideas taken: keeping channels off the edges and the centre (sdrtrunk), and using
what a radio measured to correct its other channels (trunk-recorder's `autoTune`).
Those programs exist to record calls. The watch maps networks, so it needs no list
of channels to begin with and leaves the calls alone.

For DMR Tier III the others need the channel numbers from the user: SDRTrunk as
[number and frequency pairs](https://github.com/DSheirer/sdrtrunk/blob/master/src/main/java/io/github/dsheirer/module/decode/dmr/channel/TimeslotFrequency.java)
in the channel's settings, dsd-fme as a
[CSV file](https://github.com/lwvmobile/dsd-fme/blob/audio_work/examples/Example_Usage.md)
or from the site when it sends them. Users of the latter work the numbers out by hand, as
[in this thread](https://forums.radioreference.com/threads/dsd-dmr-finding-adjacent-sites.412195/):
base plus step, which fails where a site has another base. That is why the box puts the
grid last and calls it a guess.
