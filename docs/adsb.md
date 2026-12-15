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
    readsb -- "Beast, port 30005" --> map["tar1090 container<br/>map on :8078"]
    readsb -- "aircraft.json" --> store["sdrbox message store<br/>dashboard feed"]
```

![Synthetic flights decoded by the box's Mode S decoder, as on the demo website](img/demo-adsb.png)

The [demo website](https://fantuznet.github.io/SDR-revival/adsb.html)
replays made-up flights encoded into real Mode S frames and decoded back,
with the node clocks fitted from them ([how it is built](demo-site.md)).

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

   Optional on the station: `bias_tee: true` (RTL-SDR Blog V3 only, powers a
   mast LNA) and `beast_port:` (default 30005). `location:` lets readsb place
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
  automatic gain. `bias_tee: true` powers a mast LNA (50 mA at most).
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
  antenna port (3.3 V, 50 mA).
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

```yaml
devices:
  blade: {match: {driver: bladerf}}
stations:
  adsb: {device: blade, run: decoder, decoder: readsb, freq: 1090M, lna: max, vga1: 10, vga2: 6}
```

- bladeRF 1 (x40, x115): `lna:` is `min`, `mid` or `max` (default), `vga1:`
  5 to 30 dB (default 10), `vga2:` 0 to 30 dB (default 6). Near an airport,
  start with `lna: mid`. bladeRF 2.0 micro: `lna: unified` (a fixed 35 dB).
- The station loads the ADS-B FPGA image each time it starts, into the
  FPGA's RAM. While it runs, the bladeRF does nothing else; after it stops,
  unplug the bladeRF or run `sdrbox firmware load bladerf-hosted` before
  another program uses it. Nothing is written to its flash.
- `bladeRF_adsb` opens the first bladeRF on USB: keep one bladeRF on a box
  that runs this station.
- An XB-300 (Nuand's LNA and PA board) or a 1090 MHz filter and LNA helps,
  as with any radio.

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

## Versions

readsb is built from source at a pinned tag, checked against its commit
(`scripts/06-adsb.sh`), the same on Debian and Ubuntu. The tar1090 image is
pinned by digest in `adsb/docker-compose.yml` and Dependabot proposes new
digests. CI builds readsb on both systems, runs the exact command line
sdrbox gives it, and starts the pinned map against it (jobs "readsb build"
and "ADS-B map").

## Near an airport

Strong signals from aircraft on approach overload an 8-bit stick. Lower the
gain until the message rate on `/graphs1090` peaks, and keep a 1090 MHz
filter in line ([rf-frontend.md](rf-frontend.md#ads-b-next-to-an-airport)).

## Privacy and the network

The map shows your antenna position and the range outline, which reveal
where you live. Ports 8078 (map) and 30005 (Beast) answer the local network
only ([security.md](security.md)); round the position before sharing
screenshots. Feeding the data to community networks (MLAT and others) is
possible with readsb's net connectors and a feeder container, and is left
out on purpose: it publishes the position too.
