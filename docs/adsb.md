# ADS-B: aircraft on a map

One RTL stick on the ADS-B antenna decodes aircraft on 1090 MHz around the
clock; a map in the browser shows them. sdrbox runs the decoder (readsb) like
any other station, so the stick is leased, watched and restarted like the
others. The map is [tar1090](https://github.com/wiedehopf/tar1090) in a
container that only reads readsb's network output: it never opens a radio.

```mermaid
flowchart LR
    ant["ADS-B antenna<br/>1090 MHz filter"] --> rtl["RTL-SDR Blog V3<br/>serial 00001090"]
    rtl --> readsb["readsb<br/>(sdrbox station adsb)"]
    readsb -- "Beast, port 30200" --> hub["merged readsb<br/>(started by sdrbox)"]
    hub -- "Beast, port 30005" --> map["tar1090 container<br/>map on :8078"]
    readsb -- "aircraft.json" --> store["sdrbox message store<br/>dashboard feed"]
```

More radios on more antennas feed the same map: see
[Several receivers on one map](#several-receivers-on-one-map).

![Synthetic flights decoded by the box's Mode S decoder, as on the demo website](img/demo-adsb.png)

The [demo website](https://fantuznet.github.io/SDR-revival/adsb.html)
replays made-up flights encoded into real Mode S frames and decoded back,
with the node clocks fitted from them ([how it is built](demo-site.md)).

On Windows the same station runs without readsb and tar1090; the box's own map
page shows the aircraft: [windows.md](windows.md#aircraft).

## Set up

1. **Give the stick its own serial**, with only that stick plugged in:

   ```bash
   sudo systemctl stop sdrbox
   sdrbox rtl-serial                    # list: index, serial, duplicates
   sdrbox rtl-serial set 0 00001090     # then unplug and replug it
   ```

   Do the same for the other sticks (e.g. 00000433, 00000144), one at a
   time. With three identical sticks this is the only way to know which is
   which after a reboot.

2. **The station** in `/etc/sdrbox/stations.yaml`:

   ```yaml
   devices:
     rtl-adsb: {match: {driver: rtlsdr, serial: "00001090"}, ppm: 0.8}
   stations:
     adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, gain: 38.6}
   location: {lat: <your latitude>, lon: <your longitude>, alt: <metres>}
   ```

   Optional on the station: `bias_tee: true` (RTL-SDR Blog V3/V4 only, powers
   a mast LNA; or on the device for every job, [bias-tee.md](bias-tee.md)) and `beast_port:` (the station's own Beast port, by default
   30200 plus the radio's place in `devices:`). `location:` lets readsb place
   an aircraft from a single position message and centres the map. It stays
   on the box: the stations file in `/etc` and `adsb/.env` are not in git.

3. **Install readsb and start the map**, from the repository checkout:

   ```bash
   sudo scripts/06-adsb.sh              # builds readsb v3.16.22, writes adsb/.env, starts tar1090
   sudo systemctl start sdrbox          # the adsb station autostarts
   ```

   The map is on `http://<box>:8078`, message-rate and range graphs on
   `http://<box>:8078/graphs1090`. After changing `location:`, run `sdrbox
   adsb env --write adsb/.env` and `docker compose up -d` in `adsb/` again.
   `sdrbox adsb` alone checks the station and prints the settings.

The dashboard asks the map every 30 seconds whether traffic reaches it. The
**ADS-B receivers** panel says when no map runs. The panel and the dashboard's
health check warn when its aircraft list stands still, and when the box
receives aircraft but the map does not. Usual reasons for the last one: `adsb/.env` names another host or
port, or the firewall blocks the container.

## With an Airspy instead

readsb can't drive an Airspy, so on an Airspy (R2 or Mini) the `adsb`
station runs Airspy's own decoder, `airspy_adsb`, and pipes its Beast frames
into readsb. readsb still serves the map's Beast port and `aircraft.json`, so
the map and the dashboard work the same way. On an R2 it samples at 12 MHz,
which decodes more weak and overlapping replies than an 8-bit stick.

```yaml
devices:
  airspy: {match: {driver: airspy}}
stations:
  adsb: {device: airspy, run: decoder, decoder: readsb, freq: 1090M}
```

- `gain:` is a step from 0 to 21 (about 3 dB each), or leave it out for
  automatic gain. `bias_tee: true` powers a mast LNA (4.5 V, about 50 mA;
  Airspy publishes no limit, [bias-tee.md](bias-tee.md)).
  `mlat_freq:` is 12 (default), 20 or 24 on an R2.
- `sudo scripts/06-adsb.sh` installs `airspy_adsb` when an Airspy is plugged
  in (or with `--airspy`). It is free but closed source, from Airspy, and
  is downloaded from [wiedehopf/airspy-conf](https://github.com/wiedehopf/airspy-conf)
  at a fixed commit and checked by sha256. Builds exist for x86-64 and arm64.
- The Airspy is then busy with ADS-B around the clock. To keep it for
  OpenWebRX+ HF, put ADS-B on an RTL stick as above.

## With a HackRF

readsb drives a HackRF with its own driver (built in by `06-adsb.sh`),
receive only. With a PortaPack, switch it to HackRF mode first (Mayhem:
"HackRF" on the main menu); in PortaPack mode the PC can't open it.

```yaml
devices:
  hackrf: {match: {driver: hackrf}}
stations:
  adsb: {device: hackrf, run: decoder, decoder: readsb, freq: 1090M}
```

- `gain:` is the LNA, 0 to 40 dB in 8 dB steps (default 32).
  `vga_gain:` is the baseband gain, 0 to 62 dB in 2 dB steps (default 48).
  `amp: true` adds the ~11 dB RF amplifier: leave it off near an airport,
  strong replies overload it. `bias_tee: true` powers a mast LNA from the
  antenna port (3.0-3.3 V, 50 mA max).
- A bladeRF x115 has no bias tee, and `bladeRF_adsb` could not keep one on:
  sdrbox refuses `bias_tee: true` there; use an external bias tee.
- sdrbox gives readsb `--sdr-buffer-size=256`, the block size of the HackRF's library. Without it readsb
  decodes only every second half of the signal and logs "a block with an unusual size"
  ([#652](https://github.com/fantuznet/SDR-revival/issues/652)). Add it when you start readsb by hand.
- A HackRF is 8-bit with no front-end filter. A 1090 MHz filter in line helps
  a lot, and an RTL stick or the Airspy usually decodes more aircraft.
- readsb's `ppm` correction only applies to RTL sticks.

## With a bladeRF

Nuand's [bladeRF-adsb](https://github.com/Nuand/bladeRF-adsb) decodes ADS-B
inside the bladeRF's FPGA (error correction included) and the small
`bladeRF_adsb` program hands the decoded frames to readsb on port 30001,
which feeds the map as usual. `06-adsb.sh` builds `bladeRF_adsb` (pinned
commit) when a bladeRF is plugged in, or with `--bladerf`, and puts the
verified FPGA image for your board in `/var/lib/sdrbox/bladerf-adsb`
(`sdrbox firmware fetch bladerf-adsb --dest /var/lib/sdrbox/bladerf-adsb`).

That image is from 2021, and FX3 firmware 2.5.0 and later refuses it. On such
a bladeRF the station keeps the normal hosted image (v0.16.0 or later) and
`bladeRF-cli` pipes the samples to readsb, which decodes them on the PC. The
station checks the firmware at every start, so there is nothing to set.

Before it receives, the station runs `cal dc rx` on a bladeRF 1. The board adds
a constant offset to its samples, about ten times the noise, and that hides most
messages. The calibration takes about a second and never enables the
transmitter.

**Gain:** pin `lna` 6, `rxvga1` 30, `rxvga2` 15 for the ADS-B band in the
[Gain panel](gain.md#dashboard). Measured on an x115 with an XB-200 (which adds
no gain at 1090 MHz), FX3 2.6.0 and a 1090 MHz antenna, 9 seconds each, switched
in turn:

| rxvga1 / rxvga2 | Messages, calibrated | Same signals with the offset |
| --- | --- | --- |
| 30 / 9 | 554 | 22 |
| 30 / 15 | 790 | 40 |
| 30 / 20 | 547 | 22 |

The quick tune chose 25 / 0, which received about half as many as 30 / 15 once
the offset was removed. Close to an airport, lower `rxvga2` first.

```yaml
devices:
  blade: {match: {driver: bladerf}}
stations:
  adsb: {device: blade, run: decoder, decoder: readsb, freq: 1090M, lna: max, vga1: 10, vga2: 6}
```

- bladeRF 1 (x40, x115): `lna:` is `min`, `mid` or `max` (default), `vga1:`
  5 to 30 dB (default 10), `vga2:` 0 to 30 dB (default 6). Near an airport,
  start with `lna: mid`. bladeRF 2.0 micro: `lna: unified` (a fixed 35 dB).
- With FX3 firmware older than 2.5.0, the station loads the ADS-B FPGA image
  each time it starts, into the FPGA's RAM. While it runs, the bladeRF does
  nothing else; after it stops, unplug the bladeRF or run `sdrbox firmware load
  bladerf-hosted` before another program uses it. Nothing is written to its
  flash.
- `bladeRF_adsb` opens the first bladeRF on USB: keep one bladeRF on a box
  that runs this station. Decoding on the PC uses the station's own bladeRF.
- With an XB-200, set `options: {xb200: auto}` on the device. Decoding on the
  PC then switches the board to its bypass for 1090 MHz; `bladeRF_adsb` does
  not.
- "The FPGA image in this bladeRF is too old for its FX3 firmware": unplug and
  replug the bladeRF, so that the PC loads its hosted image again.
- An XB-300 (Nuand's LNA and PA board) or a 1090 MHz filter and LNA helps,
  as with any radio.

## With the box's own decoder

`own_decoder: true` on the station reads the aircraft with `sdrdsp adsb` in place of readsb,
on an RTL-SDR, an Airspy, a HackRF or a bladeRF:

```yaml
stations:
  adsb: {device: rtl-adsb, run: decoder, decoder: readsb, own_decoder: true, freq: 1090M}
```

- It reads weaker messages, along the phase of their carrier, and takes steady carriers near
  1090 MHz out of the signal ([how, and how it compares](windows.md#aircraft)). On Windows it
  is the only one.
- The box's own Map page, message store, tracks and coverage pages work as before. It serves no
  Beast data, so tar1090, feeders, MLAT and the merged receivers do not get this station.
- It takes more computing than readsb: with made-up traffic near an airport 20 to 30 % of a core
  of a 2.1 GHz server processor, and 80 MB of memory. On a Windows laptop with real morning traffic
  near an airport it took 36 % of a core for 22 messages a second from up to 10 aircraft at once.
  Above half a core two more processes help, and a computer that still cannot keep up leaves the
  weakest messages out and says so in the station's log. If it is late even then, the log says
  how much of the signal is lost: take `own_decoder` out, and readsb does the work. On Windows,
  where it is the only decoder, stop another station. It has not been measured on a Raspberry Pi
  yet ([#448](https://github.com/fantuznet/SDR-revival/issues/448)).
- It counts the messages of every aircraft by what they say. From that the
  [3D reception map](reception-3d.md#how-many-of-the-messages-arrive) works out how many of those that
  were sent arrive, and why the others are lost.
- [dump1090x](https://github.com/CharlesBaud/dump1090x) also reads weak messages and needs far less
  computing, but it is not offered as a third decoder. On five recordings of a minute it read
  6,685 messages, this one 11,221 and FlightAware's dump1090 3,319
  ([#413](https://github.com/fantuznet/SDR-revival/issues/413)). `decoder: dump1090` on an RTL-SDR
  starts the program `dump1090-fa`, whichever version of it you have installed.
- With an RTL-SDR it takes 2.4 MS/s, as readsb does. It needs GNU Radio, which the images and
  the packages of sdrdsp bring along.

## In the images

The Raspberry Pi SD-card images and the live USB images (and systems
installed from them) already carry readsb, `airspy_adsb`, `bladeRF_adsb` and
the verified ADS-B FPGA images for the bladeRF 1 (`adsbx40.rbf`,
`adsbx115.rbf` in `/var/lib/sdrbox/bladerf-adsb`): a station works offline
with any of the four radios. For a bladeRF 2.0 micro, fetch its image once:
`sudo sdrbox firmware fetch bladerf-adsb --size xA4 --dest /var/lib/sdrbox/bladerf-adsb`.
The live images install the generic x86_64 `airspy_adsb`; on your own PC,
`sudo scripts/06-adsb.sh --airspy` swaps in the faster build for the CPU.
The images have no compiler: re-running `06-adsb.sh` installs what it needs.

## Interference near 1090 MHz

For a wandering line, multiple tones or a modulated neighbour, compare
the same recording twice with the box's own decoder.

```sh
sdrdsp adsb file:recording.sigmf-meta
sdrdsp adsb file:recording.sigmf-meta --suppress-interference
```

This experimental option also accepts live input. The default decoder
already subtracts steady carriers. The additional filter looks for
persistent energy in groups of 32 overlapping 384-sample spectra. It
attenuates outlying bins beyond ±200 kHz of the centre and skips groups
where more than a quarter of the bins would change. It preserves sample
positions. It cannot undo clipping or distinguish every overlapping signal.
Reduce gain before trying a filter if the receiver is overloaded.

In a synthetic test at 2.4 MS/s, each 0.2-second recording contained
40 frames at 13 dB SNR. The table gives decoded frames and median CPU
time for five runs with Python 3.12 and NumPy FFT on a Linux VM.

| Synthetic input | Default frames | Filtered frames | Default CPU ms | Filtered CPU ms |
| --- | ---: | ---: | ---: | ---: |
| No added interference | 40 | 40 | 32 | 45 |
| Drifting tone | 0 | 40 | 18 | 48 |
| FM tone | 0 | 40 | 35 | 80 |
| 20 tones | 0 | 38 | 87 | 94 |

The [test fixtures](../tests/test_adsb.py) use known frame contents and
arrival times. The option costs CPU even on a clean signal. Real-station
and Raspberry Pi results are still needed
([#448](https://github.com/fantuznet/SDR-revival/issues/448)). A
[filter with the same aim for dump1090](https://github.com/fantuznet/SDR-revival/issues/533)
did not help at the one real station that tried it.

## Several receivers on one map

Every ADS-B station decodes on its own radio and serves Beast on its own
port. `sdrbox serve` runs one more readsb, the merged readsb, which reads
all of them and serves the merged traffic on port 30005, where the map
reads it. So an RTL stick on the roof antenna and the Airspy on a second
antenna (or a HackRF, or the bladeRF) all add aircraft to the same map, and
an aircraft only one of them hears still shows up.

```mermaid
flowchart LR
    a1["antenna 1"] --> rtl["RTL-SDR<br/>readsb"]
    a2["antenna 2"] --> air["Airspy<br/>airspy_adsb + readsb"]
    a3["antenna 3"] --> hack["HackRF<br/>readsb"]
    rtl -- "Beast :30200" --> hub["merged readsb<br/>Beast :30005"]
    air -- "Beast :30201" --> hub
    hack -- "Beast :30202" --> hub
    pi["a Pi or another box"] -. "Beast into :30004" .-> hub
    hub --> map["map :8078"]
    rtl & air & hack -- "aircraft.json each" --> cmp["dashboard: ADS-B receivers"]
```

```yaml
stations:
  adsb:        {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M}
  adsb-airspy: {device: airspy, run: decoder, decoder: readsb, freq: 1090M}
```

Start the second station from the dashboard (or give it the radio's
autostart). Aircraft (ADS-B) from a radio's menu works too. `sdrbox adsb`
lists each station's own port: point a second tar1090, Virtual Radar
Server or `viewadsb --net-connector 127.0.0.1,30201,beast_in` at one port
to look at that receiver alone. Before this, two ADS-B stations both wanted
port 30005: the second one could not start, so only the first radio ever
reached the map.

The merged readsb starts with the first ADS-B station and stops a minute
after the last one. Settings, all optional, in the stations file:

```yaml
adsb:
  merge: true          # false: the old layout, one ADS-B station serves 30005 itself
  beast_port: 30005    # merged output, the map's BEASTPORT
  beast_in: 30004      # Beast input for feeders elsewhere (readsb --net-connector <box>,30004,beast_out)
  window: 900          # seconds the comparison looks back
```

If the health check says **the merged readsb keeps exiting**, the reason
follows it, in readsb's own words, and the same line goes to the journal
(`journalctl -u sdrbox | grep "merged readsb"`). The usual one is a port
already taken ("Address already in use"): `ss -ltnp | grep 3000` names the
program holding it. Up to 0.11.0, a station whose gain sdrbox manages (no
`gain:` set) served Beast on 30005 itself instead of its own feeder port, so
the merged readsb could never start; a station's log line `invoked by:
readsb ... --net-bo-port 30005` shows that case.

### Comparing the receivers

The **ADS-B receivers** panel on the dashboard's **Tracking** page (`/track`) puts the running receivers side
by side over the window (15 minutes by default):

| Column | What it tells you |
| --- | --- |
| msg/s | Mode S messages per second: the first sign of a better antenna, cable or gain |
| Now | aircraft heard in the last minute (with a position) |
| Seen | different aircraft in the window, and the share of all aircraft any receiver heard |
| Only here | aircraft no other receiver heard: what this receiver adds to the map |
| Max km | furthest position heard |
| Signal | median signal on the same aircraft at the same moment, against the other receivers' average: sensitivity of radio, cable and antenna together, with the aircraft as the test source |

The polar plot draws, per receiver, the furthest position in each 15°
direction, with all receivers merged shaded under them: which way each
antenna sees far, and where a directional antenna or a hill shadow shows.
Press **Reset comparison** after changing an antenna, a cable or a gain,
so the numbers only cover the new setup. With `--simulate demo` the panel
shows made-up aircraft so you can see what it looks like.

For an RTL-SDR at 1090 MHz, the panel suggests **lower gain** if the
receiver's noise over the last minute exceeds about -25 dBFS. Try a small
reduction and compare **msg/s** under similar traffic. The hint never changes
the gain. This threshold comes from a simulation and needs a check on a real
receiver.

The panel uses `last1min.local.noise` from that receiver's `stats.json`
when readsb or dump1090-fa supplies it. The window must end during the
current job and within the last 75 seconds. The panel checks up to 32 such
receivers per update, with a 128 KiB limit per file. Aircraft signal levels
and spectrum noise density in dBFS/Hz cannot supply this reading. The box's
own decoder and the demo radios omit the hint.

The command line compares aircraft reports over a chosen interval or from
`aircraft.json` files on another box or an older recording.

```bash
sdrbox adsb compare --seconds 300
sdrbox adsb compare --seconds 0 --source roof=/srv/a/aircraft.json --source attic=/srv/b
sdrbox adsb compare --json
```

Tips for a fair test: same aircraft, same time, so run the receivers
together rather than one after the other; give each the same filter and
LNA except the thing you test; and let it run for a busy hour. A signal
difference of a few dB on dozens of aircraft (n in the panel) is real, a
difference on three aircraft is noise.

### What the antenna misses

A map of what was heard cannot tell "nothing flew there" from "one flew there and was
missed". The layer **Missed aircraft (online data)** on the [Map page](traffic-map.md) can:
press **Compare 10 min**, and the box asks [adsb.fi](https://adsb.fi/) every 15 seconds which
aircraft are around it. Then it shows

- the aircraft in the air that it does not hear, as circles with a cross
- the share heard by direction and distance, from red to green, grey where too few flew
- a sentence on what that says about the antenna, such as a side that something blocks
- the result of the comparison before, so that the antenna can be moved in between.

The same for a terminal, here for five minutes:

```bash
sdrbox adsb online --seconds 300
```

What counts: aircraft in the air, above the horizon of flat ground, there for at least
30 seconds, with a position no older than that. Each one counts once a minute. A share needs
20 of those from 5 aircraft.

The map and terminal count online answers skipped because no usable local
`aircraft.json` was available. A missing or malformed list, or one whose
`now` differs from the box clock by more than 30 seconds, cannot establish
a miss. Check the decoder and system clock. Another current receiver can
still supply the combined comparison. The 3D map checks each receiver's
feed separately. A missing file stops that receiver's count immediately.
A current empty list records silence, so it can count toward a miss. The
per-receiver map allows up to 60 seconds of silence after a message.
When all feeds are unavailable, the 30-second observation starts again
on recovery. Earlier valid counts remain. Legacy lists without `now` use
read time and show a warning because a frozen file cannot be detected
that way.

The comparison needs the antenna's position: set it on the RF map, or as `location:` in the
stations file. Working it out from the aircraft alone was tried on an hour from a real antenna
and gave a wrong place, so the box does not do that
([#426](https://github.com/fantuznet/SDR-revival/issues/426)).

#### A meter for turning and moving it

Aircraft come and go, so a better place shows only after an hour of them. **Antenna meter**,
in the same layer, uses what never changes: an airport's ground station sends the same message
once a second, day and night, and so do vehicles and aircraft that stand still. Open it, press
**Set to zero**, move the antenna, and read how many dB it gained or lost. In a terminal:

```bash
sdrbox adsb meter
```

- Wait 10 s at each place, and stand where you stood before: a body near the antenna counts too.
- Leave the gain as it is. A change of the gain moves the meter as well.
- One real ground station scattered by 0.4 dB and drifted by 0.8 dB over an hour, so 1 dB shows within a
  minute or two, not from one day to the next. Moving the antenna to a better place gave 12 dB.
- It measures one direction. The best place for the ground station need not be the best for
  aircraft from the other side, so run a comparison afterwards.
- Not every place hears such a sender. It takes 20 s to recognise one.
- Nothing is asked online, and the files are read only while the meter is open.

What to keep in mind about the comparison:

- **It asks only when you start it**, and stops by itself. The question contains the
  antenna's place to 0.1° (about 10 km) and a distance: 185 km, or 400 km once the antenna
  hears that far. Nothing that the box received is sent.
- **The online data does not help the decoder.** What the box shows was received by its own
  antenna, or the comparison would say nothing.
- adsb.fi hears only what its own feeders hear, so low aircraft can be missing there too.
- The horizon knows no hills. The [3D reception map](reception-3d.md) does. It also counts missed
  aircraft [without asking anyone](reception-3d.md#how-often-what-is-missed-and-why), for weeks and
  with the reasons, but knows only aircraft that were heard at least once.
- Their data is for personal, non-commercial use, and they ask to be named with a link.

## Versions

readsb is built from source at a pinned tag, checked against its commit
(`scripts/06-adsb.sh`), the same on Debian and Ubuntu. The tar1090 image is
pinned by digest in `adsb/docker-compose.yml` and Dependabot proposes new
digests. The next `sudo ./scripts/01-install.sh` run brings a new image to a
box that has the map running, and leaves a box without the map alone. CI builds
readsb on both systems, runs the exact command line
sdrbox gives it, and starts the pinned map against it (jobs "readsb build"
and "ADS-B map").

Compose limits the tar1090 container's Docker logs to three files of
10 MiB each. The setting applies on container creation or recreation.
Map history and graphs use separate volumes.

## Near an airport

Strong signals from aircraft on approach overload an 8-bit stick. Lower the
gain until the message rate on `/graphs1090` peaks, and keep a 1090 MHz
filter in line ([rf-frontend.md](rf-frontend.md#ads-b-next-to-an-airport)).

## Privacy and the network

The map shows your antenna position and the range outline, which reveal
where you live. Ports 8078 (map), 30003 to 30005 (merged readsb) and each
receiver's own ports (30200 to 30399) answer the local network only ([security.md](security.md)); round the position before sharing
screenshots. Feeding the data to community networks (MLAT and others) is
possible with readsb's net connectors and a feeder container, and is left
out on purpose: it publishes the position too.
