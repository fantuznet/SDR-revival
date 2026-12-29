# Locating transmitters (TDOA)

A first, simple direction-finding system built from what the box already
has: the PC, one or more Raspberry Pi edge nodes, their radios, and the
10 MHz GPS reference. It answers "where is this transmitter?" from the
differences in arrival time of its signal at three or more places (TDOA,
time difference of arrival). Everything here is built and tested against
simulated recordings; it has not been run on the real radios yet
([#334](https://github.com/fantuznet/SDR-revival/issues/334)).

```mermaid
flowchart LR
    tx(("Unknown<br/>transmitter"))
    ref(("Reference<br/>DAB+ site"))
    subgraph nodes["Nodes, kilometres apart"]
        n1["PC<br/>RTL / HackRF"]
        n2["Pi edge node A"]
        n3["Pi edge node B"]
    end
    tx -.-> n1 & n2 & n3
    ref -.-> n1 & n2 & n3
    n1 & n2 & n3 -->|"same 2.4 MHz of<br/>spectrum, recorded together"| loc["sdrdsp tdoa locate<br/>correlate, remove clock offsets,<br/>solve hyperbolas"]
    loc --> out["position + 1-sigma ellipse<br/>tdoa.svg · tdoa.geojson"]
```

## How it works

![TDOA principle: delays become hyperbolas that cross at the transmitter](img/tdoa-principle.svg)

1. **Record together.** `sdrdsp tdoa capture` opens every node's radio
   from the PC (an edge node's radios appear through SoapyRemote, exactly
   like local ones), sets them all up, then starts the streams at the same
   moment and records the same stretch of spectrum, one SigMF file per node.
2. **Correlate.** For each node, the target band is cut out of the
   recording and cross-correlated with the first node's in short segments
   (50 ms by default, so slow clock drift does not smear the peak). The
   peak, refined below one sample by band-limited interpolation, is the
   time difference.
3. **Remove the clocks.** Nothing tells two nodes on which sample their
   recording started (USB, network and driver delays are milliseconds). A
   **reference transmitter** at a known place, inside the same recording,
   fixes that: its time differences are known from geometry, so whatever
   more was measured is each node's start offset, and it is taken off the
   target's differences. This is the method of the
   [TDoA thesis with RTL-SDRs](https://www.rtl-sdr.com/thesis-on-locating-transmitters-with-tdoa-and-rtl-sdrs/).
   With every radio on the 10 MHz reference the sample clocks do not drift
   apart, so one offset holds for the whole recording.
4. **Solve.** Each time difference puts the transmitter on a hyperbola. A
   coarse grid over the nodes' area finds the start (and spots a second
   solution, which three nodes can have), then a Gauss-Newton fit refines
   it. The output gives the position, the residual misfit, a 1-sigma error
   ellipse from the measured timing noise, and a map.

## Try it without radios

```sh
cp config/tdoa-nodes.example.toml /tmp/nodes.toml   # made-up positions
python3 -m sdrdsp tdoa simulate /tmp/nodes.toml /tmp/tdoa
python3 -m sdrdsp tdoa locate   /tmp/nodes.toml /tmp/tdoa
xdg-open /tmp/tdoa/tdoa.svg
```

The simulation delays each signal by its true path, adds a random start
offset per node and noise, so `locate` has to undo the offsets with the
reference, as with real recordings. In the example (four nodes 3 to 5 km
apart, 2.4 MS/s) the fix lands within a few metres; real recordings will
do worse, see "What limits accuracy".

The [demo website](https://fantuznet.github.io/SDR-revival/tdoa.html)
replays a whole hunt made this way, on a map: a car drives a loop around
the example nodes, one fix a minute, with the hyperbolas, error ellipses,
measured delays, clock offsets and the expected-error map
([how it is built](demo-site.md)).

![TDOA hunt replay: nodes, hyperbolas, fixes and the expected-error map](img/demo-tdoa.png)

## With the real radios

1. Copy `config/tdoa-nodes.example.toml` to `/etc/sdrbox/tdoa-nodes.toml`
   (outside git: it holds real positions) and fill in each node's position
   and radio. Positions to a few metres matter: 3 m of position error is
   10 ns of timing error. A phone's GPS averaged over a minute is enough to
   start.
2. Put all radios on the 10 MHz reference if they take it
   ([bring-up, clock reference](bringup.md#clock-reference)); radios that do
   not (RTL sticks) still work, but drift between recordings, so keep each
   recording short (1 to 2 s).
3. Pick a reference: a DAB+ ensemble whose transmitter site you know (the
   operator publishes sites and coordinates), inside the same 2.4 MHz as
   the target. DAB+ is 1.5 MHz wide and always on, which makes it ideal.
   Switzerland ended terrestrial DVB-T in 2019, so DAB+ is the wide signal
   left. In a single-frequency network several sites send the same signal;
   prefer an ensemble where one site is much closer than the others.
4. Record and locate:

   ```sh
   python3 -m sdrdsp tdoa capture /etc/sdrbox/tdoa-nodes.toml /srv/sdr/tdoa/run1 227.0M --seconds 1
   python3 -m sdrdsp tdoa locate  /etc/sdrbox/tdoa-nodes.toml /srv/sdr/tdoa/run1
   ```

   `offset` and `bandwidth` of `[target]` and of each reference say where
   they sit relative to the centre frequency.

Free the radios first (stop sdrbox or the stations using them).

### When samples are missing

A gap shifts everything behind it: one missing sample at 2.4 MS/s is 125 m of
path. So a recording with a gap is an error, not a file:

- `dropped samples`: the radio's driver said so.
- If a receiver fails to start, returns five consecutive empty reads or
  exits early, the other receivers can finish but the tool rejects the
  complete result. An unfinished recording could otherwise supply zeros
  to the delay calculation.
- `about 6.6 ms of signal missing, which the radio's driver did not report`:
  the clock or the driver's time stamps say so. An Airspy's driver does not
  report what the library under it dropped, and nobody reports a datagram lost
  in the network.

Record again. If it comes back, lower the rate, give that radio a USB port of
its own, or use wired Ethernet for a radio that streams over the network. A
node that starts late or stops for a moment and catches up has lost nothing and
is not refused. Without time stamps, the [live clock check](monitoring.md#what-the-clock-adds-and-what-it-cannot-see)
can miss gaps shorter than 5 ms.

On replay, `tdoa locate` rejects reported losses in SigMF metadata. It also
compares the correlation delay across seven consecutive segments. Three strong
peaks before and three after a jump can expose smaller gaps. The change must
exceed 50 µs, eight samples, the clock drift allowance and four times the
delay spread on either side. A change of propagation path can look similar,
so the error names the pair involved. Check both recordings. This cannot
detect every loss, especially near the ends, in silence or when both radios
skip the same interval. These checks used simulated signals.

## Hunt mode and the live map

To follow a transmitter, let sdrbox locate it again and again and draw the
track on the dashboard. Add a `tdoa:` section to the stations file:

```yaml
tdoa:
  nodes: /etc/sdrbox/tdoa-nodes.toml   # the nodes file above
  freq: 227.0M                         # centre of the recordings
  rate: 2.4M
  seconds: 1                           # length of each recording
  every: 60                            # hunt mode: seconds between fixes (5 or more)
  hunt: false                          # true: start hunting when sdrbox starts
  keep_recordings: false               # true keeps every run's IQ (about 77 MB for 4 nodes)
  max_run_bytes: 8GiB                  # total IQ budget per run (2 MiB to 64 GiB)
```

The coordinator refuses the run before starting any radio when its worst-case
IQ and metadata allocation across the nodes exceeds `max_run_bytes`. The
calculation includes transfer headroom (1% or 64 KiB per IQ file) and 1 MiB per
metadata file. The default is 8 GiB;
the nodes file is limited to 64 recording nodes and 64 references. Remote IQ
downloads are streamed into atomic temporary files and checked against the
requested sample size, so a broken node cannot publish a partial recording or
turn a small request into an unbounded download.

The dashboard then has a **TDOA** panel on the **Tracking** page (`/track#p-tdoa`): a map of the nodes, the reference
transmitters and the last 50 fixes (newest largest, with its 1-sigma
ellipse), **Check nodes** (the same report as `sdrbox tdoa nodes`), a **Locate once** button, and **Start hunting** / **Stop
hunting**. Under it lies the street map, whose tiles come through the box and
stay cached there, as on the [Map page](traffic-map.md): the box asks its tile
source for the area around the nodes. Clear **Street map** for the drawing
alone, or start sdrbox with `--map-tiles off` or a folder of your own tiles to
ask nobody. Without internet the panel draws on a plain background. The latest
fix has an "open in OpenStreetMap" link.
Each fix also appears in the live feed (station `tdoa`) and is appended to
`/var/lib/sdrbox/tdoa/fixes.jsonl`, which `sdrbox backup` keeps. Each
run's folder under `/srv/sdr/tdoa/` keeps `tdoa.svg`, `tdoa.geojson` and the
SigMF metadata; the samples are deleted unless `keep_recordings` is set.
The fixes log is an 8 MiB bounded JSONL history (up to 4096 newest valid
records). Rotation is atomic, and reads inspect only the bounded tail, so an
old or malformed log cannot make a dashboard request read an unbounded file.

The same from a shell:

```sh
sdrbox tdoa run               # one fix now
sdrbox tdoa hunt --count 30   # 30 fixes, `every` seconds apart
sdrbox tdoa fixes --last 10   # the latest fixes from the log
```

The nodes' radios that sdrbox knows (by serial) are taken the way a
station takes them: if a station is using one, the run fails with "radio
busy" instead of fighting over it. With `sdrbox serve --simulate demo` the
recordings are synthetic and the target circles the nodes, so the panel
and hunt mode can be tried without radios.

## Nodes on other networks (WireGuard)

The PC's radios and Pi edge nodes on the LAN are recorded together from
the PC: SoapyRemote streams each edge node's samples live, about 10 MB/s
at 2.4 MS/s. That is too much for a node in another house reached over a
VPN. Such a node runs sdrbox with a `tdoa_node:` section, is
[paired](fleet.md#pair-a-box) with `sudo sdrbox fleet share --record`, and gets
`box = "pi-north"` in the nodes file; sdrbox then asks it to
record at an agreed time, downloads its file (about 10 MB per second
recorded in ci16, half in ci8) and lines the recordings up on the
reference with `locate --max-offset`. The nodes' clocks only need to agree
to within tens of milliseconds (chrony is enough). Agents, local radios
and SoapyRemote radios can be mixed in one run.

The key of that pairing opens the node's report and these recordings, not its
dashboard. Nodes files with `agent`, `token_file` and `ca_cert` keep working
([a node by hand](wireguard.md#a-node-by-hand)).

```sh
sdrbox tdoa nodes        # each node: answers? round trip, clock offset, radio free?
```

The setup, from WireGuard keys to chrony and pairing, is in
[docs/wireguard.md](wireguard.md). The same agent mode works on a LAN too,
for a Pi on Wi-Fi that cannot stream.

Each remote node has independent spool and free-space limits. Defaults are
deliberately large enough for normal short recordings while preventing one
mistyped or repeated request from filling the host:

```yaml
tdoa_node:
  device: rtl-tdoa
  name: pi-north
  max_seconds: 10
  max_rate: 20M
  format: ci16
  max_record_bytes: 2GiB       # one IQ file, 1 MiB to 64 GiB
  max_records: 16              # retained or in-progress, 1 to 256
  max_spool_bytes: 8GiB        # all retained/reserved data, 1 MiB to 256 GiB
  min_free_bytes: 1GiB         # space that must remain after reservation
```

The node reserves the worst-case IQ size plus metadata before taking its
radio, checks current spool use and free disk under the same lock, and verifies
the files the recorder actually produced. Oversized/partial output is removed.
Unfetched results expire after one hour; inaccessible leftovers from a previous
service process are removed at startup and cleanup also runs periodically.
Coordinator requests include an expiry time, and DELETE is idempotent with a
bounded cancellation tombstone, so a POST delayed in DNS or the network cannot
recreate a recording after the coordinator has abandoned that run.

The pieces underneath, usable by hand:

```sh
# on a node: record 1 s at an agreed time (epoch seconds), 8-bit samples
python3 -m sdrdsp tdoa record rtlsdr:serial=00000002 /tmp/run1 227.0M \
    --node pi-north --seconds 1 --start-at 1765660000 --format ci8
# on the PC: the PC's own radios at the same moment, then locate
python3 -m sdrdsp tdoa capture nodes.toml /srv/sdr/tdoa/run1 227.0M --only pc --start-at 1765660000
python3 -m sdrdsp tdoa locate nodes.toml /srv/sdr/tdoa/run1 --max-offset 0.05
```

## One PC or several sites?

One PC with three antennas is the simplest system: one clock, one
recording, no network. For TDOA it has a hard limit, though: the time
differences are the antennas' path differences, and with antennas tens of
metres apart they are tens of nanoseconds at most, about the timing noise
itself. `sdrdsp tdoa plan` puts numbers on a layout before any radio is
installed:

```sh
python3 -m sdrdsp tdoa plan config/tdoa-nodes.example.toml --single-site 30 --out /tmp/plan
```

It maps the expected 1-sigma position error (from geometry and the timing
noise, default 25 ns per node) and compares the nodes file with three
antennas at the first node. The planner takes 3–32 nodes or antennas and
2–401 cells per side. It warns when the pair timing uncertainty reaches
the delay across the antenna spacing. At 3 m that delay is only 10 ns.
Two antennas alone cannot fix a position. For a direction, see the
[two-antenna trials](bearing.md).

For the example layout:

| Layout | Median within 1 km | At 2 km | At 5 km | Bearing at 1 km |
| --- | --- | --- | --- | --- |
| Four nodes 3-7 km apart | 9 m | 11 m | 48 m | not needed |
| One PC, 3 antennas 300 m apart | 600 m | 4.7 km | 29 km | about 3 degrees |
| One PC, 3 antennas 30 m apart | 60 km (no fix) | no fix | no fix | about 30 degrees |

So a single site cannot give a position by timing alone: it gives at best
a rough bearing, and only with antennas hundreds of metres apart (long
cables, whose delay the reference calibrates out). Ways to still use a
single PC:

- **As one node among several.** The PC with its best antenna is one node;
  Pi nodes at friends' houses or club stations, over the LAN or WireGuard,
  are the others. This is the way to a real fix.
- **Coherent direction finding.** Antennas a fraction of a wavelength
  apart on one shared clock measure phase, not time, and give a bearing
  to a degree or two (KrakenSDR-style). That needs a coherent receiver;
  it is in [docs/ideas.md](ideas.md), not built.
- **Bearings from two places.** Two such bearings cross at the
  transmitter.

The nodes also need to hear the signal: an antenna too deaf for the
target at one node removes that node from the fix (`locate` then reports
"target not found in the recording of ..."). Three nodes is the minimum;
a fourth makes the fix robust to one failing and removes most ambiguous
fixes.

## Checking the system on aircraft (ADS-B)

Aircraft broadcast their GPS position about twice a second on 1090 MHz,
so they are free, moving transmitters at known places. With readsb running
on each node (`scripts/06-adsb.sh`, port 30005), the same position frame
reaches several nodes, each stamped by the node's 12 MHz counter:

```sh
python3 -m sdrdsp adsb-sync record  /etc/sdrbox/tdoa-nodes.toml /srv/sdr/adsb-frames.jsonl --seconds 600
python3 -m sdrdsp adsb-sync analyse /etc/sdrbox/tdoa-nodes.toml /srv/sdr/adsb-frames.jsonl --markdown
# No nodes yet? Made-up aircraft over your nodes file, to try analyse with:
python3 -m sdrdsp adsb-sync simulate /etc/sdrbox/tdoa-nodes.toml /tmp/sim-frames.jsonl --seconds 300
```

`analyse` does two things:

- **Sync**: offset, drift (ppm) and timing noise (ns) of each node's clock
  against the first, fitted from where the aircraft said they were. This is
  how MLAT networks keep receivers in sync without GPS at every site. Two
  nodes both on the 10 MHz reference show about 0 ppm drift against each
  other; an RTL stick on its own crystal shows its real drift.
- **Validate**: half the aircraft are held out of that fit; their positions
  are then solved from time differences alone (with the altitude they
  report) and compared with what they broadcast. The error, split by
  distance from the nodes, is what this TDOA system can really do.

`adsb-sync simulate` writes frames from nodes with known clocks to try it
out. In that simulation (80 ns timing noise per node, nodes 3 to 5 km
apart) aircraft within 10 km of the nodes are found to about 150 m, and
the error grows quickly further out: geometry, not timing, dominates.

Each node's beast port goes in the nodes file: `beast = "192.0.2.20:30005"`.

### Prove a reflection

An aircraft behind a mountain is sometimes heard all the same. Its level cannot
tell why, but its arrival time can: a reflected signal comes later than the
straight line allows. `adsb-sync` takes a nodes file with two nodes for this:

```sh
python3 -m sdrdsp adsb-sync record nodes.toml frames.jsonl --seconds 600
python3 -m sdrdsp adsb-sync echoes nodes.toml frames.jsonl --markdown
# To see what it finds: one made-up aircraft reaches the node "pc" 900 m late
python3 -m sdrdsp adsb-sync simulate nodes.toml sim.jsonl --echo pc:900
```

The other aircraft of the same quarter minute show how the two clocks stand to
each other, so at least two more must be in the air. An aircraft is listed when
five or more messages in a row come late at one node, by more than the timing
noise and more than a wrong position report could cause (100 m to the side and
500 m in height are allowed for). For each it names the late node, how much
longer the way was, and where the aircraft was.

- The extra way is a lower limit: when both nodes heard an echo, only the
  difference shows.
- A time does not say where the reflector is, only that it is at least half the
  extra way from the antenna. [`prop reflectors`](propagation.md) lists slopes
  with their extra delay to compare.
- With a simulated 3 m baseline, delays equivalent to 900 m at both receivers
  cancelled. A 900 m delay at one and 300 m at the other yielded about 600 m.
  A shared 10 MHz clock can reduce drift. Keep the simultaneous comparison
  aircraft to measure the remaining offset. Check a clear path first, then
  repeat with one antenna screened. A difference cannot identify a bearing.
- Tested on made-up flights, not yet with two real receivers
  ([#275](https://github.com/fantuznet/SDR-revival/issues/275)).

## What limits accuracy

| Factor | Effect | What helps |
| --- | --- | --- |
| Sample rate and signal width | One sample at 2.4 MS/s is 125 m of path; a 25 kHz FM voice signal correlates poorly | Wide targets; segments with signal; a higher rate on the HackRF or bladeRF |
| Geometry | A target outside the nodes' polygon sits where the hyperbolas cross at shallow angles: errors grow with the square of the distance | Nodes several kilometres apart, around the area of interest; a fourth node |
| Multipath | Reflections shift the correlation peak, worst for narrow signals and low frequencies | Nodes with a clear view; wider signals |
| Clocks | Radios not on the 10 MHz reference drift during a recording | GPSDO on every radio that takes it; short recordings for the others |
| Node positions | 3 m of position error is 10 ns | Survey positions properly once |
| Simultaneity | Recordings must overlap; edge nodes stream over the network, remote nodes start on their own clocks | Wired Ethernet for streamed nodes; agent mode and chrony for remote ones (`sdrbox tdoa nodes`); `capture` and `record` refuse a recording with missing samples ([below](#when-samples-are-missing)) |

Nodes on one roof, a few metres apart, cannot locate anything this way:
the time differences are a few nanoseconds (see
[One PC or several sites?](#one-pc-or-several-sites)). For a direction from
nearby antennas, try the [two-antenna bearing procedure](bearing.md).
A shared 10 MHz reference alone cannot establish phase alignment.

## Licensing and privacy

Receive only. Locating a station is legal for checking interference on
your own bands; what you then do with a third party's position is governed
by the law where you are. Real node positions stay in `/etc/sdrbox` and
outside git, like the antenna position for the ADS-B map.
