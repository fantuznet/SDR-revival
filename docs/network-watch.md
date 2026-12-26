# DMR and TETRA networks across several radios

One radio hears a slice of a band: about 2 MHz with an RTL-SDR, 4 MHz with a
bladeRF at the rates used here. A network is wider. Its cells or sites, their
control channels and the traffic channels are spread over many MHz, and DMR and
TETRA share some bands. The **network watch** divides that between the radios you
give it and shows one view per network.

It is built on the box's own [TETRA](tetra.md) and [DMR](dmr.md) decoders and keeps
their limits: only what a network says about itself. No voice, no messages, no
radio or talkgroup numbers, no decryption.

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
* The bands you choose decide where the radios go. What was heard in other bands before
  is left alone, except a traffic channel that a control channel inside the bands
  hands out.
* The search covers the bands without a gap, and takes the slice first that was not
  looked at for the longest time.
* A radio with nothing else to do listens to a control channel as a second ear.

What the radios find changes the plan. The box looks every 20 seconds and moves
radios at most once in three minutes, only when that covers a channel nobody
covered, or makes a round at least a quarter shorter. A radio whose part changed
starts its program again, which takes a few seconds; the others keep listening. A
neighbour cell or site that stayed silent for 40 visits is given up.

## Start it

On the dashboard's **Decoders** page, open **Networks across radios**, tick the
radios and the bands, and press **Start**. **Show the plan** says first what each
radio would do. A radio that runs another job is taken over, as with every other
Start button. It leaves the watch when you stop its job, free it or start another
station on it, and the others share its work. A schedule, such as a satellite pass,
takes a radio only for its run: afterwards it is part of the watch again, unless you
pressed **Stop** meanwhile. **Stop** ends the watch on all of them.

At the command line:

```sh
sdrbox netwatch bands                     # the bands to choose from
sdrbox netwatch plan --radio nesdr --radio hackrf --band tetra-420   # starts nothing
sdrbox netwatch show --hours 24           # one view per network
```

`plan` uses the radios of your stations file and what the message store has about
the last day (`--hours`). Add `--json` for scripts.

To start with the box, add a section to `/etc/sdrbox/stations.yaml`:

```yaml
netwatch:
  radios: [nesdr, hackrf]           # names from devices:
  bands: [tetra-420, dmr-70cm]      # the default
  dwell: 10                         # seconds per slice, 2.5 to 3600
  autostart: true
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

Write your own as `tetra:423M-428M`, `dmr:438M-440M` or `tetra+dmr:460M-470M`.
In a wide band one radio takes long: `dmr-uhf` with an RTL-SDR has 16 slices of 10
seconds. The panel says how long a round and a whole search take. In Switzerland
and France the public-safety networks at 380-400 MHz are TETRAPOL, which this does
not read.

## What the view shows

For each network:

* its cells or sites, those heard and those only announced, with level and radio;
* its channels: **control**, **traffic** with how often a control channel handed
  it out, or **neighbour**;
* for each channel, which radios hear it and how well, or that a radio listened
  there in vain, or that **no radio covers it yet**;
* security class, encryption flags and load, as in the TETRA and DMR panels. The traffic
  share of a TETRA channel is that of all looks in the chosen period.

Channels that name no network are listed on their own. A DMR channel is often
announced by number only. It gets a frequency when the site also sends its channel
plan, and is shown as "channel 91" until then.

### Channels handed out

A control channel sends its radios to a traffic channel with a message that also
says who is called. The decoder takes the carrier or channel number and counts it.
The address in that message is stepped over: it is not in any result, log or
stored message, and tests check that. The traffic channel is then only looked at
like any other: how full its slots are and whether they are flagged encrypted.

TETRA messages that are encrypted themselves say nothing here, so a network with
air interface encryption shows its cells but few or no channels handed out.

### Radios agree on a frequency

A TETRA main carrier states its own frequency. That gives each radio's clock error,
and the same radio's DMR channels are corrected with it. Results of two radios
that lie less than 6.25 kHz (TETRA) or 4.5 kHz (DMR) apart are one channel. A radio
that never hears TETRA needs its `ppm` set (`sdrbox calibrate`), else its DMR
channels may show up a few kHz off, as rows of their own.

## The job on one radio

The box runs this for you. It also works by hand, without the dashboard:

```sh
python3 -m sdrdsp netwatch demo                                   # self-test, no radio
python3 -m sdrdsp netwatch rtlsdr --slice tetra:424M --slice dmr:438.8M
python3 -m sdrdsp netwatch airspy --slice tetra+dmr:460M --search tetra+dmr:452M --dwell 10
```

A round visits every `--slice` and then one `--search` slice. Each 2.5 s block is
decoded for the systems named in the slice and printed as one JSON line per system
when it has news, during calls, and otherwise every 30 seconds. A
stations-file entry of its own is possible too, for a radio you want to keep on
fixed slices: `{device: nesdr, run: sdrdsp, command: netwatch, slices: ["tetra:420M"]}`.

Default sample rates are 2.4 MS/s (RTL-SDR), 2.5 (Airspy R2), 4 (HackRF) and
5 (bladeRF). A computer that cannot keep up skips samples between blocks instead of
falling behind. Each line carries `overflows`, the number of times the radio's driver
reported lost samples inside the decoded blocks since the start: above 0, a call can
be missing ([monitoring.md](monitoring.md#lost-samples)).

## API

| Request | Result |
| --- | --- |
| `GET /api/netwatch?hours=24` | networks, radios, bands and the running watch |
| `POST /api/netwatch/plan` with `{"radios": ["nesdr", "hackrf"], "bands": ["tetra-420"], "dwell": 10}` | what each radio would do; starts nothing |
| `POST /api/netwatch/start`, same body | starts, or changes the running watch; empty lists mean the `netwatch:` section |
| `POST /api/netwatch/stop` | stops it on all its radios |

Bad input gets a 422, a start while the box transmits a 409.

## Limits

* 64 slices of each kind per radio, 16 bands, 400 channels in a plan, 300 channels
  per network and seven days of results.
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

Still open: hours with more traffic, whether the plan settles over hours, more
than two real radios, and the DMR channel numbers.

**On made-up networks**, in the automatic tests: the planner with radios of every
kind, and the whole chain with the real decoders on three simulated radios with
clock errors of their own. For TETRA, osmo-tetra reads the same carriers handed
out, equally often, from the same made-up signal (a CI job). For DMR, dsd-fme does
the same (also in CI). No second program has read a recording of a real trunked
network yet ([#355](https://github.com/fantuznet/SDR-revival/issues/355)).

## Compared with other open-source projects

| Project | Several radios | Difference |
| --- | --- | --- |
| [trunk-recorder](https://github.com/TrunkRecorder/trunk-recorder/blob/master/docs/CONFIGURE.md) | A list of `sources`, each with its own centre and rate; systems and control channels are configured | Records calls of P25, SmartNet and DMR systems |
| [sdrtrunk](https://github.com/DSheirer/sdrtrunk/wiki/Tuners) | Tuners are a pool: a channel gets one that covers it, off the edges and the centre | Follows and plays calls, DMR and TETRA included, from control channels the user enters. A desktop application |
| [OP25](https://github.com/boatbod/op25) `multi_rx.py` | Several radios, or one wide one shared by several channels, set up in a JSON file | P25 first, some DMR. Plays voice |

Ideas taken: keeping channels off the edges and the centre (sdrtrunk), and using
what a radio measured to correct its other channels (trunk-recorder's `autoTune`).
Those programs exist to record calls. The watch maps networks, so it needs no list
of channels to begin with and leaves the calls alone.
