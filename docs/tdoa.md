# Locating transmitters (TDOA)

A first, simple direction-finding system built from what the box already
has: the PC, one or more Raspberry Pi edge nodes, their radios, and the
10 MHz GPS reference. It answers "where is this transmitter?" from the
differences in arrival time of its signal at three or more places (TDOA,
time difference of arrival). Everything here is built and tested against
simulated recordings; it has not been run on the real radios yet.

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
```

The dashboard then has a **TDOA** panel: a map of the nodes, the reference
transmitters and the last 50 fixes (newest largest, with its 1-sigma
ellipse), a **Locate once** button, and **Start hunting** / **Stop
hunting**. The map is drawn in the page with no map tiles, so nothing
leaves the network; the latest fix has an "open in OpenStreetMap" link.
Each fix also appears in the live feed (station `tdoa`) and is appended to
`/var/lib/sdrbox/tdoa/fixes.jsonl`, which `sdrbox backup` keeps. Each
run's folder under `/srv/sdr/tdoa/` keeps `tdoa.svg`, `tdoa.geojson` and the
SigMF metadata; the samples are deleted unless `keep_recordings` is set.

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

## Checking the system on aircraft (ADS-B)

Aircraft broadcast their GPS position about twice a second on 1090 MHz,
so they are free, moving transmitters at known places. With readsb running
on each node (`scripts/06-adsb.sh`, port 30005), the same position frame
reaches several nodes, each stamped by the node's 12 MHz counter:

```sh
python3 -m sdrdsp adsb-sync record  /etc/sdrbox/tdoa-nodes.toml /srv/sdr/adsb-frames.jsonl --seconds 600
python3 -m sdrdsp adsb-sync analyse /etc/sdrbox/tdoa-nodes.toml /srv/sdr/adsb-frames.jsonl --markdown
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

## What limits accuracy

| Factor | Effect | What helps |
| --- | --- | --- |
| Sample rate and signal width | One sample at 2.4 MS/s is 125 m of path; a 25 kHz FM voice signal correlates poorly | Wide targets; segments with signal; a higher rate on the HackRF or bladeRF |
| Geometry | A target outside the nodes' polygon sits where the hyperbolas cross at shallow angles: errors grow with the square of the distance | Nodes several kilometres apart, around the area of interest; a fourth node |
| Multipath | Reflections shift the correlation peak, worst for narrow signals and low frequencies | Nodes with a clear view; wider signals |
| Clocks | Radios not on the 10 MHz reference drift during a recording | GPSDO on every radio that takes it; short recordings for the others |
| Node positions | 3 m of position error is 10 ns | Survey positions properly once |
| Simultaneity | Recordings must overlap; edge nodes stream over the network | Wired Ethernet for edge nodes; check that `capture` reports no dropped samples |

Nodes on one roof, a few metres apart, cannot locate anything this way:
the time differences are a few nanoseconds. That setup is for coherent
direction finding (one clock shared by several RTL sticks, as KrakenSDR
does), which is a different method and not built here.

## Licensing and privacy

Receive only. Locating a station is legal for checking interference on
your own bands; what you then do with a third party's position is governed
by the law where you are. Real node positions stay in `/etc/sdrbox` and
outside git, like the antenna position for the ADS-B map.
