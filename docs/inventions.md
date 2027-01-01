# Inventions: fun and useful things to do with the box

Forty-two experiments for the radios on the desk (three RTL sticks,
Airspy R2, bladeRF x115 with XB-200, HackRF with PortaPack), the 10 MHz
GPSDO, the antennas, the dish and the Raspberry Pi nodes, chosen for a
house near a busy airport. Each one comes with the physics behind it, what
it is good for, ratings, and **working code**: `sdrdsp invent` simulates
the scene, runs the same code it would run on real data, and checks that
it found what was simulated. Then it runs on your recordings and decoder
logs.

```sh
python3 -m sdrdsp invent list                 # the catalogue, best picks first
python3 -m sdrdsp invent demo all             # every invention on a simulated scene
python3 -m sdrdsp invent demo aircraft-weather
python3 -m sdrdsp invent show meteors         # where to listen, how to get input, options, tips
python3 -m sdrdsp invent run meteors /srv/sdr/graves.sigmf-meta --set t0=1765670400
python3 -m sdrdsp invent run meteors /srv/sdr/graves.sigmf-meta -v   # what it reads and finds
python3 -m sdrdsp invent live meteors airspy -v  # the same, live from the radio
```

`list` shows for each one whether it runs live and where to listen. `show`
prints the frequencies to try (the first is the demo's), the command that
makes its input, the `--set` options with their defaults, the usual pitfall
and ready-made command lines (`--json` for the same as JSON). `run` checks
the input first and says what is wrong in words: a missing `.sigmf-data`,
a text log given to an IQ experiment, a sample rate that is too low, a
recording far from where the experiment listens, an option it does not
know (with the one you probably meant). `-v` adds what was read (length,
rate, centre, lines), the options in force and a summary of the result; on
`live`, one plain line per block or update next to the JSON. A mistyped
name gets the closest match.

All of this is built and tested against simulated signals. The TETRA, DMR,
[weather balloon](#radiosonde) and [FM station](#fm-stations) experiments also
read published recordings of real signals in CI, and the TETRA and DMR
monitors have read real networks and the FM station finder real station names
on the box's own radios. `gps-tof`, `faraday` and `meteors` ran on them and
found nothing yet; `ism-census` and `band-music` gave results that nobody has
checked. `radio-check` warned on every radio for reasons of its own, which are
[corrected](#radio-check); a healthy radio has not confirmed that yet. The rest has not been run on real radios. The counts
are in [Decoders on real signals](support-levels.md#decoders-on-real-signals).

**Everything here only receives.** Nothing decrypts, jams, spoofs or
transmits. Where a signal carries other people's data (ISM sensors, WiFi),
only public metadata is used, identifiers are hashed with a salt that
changes every day, and only counts are kept. See
[Legal limits](#legal-limits).

The dashboard's [Invent panel](dashboard.md#invent-panel) (Lab page) browses the
catalogue, runs the demos and recordings, and starts the live ones on a radio.
When analysing a recording through the dashboard, supply at most 32 options.
Each `key=value` pair can use up to 1,024 UTF-8 bytes, with 8,192 bytes for
all pairs together. Values can be strings, numbers or booleans. The API
rejects invalid options with HTTP 422 before starting the analysis.

## Live input: `sdrdsp invent live`

`run` analyses a recording once. `live` runs the same analysis again and
again on a live stream and prints one JSON line per update, so an
experiment watches in real time. Three kinds of stream:

```sh
# IQ from a radio, in blocks (default frequency, rate and block per experiment)
python3 -m sdrdsp invent live meteors airspy                       # 60 s blocks on GRAVES
python3 -m sdrdsp invent live presence rtlsdr:serial=00000002 --freq 433.92M
python3 -m sdrdsp invent live hydrogen file:hi.sigmf-meta --realtime  # a replay, same code
# text experiments straight from a radio (the decoder or sweep is started for you)
python3 -m sdrdsp invent live aprs airspy                           # sdrdsp rx | direwolf
python3 -m sdrdsp invent live ism-census hackrf                     # sdrdsp iq | rtl_433
python3 -m sdrdsp invent live pmr446 airspy                         # power sweep 446.0-446.2 MHz
python3 -m sdrdsp invent live spectrum-watch airspy --span 863M:870M
# text from a decoder or a sweep: stdin, a growing log file, an sdrbox station
rtl_433 -F json -M level | python3 -m sdrdsp invent live ism-census - --every 60
hackrf_sweep -f 2400:2500 -w 500000 | python3 -m sdrdsp invent live spectrum-watch -
python3 -m sdrdsp invent live ism-census station:ism               # the ism station's decodes
python3 -m sdrdsp invent live-list                                 # what each one listens to
```

### In another country

The frequencies in this page are those of Europe. An experiment reads the
country where the box listens and uses the ones there: the first entry of
`regions:` in the stations file, or else the country the position of the box is
in, or else the country of `licence:`
([regions.md](regions.md#whose-frequencies-count)). `--country US` sets it by
hand, and `--freq` or `--span` always wins. Without a country, and in the rest of
ITU Region 1, nothing changes. The dashboard has the same rule and passes the
country on, so its menu, the TX guard and the radio agree.

| Experiment | Europe | Elsewhere |
| --- | --- | --- |
| aprs | 144.800 MHz | 144.390 in North America, 145.175 in Australia, 144.660 in Japan and so on: the APRS table in [regions.md](regions.md#the-band-plan-itu-regions-1-2-and-3) |
| pmr446 | 446.0-446.2 MHz | also in India and Vietnam. Not in the Americas, Japan, Australia, New Zealand and China: it says so and names the handhelds of that country (FRS and GMRS, UHF CB, PRS). In the rest of Region 3 it runs and says that nobody here knows |
| ism-census | 433.92 MHz | the same, but 922 MHz in Japan, where 433 MHz is an amateur band |
| trunk-id | PMR446 channel 1 | a channel of those handhelds: 462.5625 MHz in the USA and Canada, 476.425 in Australia and New Zealand, 422.2 in Japan, 409.75 in China |
| tetra, dmr | 420 and 438.8 MHz | 460 and 443 MHz in the Americas |
| talk-o-meter, band-music | 98 MHz | 80 MHz in Japan (76-99 MHz). talk-o-meter 98.1 MHz in the Americas, where stations sit on odd tenths |
| sid | DHO38 on 23.4 kHz | NAA on 24.0 kHz in the Americas, NWC on 19.8 kHz in Region 3 |
| meteors | the GRAVES radar | says that GRAVES is out of reach and what to look for instead |
| echo-tof | a DAB+ block | the Americas and Japan have no DAB: it says so |
| clocks | the 10 MHz of a GPSDO | the same. `sdrdsp invent show clocks` also lists the time signals on the air there: DCF77, MSF, ALS162, WWV, WWVB, CHU, JJY |

`sdrdsp invent live-list --country JP` prints the list for a country, and
`sdrdsp invent show pmr446 --country US` says why one makes no sense there. The
Invent panel and the radio menus of the dashboard say the same. A recording is
read everywhere. The tables and their sources are in `sdrdsp/localbands.py`
and `sdrdsp/inventions/local.py`. They were read on 2026-12-26 and tried on
made-up signals only.

| Kind | Experiments | Each update |
| --- | --- | --- |
| IQ from a radio | meteors, hydrogen, presence, navaids, trunk-id, sync-id, tetra, dmr, radiosonde, fm-stations, known-senders, doppler-pass, sid, sferics, clocks, wspr (decoded by wsprd every 2 minutes), gps-tof, echo-tof, moon-echo, faraday, radio-check, talk-o-meter, band-music | one block (`--seconds`) |
| text, fed from a radio by sdrdsp | aprs (Dire Wolf), ism-census (rtl_433), pmr446, spectrum-watch, coax-light (power sweep) | the last lines, every `--every` s |
| text lines only | remote-id, trunk-stats, inmarsat, wifi-census, aircraft-weather, gps-watch and sky-bingo (`json:<dir>/aircraft.json`) | the last lines received, every `--every` s |
| not live | passive-radar (two coherent channels), crystal-tempco, sidereal, refraction (hours or days of data), johnson-noise, gain-linearity (measurement steps), fuzz (makes its own inputs) | record, then `run` |

Each update of an experiment that listens to a radio's IQ carries `overflows`,
the number of times the radio's driver reported lost samples since the start,
and `lost_s` once signal is missing. The others say it on stderr
([monitoring.md](monitoring.md#lost-samples)). It also carries
`blocks_left_out`: how many blocks since the start were not analysed, because
the analysis was slower than the radio. Four finished blocks can wait, and after
that a new one is left out whole. `block` does not count those, so its numbers
go on without a gap. The Invent panel shows all three under the name of the
station. If `blocks_left_out` keeps rising, this computer is too slow for the
experiment: try a lower `--rate`, or stop other stations.

### Which radio runs which experiment

`sdrdsp invent live-list` prints this for the radios in the box, and
`sdrdsp invent show NAME` lists every radio with the reason when it cannot.
The dashboard's radio menus and Invent panel use the same rules. For the
Airspy R2 and the HackRF One, with no converter fitted:

| Experiment | Airspy R2 | HackRF One | Why not |
| --- | --- | --- | --- |
| meteors, hydrogen, presence, navaids, trunk-id, sync-id, tetra, dmr, radiosonde, fm-stations, known-senders, doppler-pass, gps-tof, echo-tof, moon-echo, faraday, radio-check, talk-o-meter, band-music | yes | yes | |
| aprs, ism-census, pmr446, coax-light | yes | yes | coax-light: the Airspy sweeps from 24 MHz |
| clocks, wspr | with a SpyVerter | yes | HF: the Airspy R2 starts at 24 MHz (clocks: measure a harmonic, `--freq 30M`) |
| spectrum-watch | `--span` below 1.8 GHz | yes (hackrf_sweep) | 2.4 GHz is above the Airspy R2 |
| sid, sferics | with a SpyVerter | with an HF upconverter | VLF, 3-30 kHz |
| remote-id, wifi-census | no | no | BLE / WiFi frames: a Bluetooth adapter or a WiFi card in monitor mode |
| inmarsat | no | no | no EGC demodulator is packaged; record L-band IQ, decode elsewhere |
| trunk-stats, aircraft-weather, gps-watch, sky-bingo | no | no | read trunk-recorder's log, the ADS-B decoder's aircraft.json |
| passive-radar | no | no | needs two coherent channels on one clock |
| crystal-tempco, sidereal, refraction, johnson-noise, gain-linearity, fuzz | no | no | not live: logs, scans or measurement steps collected first (fuzz makes its own inputs) |

Each radio runs at a rate it supports: one narrow channel at the slowest
it does well (Airspy R2 2.5 MS/s, HackRF 2 MS/s, read at 4 and halved), wideband ones (hydrogen)
at the next supported rate (the Airspy R2 cannot do 2.4 MS/s). A wideband
block keeps a bounded number of samples spread over the block, so a minute
of IQ never fills the memory. CI plays recordings at those rates and sample
formats (16-bit Airspy, 8-bit HackRF) through the same channelizer, decoder
pipes and sweep (`tests/test_invent_radios.py`).

Each line is `{"event": "invent", "name": ..., "block" or "update": n,
"result": {...}}`, the same result `run` prints. An IQ block is written to a
temporary SigMF file and given to the experiment's `run()`, so live and
recorded data go through the same code. Zero-IF radios (RTL-SDR, HackRF,
bladeRF) are tuned 250 kHz off and the channel cut out beside the DC spike.
Wideband blocks are tuned a quarter of their width off instead, except for
`gps-tof`, `echo-tof`, `dmr`, `radiosonde`, `fm-stations` and the wide looks of `known-senders`, which stay centred on `--freq`.

**Receive only, and polite to sdrbox.** Before opening a radio by hand,
`live` asks the local sdrbox (`--sdrbox`, default `https://127.0.0.1:8080`,
verified with `/etc/sdrbox/tls/server.crt` or `SDRBOX_CA_CERT`,
token from `/etc/sdrbox/token`) whether a station holds it, and refuses if
so: press **Free**, or start the experiment from the radio's menu in the
dashboard ([every radio's menu](dashboard.md#every-radios-menu)), which
takes the lease and passes `--leased`. While the TX guard has a
transmission on this radio or within its guard distance, IQ blocks are
skipped (`"state": "paused"`), never captured.

As an sdrbox station:

```yaml
stations:
  meteors-live: {device: airspy, run: sdrdsp, command: invent, name: meteors, autostart: false}
  presence:     {device: rtl-2, run: sdrdsp, command: invent, name: presence, freq: 433.92M,
                 seconds: 30, set: {window: 20}}
```

Results go to the message feed and the store like any decoder's.

## The catalogue

Ratings from 1 to 5. **Inv** = inventiveness (how unusual and surprising),
**Use** = usefulness (how much you will look at the result), **Diff** =
difficulty (hardware and fiddling). **Score** = 2 Inv + 2 Use - Diff.

| # | Invention | Inv | Use | Diff | Score | Main hardware |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | [Known senders: beacons, VOR, DAB+ transmitters, time signals, satellites](#known-senders) `known-senders` | 4 | 5 | 1 | 17 | Any receiver and the antenna to be judged |
| 2 | [Winds and temperature aloft from airliners](#aircraft-weather) `aircraft-weather` | 5 | 4 | 2 | 16 | ADS-B antenna + RTL (readsb, already running) |
| 3 | [Drone Remote ID decoder](#remote-id) `remote-id` | 4 | 5 | 2 | 16 | BLE sniffer or Pi Bluetooth, monitor-mode WiFi |
| 4 | [Speed of light and coax velocity factor](#coax-light) `coax-light` | 4 | 4 | 1 | 15 | HackRF sweep, a T, a cable stub |
| 5 | [Fuzzer for the box's own parsers and experiments](#fuzz) `fuzz` | 3 | 5 | 1 | 15 | None: the box's own software |
| 6 | [FM station finder: names, countries and distant reception](#fm-stations) `fm-stations` | 4 | 4 | 1 | 15 | Any radio, FM antenna |
| 7 | [ISM census of 315/433/868 MHz transmitters](#ism-census) `ism-census` | 3 | 5 | 2 | 14 | RTL sticks + rtl_433, Pi nodes for location |
| 8 | [Meteor scatter counter (GRAVES radar)](#meteors) `meteors` | 4 | 4 | 2 | 14 | Any radio, 2 m Yagi or VHF vertical |
| 9 | [WSPR propagation panel](#wspr) `wspr` | 3 | 5 | 2 | 14 | HF wire + Airspy/SpyVerter or bladeRF/XB-200 |
| 10 | [Johnson noise thermometer: noise figure from a hot and cold resistor](#johnson-noise) `johnson-noise` | 4 | 4 | 2 | 14 | Airspy R2 or HackRF, 50 ohm terminator, ice and hot water |
| 11 | [Weather balloons (RS41 radiosondes)](#radiosonde) `radiosonde` | 3 | 5 | 2 | 14 | Any radio, 400-406 MHz antenna with a view of the sky |
| 12 | [APRS station, track and weather map](#aprs) `aprs` | 2 | 5 | 1 | 13 | RTL on 144.800 MHz (Dire Wolf) |
| 13 | [Quartz crystal warm-up and temperature coefficient](#crystal-tempco) `crystal-tempco` | 3 | 4 | 1 | 13 | GPSDO, each radio, a thermometer |
| 14 | [GPS interference watch: jamming seen through the aircraft overhead](#gps-watch) `gps-watch` | 3 | 4 | 1 | 13 | ADS-B antenna + RTL (readsb, already running) |
| 15 | [Photon detector: 21 cm hydrogen line and Sun scans](#hydrogen) `hydrogen` | 5 | 3 | 3 | 13 | Airspy R2 + LNA + dish or horn; the satellite dish |
| 16 | [Human presence and breathing detector](#presence) `presence` | 4 | 4 | 3 | 13 | Any radio on a steady carrier |
| 17 | [PMR and trunked-radio signal identifier](#trunk-id) `trunk-id` | 4 | 4 | 3 | 13 | Any radio on one channel, VHF/UHF antenna |
| 18 | [Digital-voice mode by its frame sync pattern](#sync-id) `sync-id` | 4 | 4 | 3 | 13 | Any radio on one channel, VHF/UHF antenna |
| 19 | [Allan deviation of every radio vs the GPSDO](#clocks) `clocks` | 3 | 4 | 2 | 12 | GPSDO + each radio |
| 20 | [Atmospheric refraction: the k-factor from ADS-B range](#refraction) `refraction` | 4 | 3 | 2 | 12 | ADS-B antenna + RTL (readsb, already running) |
| 21 | [Lightning sferics counter (VLF)](#sferics) `sferics` | 4 | 3 | 2 | 12 | bladeRF + XB-200 or sound card, wire |
| 22 | [Solar flare detector (VLF sudden ionospheric disturbances)](#sid) `sid` | 4 | 3 | 2 | 12 | bladeRF + XB-200 or sound card, loop or wire |
| 23 | [Drone video link and WiFi load watch](#spectrum-watch) `spectrum-watch` | 3 | 4 | 2 | 12 | HackRF + 2.4/5.8 GHz antenna |
| 24 | [Time of flight of broadcast echoes (and of a cable)](#echo-tof) `echo-tof` | 4 | 3 | 2 | 12 | Airspy R2 or HackRF, VHF antenna (or a splitter and two cables) |
| 25 | [Radio self-test: ppm, image rejection, phase noise, spurs](#radio-check) `radio-check` | 2 | 5 | 2 | 12 | Airspy R2 or HackRF, a clean carrier (GPSDO, generator) |
| 26 | [Satellite closest approach from Doppler](#doppler-pass) `doppler-pass` | 4 | 3 | 3 | 11 | Any radio, satellite antenna; GPSDO |
| 27 | [Inmarsat: geostationary wobble and safety broadcasts](#inmarsat) `inmarsat` | 4 | 3 | 3 | 11 | Airspy or HackRF + L-band patch, GPSDO |
| 28 | [VOR radial and ILS localizer decoder](#navaids) `navaids` | 4 | 3 | 3 | 11 | Any radio, airband antenna |
| 29 | [Passive radar on DAB+/DVB-T](#passive-radar) `passive-radar` | 5 | 3 | 5 | 11 | Two coherent channels, two antennas |
| 30 | [PMR446 walkie-talkie channel census](#pmr446) `pmr446` | 2 | 4 | 1 | 11 | RTL stick, rtl_power or hackrf_sweep |
| 31 | [Trunked-radio traffic: talkgroups, Erlangs and blocking](#trunk-stats) `trunk-stats` | 3 | 4 | 3 | 11 | Airspy or HackRF + trunk-recorder/SDRTrunk |
| 32 | [GPS satellites and their signal's time of flight](#gps-tof) `gps-tof` | 4 | 3 | 3 | 11 | Airspy R2 or HackRF, active GPS antenna (bias tee) |
| 33 | [Faraday rotation: ionospheric electron content from satellite fades](#faraday) `faraday` | 5 | 2 | 3 | 11 | Airspy R2 or HackRF, linear 2 m antenna |
| 34 | [TETRA network monitor: networks, cells, load and encryption flags](#tetra) `tetra` | 3 | 4 | 3 | 11 | Any radio over a TETRA band, 400 MHz antenna |
| 35 | [DMR network monitor: repeaters, slot use and encryption flags](#dmr) `dmr` | 3 | 4 | 3 | 11 | Any radio over a DMR band, 70 cm antenna |
| 36 | [The sidereal day and the length of the year from drift scans](#sidereal) `sidereal` | 4 | 2 | 2 | 10 | Fixed dish or horn + LNA, any radio |
| 37 | [Moon echo of the GRAVES radar, found by its predicted Doppler](#moon-echo) `moon-echo` | 5 | 2 | 4 | 10 | Airspy R2 or HackRF, 2 m Yagi aimed at the Moon |
| 38 | [Gain linearity: 1 dB compression and dynamic range per gain setting](#gain-linearity) `gain-linearity` | 2 | 4 | 2 | 10 | Airspy R2 or HackRF, a step attenuator |
| 39 | [Talk-o-meter: speech versus music on an FM station](#talk-o-meter) `talk-o-meter` | 3 | 2 | 1 | 9 | Airspy R2 or HackRF, FM antenna |
| 40 | [Sky bingo: a daily plane-spotting card filled in by ADS-B](#sky-bingo) `sky-bingo` | 3 | 2 | 1 | 9 | Airspy R2 or HackRF at 1090 MHz (readsb) |
| 41 | [WiFi client counter with distance rings](#wifi-census) `wifi-census` | 2 | 3 | 2 | 8 | Monitor-mode WiFi card (no SDR) |
| 42 | [Band music: turn a band's activity into a melody (WAV)](#band-music) `band-music` | 3 | 1 | 1 | 7 | HackRF sweep or any recording |

The table and the references are checked against the code by the test
suite (`tests/test_inventions.py`), so they cannot drift apart. Every
Monday the **Inventions soak** workflow runs each demo on 300 random
scenes on GitHub's x86-64 and ARM64 runners and fails if one passes fewer
than 97 % of them. The
dashboard's **WSPR and APRS** panel (Ham radio page) shows two of them live.

### Top picks

1. **Winds aloft** turns the ADS-B receiver you already have into a
   weather station for the whole sky: free data, real physics, a new
   graph every hour.
2. **Remote ID** answers the question everybody near an airport asks
   ("whose drone is that, and where is the pilot?") with a broadcast that
   is designed to be read by anyone.
3. **Meteor counting** is the cheapest real science here: one stick, one
   antenna, results the first night. The Geminids peak around 13 and 14
   December.
4. **The ISM census** is the "how many 433/868 MHz things are around me,
   and where" idea: weather stations, door bells, meters, smoke detectors,
   and tyre sensors of passing cars as a traffic counter.
5. **The hydrogen line** is the "photon detector": detect our galaxy's gas
   and measure how fast it moves, with the Airspy and a small dish.
6. **Weather balloons** pass over twice a day and tell their position,
   height and temperature once a second. Follow one on the map, and go and
   find it where it lands.
7. **The speed of light from a T-piece**: a cable stub and a HackRF sweep
   measure c (or your coax's velocity factor) on the kitchen table.
8. **WSPR** shows which bands are open where, day and night, from your own
   receiver and the worldwide archive.

```mermaid
flowchart LR
    subgraph radios["Radios and inputs"]
        r1["RTL sticks<br/>readsb · rtl_433"]
        r2["Airspy R2<br/>1420 MHz · VHF"]
        r3["bladeRF + XB-200<br/>VLF to UHF"]
        r4["HackRF<br/>hackrf_sweep"]
        r5["Pi nodes<br/>BLE · WiFi · remote radios"]
        g["10 MHz GPSDO"]
    end
    radios --> files["SigMF recordings<br/>decoder logs (JSON, CSV)"]
    g -.-> r2 & r3 & r4
    files --> inv["sdrdsp invent run NAME FILE"]
    sim["sdrdsp invent demo NAME<br/>simulated scene"] --> inv
    inv --> out["JSON results<br/>counts · profiles · positions"]
    hub["sdrdsp hub<br/>archives and live platforms"] --> inv
    out -. "export, opt-in share" .-> hub
```

Archives and online platforms plug in through `sdrdsp hub`: space weather
for the flare detector, the WSPR archive, OpenSky aircraft, SatNOGS
frequencies, SondeHub radiosondes (temperature aloft to compare with the
airliners), aprs.fi and APRS-IS. Sharing your own decodes (WSPRnet, APRS-IS)
is opt-in and off by default. See [data-sharing.md](data-sharing.md).

Every invention is a module in [`sdrdsp/inventions/`](../sdrdsp/inventions/)
with the same three parts: `META` (ratings, hardware, input), `demo(seed)`
(simulate, analyse, check) and `run(path, opts)` (real input). They use
only numpy, so they also run on the Pi nodes. Options for `run` are given
as `--set key=value`.

<a id="aircraft-weather"></a>

## Winds and temperature aloft from airliners

**Idea.** Aircraft overhead answer the radar with Mode S Enhanced
Surveillance registers that readsb decodes: ground speed and track (BDS
5,0: how they move over the ground), true airspeed (TAS), Mach and
magnetic heading (BDS 5,0 and 6,0: how they move through the air). The
difference between the two vectors is the wind at that height. And Mach
plus TAS give the speed of sound, hence the temperature: a = TAS / M,
T = a² / (γR). Each aircraft is a weather balloon.

```mermaid
flowchart LR
    gs["ground vector<br/>ground speed + track<br/>(ADS-B velocity / BDS 5,0)"] --> w["wind = ground - air<br/>speed, from-direction"]
    air["air vector<br/>true airspeed + heading<br/>(BDS 5,0 / 6,0)"] --> w
    mach["Mach (BDS 6,0)"] --> a["speed of sound a = TAS / M"]
    air --> a
    a --> t["temperature T = a² / (γR)"]
    w & t --> prof["profile per 4000 ft layer<br/>vs ISA"]
```

**Analysis.** TAS comes in 2 kt steps and Mach in 0.004 steps, so one
aircraft gives the temperature to a few degrees; averaging the dozens of
aircraft per hour in 4000 ft layers brings it to about a degree, and the
wind to a few knots (the simulated test recovers a veering jet profile to
within 6 kt and ISA+5 °C to within 3 °C). Magnetic heading needs the local
declination, about +3° in western Switzerland in 2026 (check NOAA's calculator; the
code takes `true_heading` when readsb provides it).

**Use cases.** Wind and temperature profile over the house every hour;
the bise and föhn seen aloft; temperature inversions in winter; jet stream
position; comparison with a [weather balloon](#radiosonde) twice a day. The same
snapshots also give the **receiver coverage**: the furthest aircraft per
15° sector draws the horizon of the ADS-B antenna (hills, mountains, buildings).

**Run it.**

```sh
python3 -m sdrdsp invent demo aircraft-weather
# save readsb's aircraft.json every 10 s for an hour, then:
python3 -m sdrdsp invent run aircraft-weather /srv/sdr/aircraft-snaps \
  --set home=46.5:7.0 --set layer=4000
```

**References.** [The 1090 MHz Riddle (Mode S decoding, Junzi Sun)](https://mode-s.org/decode/) · [readsb](https://github.com/wiedehopf/readsb)

<a id="remote-id"></a>

## Drone Remote ID decoder

**Idea.** EU class-marked drones (C1 to C3, and drones flown in the
Specific category) must broadcast Direct Remote ID: serial number,
position, height, speed and the pilot's position, over Bluetooth
advertising or WiFi beacons, in the ASTM F3411 / ASD-STAN EN 4709-002
format (the same 25-byte messages as the open-source opendroneid project).
It exists so that anyone nearby can read it.

**Analysis.** The decoder reads BLE service data for UUID 0xFFFA
(application code 0x0D, counter, one message) and the WiFi vendor element
(OUI FA:0B:BC, type 0x0D, counter, message pack). It decodes Basic ID,
Location, Self ID, System (operator position) and Operator ID messages,
merges them per drone and adds distance and bearing from home. BLE range
is a few hundred metres, WiFi beacons more. Older drones and toys send
nothing: the HackRF's [spectrum watch](#spectrum-watch) is the cue,
Remote ID the confirmation.

**Use cases.** A drone log for the house (near an airport the control zone covers
most of the area, so a drone flying there is worth knowing about); pilot
position for a complaint to the police; statistics of who flies where.

**Run it.** Capture adverts with an nRF52840 dongle (nRF Sniffer), `btmon`
on a Pi, or a monitor-mode WiFi card, and write the payloads as hex, one
per line.

```sh
python3 -m sdrdsp invent demo remote-id
python3 -m sdrdsp invent run remote-id rid-hex.txt --set home=46.5:7.0
```

**References.** [opendroneid-core-c](https://github.com/opendroneid/opendroneid-core-c) · [EASA: civil drones](https://www.easa.europa.eu/en/domains/civil-drones)

<a id="meteors"></a>

## Meteor scatter counter (GRAVES radar)

**Idea.** The French GRAVES space-surveillance radar near Dijon, a few
hundred km from western Switzerland, transmits a continuous carrier on 143.050 MHz towards
the southern sky. It is normally below our horizon; when a meteor burns
up about 100 km high, its ionised trail reflects the carrier for a tenth
of a second to several seconds. Tuned in USB 1 kHz below (143.049 MHz),
each meteor is a short whistle near 1 kHz.

**Analysis.** Short FFT frames (50 ms), a per-bin median removes steady
carriers and birdies, frames above 14 dB form pings, fading tails closer
than 0.6 s are merged. Each ping has a start, duration, peak SNR and
Doppler offset (head echoes of fast meteors show tens of Hz). Rates per
hour show the daily cycle (more after midnight, when our side of the
Earth faces forward along its orbit) and the showers.

**Use cases.** A meteor counter running all year; the Geminids (peak
around 13-14 December), Perseids (12 August), Quadrantids (3-4 January);
comparison with the IMO's visual counts; the GPSDO makes the Doppler
measurements absolute.

**Run it.**

```sh
python3 -m sdrdsp invent demo meteors
python3 -m sdrdsp record rtlsdr 143.049M --rate 250k --channel 8k --seconds 3600
python3 -m sdrdsp invent run meteors /srv/sdr/graves.sigmf-meta --set t0=$(date -d '1 hour ago' +%s)
```

**References.** [GRAVES (Wikipedia)](https://en.wikipedia.org/wiki/Graves_(system)) · [International Meteor Organization](https://www.imo.net/)

<a id="ism-census"></a>

## ISM census of 315/433/868 MHz transmitters

**Idea.** rtl_433 decodes about 250 kinds of unencrypted broadcast
telemetry: weather stations, thermometers, door bells, smoke and door
sensors, energy meters, remotes and tyre pressure sensors (TPMS). The
census counts them by band and category, how often each talks, how loud
it is (a rough distance) and, with two or more receivers, a rough position.

**Analysis.** Categories come from rtl_433's model names; bands from the
reported frequency (315 MHz devices in Europe are imported US car keys
and sensors, 915 MHz ones are out of place too; in the Americas they are at
home, and Region 3 has [a band per country](regions.md#sensors-in-asia-and-the-pacific)).
The position is an
RSSI-weighted centroid of the nodes that heard the burst: tens to hundreds
of metres (about 200 m in the simulation with nodes 300 m apart). For
metre-level fixes, record the same bursts on the GPSDO-timed nodes and
use the TDOA chain ([tdoa.md](tdoa.md)). Tyre sensors only add to a
traffic count: four sensors seen together are one car.

**Use cases.** How many 433 and 868 MHz devices surround the house; which
neighbour's weather station is the noisy one; the band's duty cycle before
choosing a frequency for your own sensors; a car counter on the street
without a camera.

**Run it.**

```sh
python3 -m sdrdsp invent demo ism-census
rtl_433 -f 433.92M -f 868.3M -H 30 -M level -M time:unix -F json > ism.jsonl
python3 -m sdrdsp invent run ism-census ism.jsonl \
  --set nodes='box=46.5:7.0;pi-north=46.5027:7.0'
```

Records need a `node` field per receiver for placement (add it with `jq`
on each node before merging).

**References.** [rtl_433](https://github.com/merbanan/rtl_433)

<a id="hydrogen"></a>

## Photon detector: 21 cm hydrogen line and Sun scans

**Idea.** Neutral hydrogen in the Milky Way emits at 1420.405751768 MHz.
With a dish or a horn, an LNA, a 1420 MHz filter and the Airspy R2, the
line shows up after minutes of averaging as a bump a few percent above the
noise. Its Doppler shift is the gas's radial velocity; repeating along the
galactic plane traces the rotation curve of the galaxy, the classic
evidence for dark matter. The same code is a total-power radiometer:
Y-factor system temperature (hot = trees, cold = sky), and drift scans of
the Sun through the satellite dish (Ku band LNB, 1-2 GHz IF into the
Airspy or HackRF) give the dish's beamwidth.

**Analysis.** Welch-averaged spectrum, band shape removed with a
polynomial fitted away from the line, smoothed over 40 kHz, peak and
centroid give the velocity (about 1 km/s in the simulation of a 5 % line).
Correcting to the local standard of rest (LSR) needs the date, time and
pointing; astropy does it in a few lines and is left as an extension.
`photons_per_second(-100 dBm)` says about 10¹¹ photons per second at
1420 MHz: a radio receiver is a very busy photon counter.

**Use cases.** First light of the galaxy from the garden; the rotation
curve over a season; dish beamwidth and pointing from the Sun; system
temperature before and after an LNA swap.

**Run it.**

```sh
python3 -m sdrdsp invent demo hydrogen
python3 -m sdrdsp record airspy 1420.6M --rate 2.5M --seconds 600
python3 -m sdrdsp invent run hydrogen /srv/sdr/hi.sigmf-meta --set nfft=256
python3 -m sdrdsp invent run hydrogen sun-drift.csv --set dec=-23.2   # t, power
```

**References.** [Hydrogen line (Wikipedia)](https://en.wikipedia.org/wiki/Hydrogen_line) · [Society of Amateur Radio Astronomers](https://www.radio-astronomy.org/)

<a id="presence"></a>

## Human presence and breathing detector

**Idea.** A body is mostly salt water. Someone walking between a
transmitter and a receiver changes the multipath, and a steady carrier's
level flickers by a few dB at 0.2-3 Hz. Someone sitting still still
breathes: the chest moves a few millimetres, a tiny periodic change at
0.15-0.5 Hz (9-30 breaths per minute).

**Analysis.** The level of one carrier is taken ten times a second. The
first minute (an empty room) sets the baseline; each 30 s window is
"motion" when the 0.6-3 Hz part is four times the baseline, "still" when
the 0.15-0.5 Hz spectrum has a clear peak (and gives breaths per minute),
"empty" otherwise. Breathing detection needs the carrier to pass close to
the person and a stable receiver; motion detection works through walls.
Illuminators: a DAB+ or FM carrier, or a low-power beacon you transmit
under your licence.

**Use cases.** A presence sensor without camera or microphone; "is
anyone in the workshop"; sleep breathing rate as a curiosity (not a
medical device).

**Run it.**

```sh
python3 -m sdrdsp invent demo presence
python3 -m sdrdsp invent run presence /srv/sdr/room.sigmf-meta --set offset=12k
python3 -m sdrdsp invent run presence level.csv   # t, dB at 10 per second
```

**References.** [Vital-Radio (MIT): breathing from radio reflections](http://witrack.csail.mit.edu/vitalradio/)

<a id="sid"></a>

## Solar flare detector (VLF sudden ionospheric disturbances)

**Idea.** Military VLF transmitters (DHO38 in Germany on 23.4 kHz, ICV in
Sardinia on 20.27 kHz) reach Switzerland by bouncing off the ionosphere's D
layer. A solar flare's X-rays thicken that layer within minutes, and the
received level jumps, then relaxes over half an hour or more. Stanford's
SuperSID network does this with a sound card. In the Americas listen to NAA in
Maine on 24.0 kHz, in Asia and the Pacific to NWC in Australia on 19.8 kHz.

**Analysis.** The carrier level every few seconds; a three-hour running
median removes the sunrise and sunset steps; a rise of 3 dB within 15
minutes is a flare, with its peak time, size and half-decay time.
Compare with the GOES X-ray flux. Only the carrier's strength is used.

**Use cases.** A flare log through the solar maximum; the day-night
ionosphere seen every day; with the GPSDO on the receiver, the carrier's
phase as well (much more sensitive).

**Run it.**

```sh
python3 -m sdrdsp invent demo sid
python3 -m sdrdsp invent run sid /srv/sdr/vlf.sigmf-meta --set offset=23.4k --set step=10
```

**References.** [Stanford SuperSID](http://solar-center.stanford.edu/SID/) · [NOAA SWPC GOES X-ray flux](https://www.swpc.noaa.gov/products/goes-x-ray-flux)

<a id="sferics"></a>

## Lightning sferics counter (VLF)

**Idea.** A lightning stroke radiates a huge impulse that travels
thousands of kilometres in the Earth-ionosphere waveguide below 30 kHz.
A long wire or a loop into the bladeRF's XB-200 (or the sound card)
records "sferics": millisecond clicks, dozens per second when a storm is
active anywhere in Europe.

**Analysis.** Mains hum below 1 kHz is cut, impulses above twelve times
the median envelope are strokes, with a 5 ms dead time; a rate per minute
and a strength histogram follow. With two or more GPSDO-timed nodes the
arrival times feed the TDOA solver, as the Blitzortung network does.

**Use cases.** A storm alarm before thunder is audible; storm season
statistics; a test of the VLF antenna before the SID experiment.

**Run it.**

```sh
python3 -m sdrdsp invent demo sferics
python3 -m sdrdsp invent run sferics vlf.wav --set k=12
```

**References.** [Blitzortung](https://www.blitzortung.org/) · [Radio atmospheric signal (Wikipedia)](https://en.wikipedia.org/wiki/Radio_atmospheric_signal)

<a id="spectrum-watch"></a>

## Drone video link and WiFi load watch

**Idea.** `hackrf_sweep` covers 2.4 and 5.8 GHz many times a second. Over
a minute each frequency gets a duty cycle, busy neighbours form emitters
with a width, and simple physics sorts them: wide and always on is a
continuous video downlink (drone OcuSync/O3, analogue FPV, wireless
cameras); wide and bursty is WiFi; narrow and flickering over a range is
a frequency hopper (RC controllers, Bluetooth).

**Analysis.** It is a hint, not a proof: a busy WiFi link can look
continuous. Remote ID (above) confirms a drone; the HackRF never
transmits here.

**Use cases.** "Is a drone filming nearby"; which WiFi channels are free;
a check that your own 5.8 GHz link is clean.

**Run it.**

```sh
python3 -m sdrdsp invent demo spectrum-watch
hackrf_sweep -f 2400:2500 -w 500000 -l 32 -g 20 -N 120 > sweep.csv
python3 -m sdrdsp invent run spectrum-watch sweep.csv --set above=10
```

**References.** [hackrf_sweep](https://hackrf.readthedocs.io/en/latest/hackrf_tools.html)

<a id="clocks"></a>

## Allan deviation of every radio vs the GPSDO

**Idea.** Feed a GPSDO-derived carrier (a harmonic of the 10 MHz) to each
radio in turn and track its frequency once a second. The Allan deviation
over averaging times tau tells the oscillator's story: white noise falls
as 1/sqrt(tau), the floor shows how stable it can be, a rise means drift.

**Analysis.** Overlapping Allan deviation from fractional frequency;
offset in ppm and drift in ppb per hour on the side. The RTL Blog V3's
TCXO, the NooElec's crystal, the Airspy R2 and the bladeRF's VCTCXO land
in very different places, and the numbers say which radio gets the TDOA
or hydrogen-line job, and how long to let it warm up.

**Run it.**

```sh
python3 -m sdrdsp invent demo clocks
python3 -m sdrdsp invent run clocks /srv/sdr/rtl-vs-gpsdo.sigmf-meta --set nominal=100M
python3 -m sdrdsp invent run clocks freq.csv --set nominal=100M   # t, Hz
```

**References.** [Allan variance (Wikipedia)](https://en.wikipedia.org/wiki/Allan_variance)

<a id="passive-radar"></a>

## Passive radar on DAB+/DVB-T

**Idea.** A broadcast transmitter (for example a mountain-top DAB+
site) is a free, powerful illuminator. One channel listens to the
transmitter, a second to the airport. Aircraft show up as weak, delayed,
Doppler-shifted copies of the broadcast: the cross-ambiguity function over
delay and Doppler turns them into peaks.

```mermaid
flowchart LR
    tx(("DAB+ / DVB-T<br/>transmitter")) -->|direct path| ref["reference antenna<br/>channel 1"]
    tx --> ac(("aircraft"))
    ac -->|"echo: delayed,<br/>Doppler-shifted"| surv["surveillance antenna<br/>channel 2"]
    tx -. "direct leak<br/>(cancelled)" .-> surv
    ref & surv --> caf["cross-ambiguity<br/>delay x Doppler"]
    caf --> out["bistatic range<br/>and speed"]
```

**Analysis.** The direct signal and static clutter are removed by least
squares over a few delay taps, then the batched cross-ambiguity function
(per delay: multiply, integrate in blocks, FFT across blocks) gives
bistatic range and speed. The hard part is hardware: the two channels
must share one clock (two RTL sticks on one crystal or on the GPSDO, as
KrakenSDR does), and a 1.5 MHz DAB+ block gives about 200 m of range
resolution. The simulation finds an echo 35 dB under the direct signal.

**Use cases.** Aircraft on approach without ADS-B; cars on
the motorway; a radar that emits nothing.

**Run it.**

```sh
python3 -m sdrdsp invent demo passive-radar
python3 -m sdrdsp invent run passive-radar ref.sigmf-meta --set surv=surv.sigmf-meta \
  --set max_delay=128 --set max_doppler=300
```

**References.** [Passive radar (Wikipedia)](https://en.wikipedia.org/wiki/Passive_radar) · [KrakenSDR documentation](https://github.com/krakenrf/krakensdr_docs/wiki)

<a id="navaids"></a>

## VOR radial and ILS localizer decoder

**Idea.** A VOR beacon sends two 30 Hz tones: AM whose phase turns with
direction, and FM on a 9960 Hz subcarrier that is the same everywhere.
Their phase difference is your magnetic bearing from the beacon; two VORs
give a fix without GPS. An ILS localizer is two beams modulated at 90 and
150 Hz; the difference in depth of modulation (DDM) says how far left or
right of the runway's extended centreline you are.

**Analysis.** AM demodulation, zero-phase filters so phases survive, an
analytic-signal FM demodulator for the subcarrier, single-bin DFTs at
30 Hz (VOR) or 90 and 150 Hz (ILS). The simulation recovers the radial to
a fraction of a degree. Frequencies are in the Swiss AIP (skyguide).

**Use cases.** Navigate like an aircraft with a dongle; check where the
house is on the local airport's localizer; a lesson in AM, FM and phase in one signal.

**Run it.**

```sh
python3 -m sdrdsp invent demo navaids
python3 -m sdrdsp invent run navaids vor.sigmf-meta
python3 -m sdrdsp invent run navaids loc.sigmf-meta --set kind=ils
```

**References.** [VOR (Wikipedia)](https://en.wikipedia.org/wiki/VHF_omnidirectional_range) · [ILS (Wikipedia)](https://en.wikipedia.org/wiki/Instrument_landing_system)

<a id="doppler-pass"></a>

## Satellite closest approach from Doppler

**Idea.** A satellite's beacon slides from above to below its frequency
during a pass. Fitting a straight-line pass gives the time of closest
approach, the distance, the speed and the true centre frequency; if the
beacon's frequency is published, the difference is your receiver's error,
a GPS-free ppm check.

**Analysis.** Peak tracking once a second, then a Gauss-Newton fit with a
starting point read from the curve itself. The straight-line model
ignores Earth's rotation and curvature; good for passes high above the
horizon, and the residual says when it is not good enough. With the GPSDO
the fit is precise enough to check the published orbital elements.

**Run it.**

```sh
python3 -m sdrdsp invent demo doppler-pass
python3 -m sdrdsp invent run doppler-pass pass.sigmf-meta --set nominal=437.8M
python3 -m sdrdsp invent run doppler-pass track.csv          # t, Hz
```

**References.** [SatNOGS](https://satnogs.org/) · [CelesTrak orbital elements](https://celestrak.org/)

<a id="wifi-census"></a>

## WiFi client counter with distance rings

**Idea.** Phones probing for networks send their address and are heard
with a level; a log-distance model turns the level into a ring (room,
house, garden, street). Most phones use random addresses that rotate, so
counts per five-minute window are an honest upper bound.

**Analysis.** Only management-frame headers are read, no payloads, no
association; addresses are hashed with a daily salt and never stored.
The SDRs do not decode WiFi; a monitor-mode card (the Pi's own with
nexmon, or a USB card) does. This is not the most interesting
thing to do with WiFi; spectrum watch and Remote ID are better.

**Run it.**

```sh
python3 -m sdrdsp invent demo wifi-census
tshark -i wlan0mon -l -Y 'wlan.fc.type_subtype == 4' -T fields \
  -e frame.time_epoch -e wlan.sa -e radiotap.dbm_antsignal > probes.tsv
python3 -m sdrdsp invent run wifi-census probes.tsv --set window=300
```

**References.** [MAC address randomization (Wikipedia)](https://en.wikipedia.org/wiki/MAC_address#Randomization)

<a id="wspr"></a>

## WSPR propagation panel

**Idea.** WSPR ("whisper") beacons send a callsign, a 4-character locator
and their power in a two-minute, 6 Hz wide transmission that decodes 28 dB
below the noise. Thousands of receivers report what they hear to WSPRnet,
so a receiver on an HF wire turns the box into a 24-hour propagation lab:
which bands are open to which continents, when, how far per watt, and how
the greyline (dawn and dusk) stretches paths.

```mermaid
flowchart LR
    rx["HF wire<br/>Airspy + SpyVerter<br/>or bladeRF + XB-200"] --> dec["wsprd / WSJT-X<br/>ALL_WSPR.TXT"]
    dec --> panel["sdrdsp invent run wspr<br/>dashboard WSPR panel"]
    arch[("wspr.live archive<br/>sdrdsp hub fetch wspr")] --> panel
    dec -. "opt-in<br/>sdrdsp hub share wsprnet" .-> net[("WSPRnet")]
    panel --> out["per band: spots, stations,<br/>farthest, km per watt,<br/>open hours, day/night/greyline"]
```

**Analysis.** The parser reads the decode files of wsprd and WSJT-X
(their columns differ; it looks for the frequency, then callsign, locator
and power) and archive rows from wspr.live. Each path gets its distance
and bearing from the locators, its km per watt, and a light label: the
Sun at both ends and the midpoint decides day, night or greyline (Sun
between -12° and +6° at either end). The simulated day puts 20 m spots on
sunlit paths and 40 m on dark ones, and the summary finds that split.

**Use cases.** Choose the band for a contact tonight; see the grey line
open the long path to Australia at dawn; compare antennas (two days, same
band, compare median SNR per station); watch a geomagnetic storm (Kp from
`sdrdsp hub fetch swpc-kp`) close the polar paths.

**Run it.**

```sh
python3 -m sdrdsp invent demo wspr
python3 -m sdrdsp invent run wspr ~/.local/share/WSJT-X/ALL_WSPR.TXT --set rx_loc=AA00aa
python3 -m sdrdsp hub fetch wspr --set call=N0CALL --set hours=24 --out archive.jsonl
python3 -m sdrdsp invent run wspr archive.jsonl
```

The dashboard shows the same summary in its **WSPR and APRS** panel on the Ham radio page
(`sdrbox serve --wspr-log ... --wspr-locator ...`).

**References.** [WSPR protocol (K1JT)](https://wsjt.sourceforge.io/wsjtx.html) · [wspr.live archive](https://wspr.live/) · [WSPRnet](https://www.wsprnet.org/)

<a id="aprs"></a>

## APRS station, track and weather map

**Idea.** APRS is the amateur packet network on 144.800 MHz in Europe
([elsewhere](#in-another-country) on another frequency):
cars, hikers, balloons, weather stations and digipeaters send position,
course, altitude and weather. Dire Wolf already decodes it on the box;
this turns its log into a station table and a map.

**Analysis.** The packets go through the APRS parser the dashboard's map
uses too (`sdrdsp/aprsparse.py`). Every position format is decoded: plain
(`4630.00N/00700.00E`, with position ambiguity read as the middle of the
box and `!DAO!` extra precision), compressed (base-91, with course and
speed, range or altitude), Mic-E (latitude hidden in the destination
callsign, with its message, altitude and ambiguity), objects and items
(killed ones too), raw GPS sentences and Maidenhead squares; third-party
packets are unwrapped. Weather reports give temperature, wind, gusts, rain,
humidity, pressure, luminosity and snow in metric units. Each station
records whether it was heard directly or through a digipeater (a `*` in
the path; APRS-IS hops such as `TCPIP*` or `qAR` do not count), how far it
is and how far it moved. Messages between stations are counted, not kept.
A recording can be turned into such a log without Dire Wolf with
`sdrdsp gadget aprs decode` ([gadgets](gadgets.md#aprs-packets)).
Dire Wolf writes control characters as text, such as `<0x1c>`, and Mic-E
positions are full of them; they are read back. Tested with made-up stations
sent and printed by the real Dire Wolf 1.7, not on the air.

**Use cases.** Which digipeaters cover the house; a live weather map from
the amateur weather stations around; balloon flights (altitude and
drift); the coverage of your own VHF antenna (how far direct packets come
from).

**Run it.**

```sh
python3 -m sdrdsp invent demo aprs
python3 -m sdrdsp invent run aprs /var/lib/sdrbox/aprs/packets.log --set home=46.5:7.0
python3 -m sdrdsp hub fetch aprs-is --set near=46.5:7.0 --set km=50 --set count=100  # listen-only
```

The dashboard's **WSPR and APRS** panel (Ham radio page) draws the stations around the
antenna (`sdrbox serve --aprs-log ... --radio-home lat:lon`).

**References.** [APRS Protocol Reference 1.0.1](http://www.aprs.org/doc/APRS101.PDF) · [Dire Wolf](https://github.com/wb2osz/direwolf) · [APRS-IS](https://www.aprs-is.net/)

<a id="inmarsat"></a>

## Inmarsat: geostationary wobble and safety broadcasts

**Idea.** Two experiments on the L-band (about 1.54 GHz) signals of the
Inmarsat satellite over Europe, with the Airspy or HackRF and a small
patch or helix antenna pointed at it.

1. A "geostationary" satellite is never quite still: a small inclination
   and eccentricity make it trace a figure of eight once per sidereal day
   (23 h 56 min). Its carrier's Doppler shift follows that sine. With the
   GPSDO locking the receiver, two days of carrier frequency give the
   wobble's line-of-sight speed and an inclination-equivalent angle.
2. The STD-C network broadcasts **EGC SafetyNET** bulletins:
   navigational warnings, weather and search-and-rescue alerts for ships
   (NAVAREA and METAREA). These are public safety broadcasts.

**Analysis.** The wobble fit is linear least squares at the sidereal
period plus its second harmonic (eccentricity) and a drift term; 48 hours
at one point a minute recover a 45 m/s line-of-sight amplitude to better
than 0.5 m/s in the simulation. The inclination is a lower bound because
only part of the motion is along the line of sight. For EGC, the module
reads a decoder's JSON lines (stdcdec or Scytale-C), **keeps only
`type: egc` records** and counts and drops everything else: private
ship-to-shore messages are never stored or shown, as Swiss and French law
require.

**Run it.**

```sh
python3 -m sdrdsp invent demo inmarsat
python3 -m sdrdsp invent run clocks carrier.sigmf-meta     # or any carrier tracker, as t,Hz CSV
python3 -m sdrdsp invent run inmarsat carrier.csv          # wobble from 2 days of t,Hz
python3 -m sdrdsp invent run inmarsat egc.jsonl            # SafetyNET bulletins only
```

**References.** [GMDSS (Wikipedia)](https://en.wikipedia.org/wiki/Global_Maritime_Distress_and_Safety_System) · [Inmarsat (Wikipedia)](https://en.wikipedia.org/wiki/Inmarsat)

<a id="coax-light"></a>

## Speed of light and coax velocity factor

**Idea.** A T connector on the receiver input, a noise source (or just
the antenna) on one arm, an open cable of length L on the other. The wave
reflected at the open end returns in antiphase whenever the stub is an odd
number of quarter wavelengths, and a sweep shows notches at
f_n = (2n - 1) · v / (4 L). Their spacing is the wave speed v.

```mermaid
flowchart LR
    ns["noise source<br/>(or antenna)"] --> t{"T"}
    t --> hk["HackRF<br/>hackrf_sweep 1-1000 MHz"]
    t --> stub["open stub, length L"]
    hk --> fit["notches at (2n-1) v / 4L<br/>-> v, velocity factor, c"]
```

**Analysis.** Minima at least 6 dB below their surroundings are the
notches; their median spacing gives the harmonic numbers, then a least
squares fit gives v. With a known velocity factor (0.66 for solid PE coax
such as RG-58, about 0.83 for foam) it measures c; with c known it
measures your cable, which is what you need to cut a phasing line or a
stub filter (for example a quarter-wave stub that notches FM broadcast in
front of the ADS-B receiver). The simulation of 1 m of RG-58 finds c to 0.1 %.

**Run it.**

```sh
python3 -m sdrdsp invent demo coax-light
hackrf_sweep -f 1:1000 -w 1000000 -N 20 > stub.csv
python3 -m sdrdsp invent run coax-light stub.csv --set length=1.00 --set vf=0.66
```

**References.** [Quarter-wave stub (Wikipedia)](https://en.wikipedia.org/wiki/Stub_(electronics)) · [Velocity factor (Wikipedia)](https://en.wikipedia.org/wiki/Velocity_factor)

<a id="crystal-tempco"></a>

## Quartz crystal warm-up and temperature coefficient

**Idea.** Every radio's frequency comes from a quartz crystal or a TCXO.
Quartz is piezoelectric and its resonance moves with temperature: an
AT-cut crystal follows a cubic with turnover points around room
temperature, a cheap crystal drifts tens of ppm, a TCXO a few tenths.
Log each radio's error against the GPSDO together with a temperature from
a cold start (a USB thermometer taped on, then a hair dryer).

**Analysis.** The warm-up curve is fitted with an exponential (time
constant, final error, time to settle within 0.1 ppm); error against
temperature with a cubic, giving the coefficient at 25 °C and the
turnover temperatures. The simulated AT-cut crystal (inflection at 28 °C)
gives back -0.032 ppm/°C and the 17 °C turnover. The numbers decide which
radio does TDOA and hydrogen-line work, and how long to wait after
switching on.

**Run it.**

```sh
python3 -m sdrdsp invent demo crystal-tempco
python3 -m sdrdsp invent run crystal-tempco warmup.csv     # t, ppm, °C
```

**References.** [Crystal oscillator temperature behaviour (Wikipedia)](https://en.wikipedia.org/wiki/Crystal_oscillator#Temperature_effects) · [Allan deviation (NIST)](https://tf.nist.gov/general/pdf/2220.pdf)

<a id="trunk-id"></a>

## PMR and trunked-radio signal identifier

**Idea.** Professional radio near an airport and a border is a zoo of
systems. Which one is on a channel can be told from the waveform alone,
without decoding a single word: each standard leaves a fingerprint in its
bandwidth, modulation, symbol rate and timing.

| System | Where you meet it | Fingerprint |
| --- | --- | --- |
| Analogue FM | PMR446, taxis, building sites, older services | voice spectrum, often a CTCSS sub-tone (67-254 Hz) |
| DMR (Tier II, III) | companies, airports, amateur repeaters | 4FSK at 4800 symbols/s, 30 ms time slots (bursts every 60 ms with one slot on) |
| P25 Phase 1 | rare in Europe | C4FM, 4800 symbols/s, continuous |
| NXDN48, dPMR | hire radios, dPMR446 | 4FSK at 2400 symbols/s, 6.25 kHz |
| TETRA | airports, public transport, French and other national networks | pi/4-DQPSK, 25 kHz, envelope not constant, 18 000 symbols/s, 14.17 ms slots |
| TETRAPOL | Swiss Polycom, French police and gendarmerie | GMSK 8000 bit/s, 10 or 12.5 kHz |
| MPT1327 | old trunked systems' control channels | FFSK data, 1200 baud, tones 1200 and 1800 Hz |

```mermaid
flowchart TD
    iq["IQ around one channel"] --> p{"power has a line<br/>at 18 000 Hz?"}
    p -->|yes| tetra["TETRA"]
    p -->|no| sq{"square steady when seen<br/>8000 times a second?"}
    sq -->|yes| tp["TETRAPOL"]
    sq -->|no| fm["FM demodulator"]
    fm --> ffsk{"1200/1800 Hz tones?"}
    ffsk -->|yes| mpt["MPT1327 / FFSK"]
    ffsk -->|no| sr["symbol rate line<br/>2400 · 4800"]
    sr -->|"4800, 4 levels"| burst{"60 ms bursts?"}
    burst -->|yes| dmr["DMR"]
    burst -->|no| p25["P25 (or a DMR repeater, both slots)"]
    sr -->|"2400"| nx["NXDN / dPMR"]
    sr -->|"none"| noisy{"steady envelope,<br/>or a CTCSS tone?"}
    noisy -->|yes| ana["analogue FM + CTCSS,<br/>or a carrier alone"]
    noisy -->|no| unclear["unclear"]
```

**Analysis.** Each system is asked for its own clock. The power of a TETRA
signal has a spectral line at its symbol rate of 18 000 Hz. A TETRAPOL signal turns by a
quarter with each bit, so its square, seen 8000 times a second at the right moment, is a
steady tone, and between the bits it is not. Both show on made-up signals
that are only 5 dB (TETRA) or 8 dB (TETRAPOL, in 8 kHz) stronger than the noise. After an
FM demodulator, the size of the derivative shows a line at the symbol rate of
the 4FSK systems, whose levels at the symbol centres cluster in 4 groups; the
power envelope shows DMR's 60 ms burst rhythm. MPT1327's FFSK puts its energy
on two audio tones and passes the same test at 1200 bit/s, and an analogue channel's CTCSS tone is read to the
nearest standard value. An idle digital channel repeats itself, which gives lines at
every multiple of how often it does. So a line counts only if it stands above those beside
it, and a CTCSS tone only if it is alone.
The demo simulates all seven kinds at 20 dB SNR and names each correctly. The tests
go down to -5 dB in 25 kHz: a channel is named right or called `unclear`, and so is noise.
A continuous DMR repeater and P25 look alike here: `dmr` tells them apart. Mobitex sends
at the same rate as TETRAPOL and would get its name.
On 2026-12-27 it named 38 of 45 real TETRAPOL carriers right with an RTL-SDR and called the 7
others, all weak, `unclear`. The other systems have only been tried on made-up signals.

**Use cases.** Map who uses what around the house ("that 460 MHz channel
is a DMR repeater, that one a TETRA base"), find the right decoder before
spending an evening with the wrong one, and feed `trunk-stats` once a
trunked system is found. A label, the measurements and a confidence are
all that is kept; the same code works on encrypted systems because it
never looks inside.

**Run it.**

```sh
python3 -m sdrdsp invent demo trunk-id
python3 -m sdrdsp record rtlsdr 460.5M --rate 240k --seconds 5 --out /srv/sdr/ch1
python3 -m sdrdsp invent run trunk-id /srv/sdr/ch1.sigmf-meta --set offset=12500 --set bw=25000
```

**References.** [ETSI TS 102 361 (DMR air interface)](https://www.etsi.org/deliver/etsi_ts/102300_102399/10236101/) · [ETSI EN 300 392 (TETRA)](https://www.etsi.org/technologies/tetra) · [Signal Identification Wiki](https://www.sigidwiki.com/)

<a id="sync-id"></a>

## Digital-voice mode by its frame sync pattern

**Idea.** Where [`trunk-id`](#trunk-id) names the modulation family from the
waveform, this one goes one step further and names the mode from its **frame
sync word**: the short, fixed symbol pattern every frame of a digital-voice
protocol starts with. P25, NXDN, dPMR, D-STAR, System Fusion (YSF) and M17 all
live in the 4FSK/C4FM family that `trunk-id` lumps together, and DMR too; the
sync word tells them apart.

| Mode | Symbol rate | Sync word (spec) | Comes back after |
| --- | --- | --- | --- |
| P25 Phase 1 | 4800 | `0x5575F5FF77FF` (48 bits) | 864 symbols (180 ms), control channel 360 (75 ms) |
| DMR | 4800 | base/mobile, voice/data sync words (48 bits) | voice 1728 symbols (360 ms), data 288 or 144 |
| NXDN | 4800 or 2400 | frame sync word `0xCDF5D` (20 bits) | 192 symbols (40 or 80 ms) |
| dPMR | 2400 | FS1/FS2/FS4 (ETSI TS 102 490) | 384 symbols (160 ms) |
| YSF | 4800 | `0xD471C9634D` (40 bits) | 480 symbols (100 ms) |
| M17 | 4800 | LSF `0x55F7`, stream `0xFF5D`, packet `0x75FF`, BERT `0xDF55` | 192 symbols (40 ms) |
| D-STAR | 4800 (GMSK) | voice/data frame sync (2-level) | 2016 symbols (420 ms) |

**Analysis.** The channel is filtered to 20 kHz, decimated to a few samples per
symbol and FM-demodulated. Each mode's known sync word, turned into its 4FSK symbol
sequence with the C4FM dibit mapping (`01`→+3, `00`→+1, `10`→-1, `11`→-3), or into a
two-level pattern for D-STAR's GMSK, is slid over the stream as a matched filter. The
normalised correlation is taken in both polarities (FM can invert).

A real frame sync does two things that a chance match does not: it correlates strongly
*and* it comes back at the distance in the table. So a grid with that distance is laid
over the matches. It starts at one of the six strongest, not at the first sample: a
recording never begins exactly on a sync word, and the header or the end of a DMR call
can be the strongest match and stand beside the grid. Each step takes the best match in
a small window and goes on from there, so a clock that runs a little fast or slow does
no harm. The score is the lower part (40th percentile) of the grid. It stays high for a
sync that stands in almost every frame and collapses for a chance match. At least three
syncs must fit in, so give a recording 1.5 seconds or more.

A long word (20 to 24 symbols) may also come back at any other distance up to 400
symbols. The short ones (M17 with 8, NXDN with 10 and FS2 of dPMR with 12) may not: they
line up with other signals by chance. A real TETRA channel, whose time slot takes 14 ms,
was called M17 before that rule. The best match names the mode when it leads clearly. If
none does, the channel gets no name.

On made-up signals with these frame lengths, 139 of 140 got the right name, down to
about 20 dB over the noise in a channel of 12.5 kHz. So did all 144 channels of the
[DMR monitor's](#dmr) own generator, calls included, from 13 dB on and at twelve sample
rates. Noise, analogue FM, other 4FSK and GMSK signals and TETRA never got a name (0 of
120). Only the sync word is read, a fixed and public preamble, never the voice or data,
so it works the same on encrypted traffic and keeps only a label, a confidence and the
scores.

**Calls with pauses.** A quiet gap of at least 400 ms can hide the repeating
pattern. On recordings of at least a second, the classifier compares power in
20 ms blocks after filtering. It looks for activity at least 6 dB above the
quiet floor (10th percentile) and within 20 dB of the busy level (98th
percentile). Gaps up to 80 ms between time slots stay inside a call. With
a clear break it checks the four longest active intervals lasting at least
half a second, up to three seconds each. Each interval has its own frame grid.
Without a clear break or a usable interval it checks the whole input.

For separate intervals the result includes `active_windows`. Only a high
confidence match at a published frame spacing counts. If the matches agree,
`matching_windows` counts them and the scores describe the strongest one.
If different modes qualify, the recording stays unnamed. In that case the
scores show only the first interval. Short calls, fading and automatic gain
can still hide activity. The input defaults to two million samples. Use
`--set samples=4000000` for the maximum, about 42 seconds at 96 kS/s.

Tests with simulated gaps identified DMR, P25, D-STAR and YSF bursts. Separately,
recordings from the air identified two DMR control channels and a busy DMR
data channel. Two TETRA channels and an empty channel stayed unnamed.
The original data recording with pauses, a DMR voice call and the other
six modes still need field checks ([#495](https://github.com/fantuznet/SDR-revival/issues/495)).

**Use cases.** Tell real signals of the same modulation apart once `trunk-id`
says "4FSK at 4800": is that channel P25, DMR, YSF or M17? Point an operator at
the right decoder, and label a channel on the map without decoding it.

**Run it.**

```sh
python3 -m sdrdsp invent demo sync-id
python3 -m sdrdsp invent run sync-id /srv/sdr/ch1.sigmf-meta
```

**References.** [op25 frame_sync_magics.h (sync constants)](https://github.com/boatbod/op25/blob/master/op25/gr-op25_repeater/lib/frame_sync_magics.h) · [DSDcc dsd_sync.cpp (sync symbol patterns)](https://github.com/f4exb/dsdcc) · [M17 specification (sync bursts, dibit mapping)](https://m17-protocol-specification.readthedocs.io/) · [Signal Identification Wiki](https://www.sigidwiki.com/)

<a id="tetra"></a>

## TETRA network monitor: networks, cells, load and encryption flags

`trunk-id` says "that channel is TETRA". This one reads what every TETRA
base station broadcasts in the clear so that terminals can find it, for
every TETRA carrier in a wideband block: the network (country and network
code, colour code), the cell (main carrier, uplink, location area, the
services and the security class it offers), the neighbour cells it
announces, how many slots carry traffic and how much of the signalling is
flagged encrypted. The full decoder and its limits are in [tetra.md](tetra.md);
this is the same code as an experiment that a radio can run live.

```mermaid
flowchart LR
    rec["wideband block<br/>2-20 MS/s"] --> scan["raster channels<br/>above the noise"]
    scan --> sync["sync burst: BSCH<br/>MCC, MNC, colour code"]
    sync --> desc["descramble with<br/>the network identity"]
    desc --> si["SYSINFO: carrier,<br/>LA, services, security"]
    desc --> near["network broadcast:<br/>neighbour cells"]
    desc --> aach["slot use:<br/>control or traffic"]
    desc --> enc["PDU headers:<br/>clear or encrypted"]
```

It never decodes voice or messages, never reads who is talking (addresses
are skipped) and contains no decryption. In Switzerland and France the
380-400 MHz public-safety networks are TETRAPOL (Polycom, INPT), not TETRA:
`trunk-id` names the waveform, and the box has [a reader](tetrapol.md) for what their
cells announce.

```sh
python3 -m sdrdsp invent demo tetra
python3 -m sdrdsp record hackrf 420M --rate 10M --seconds 4 --out /srv/sdr/tetra
python3 -m sdrdsp invent run tetra /srv/sdr/tetra.sigmf-meta
python3 -m sdrdsp invent live tetra hackrf --freq 420M     # one scan per 2.5 s block
```

With two radios or more, the box can divide a network between them, DMR, TETRA
and TETRAPOL together: [network-watch.md](network-watch.md).

**References.** [ETSI EN 300 392-2 (TETRA air interface)](https://www.etsi.org/technologies/tetra) · [osmo-tetra (reference decoder used in CI)](https://osmocom.org/projects/tetra/wiki)

<a id="dmr"></a>

## DMR network monitor: repeaters, slot use and encryption flags

`trunk-id` says "that channel is DMR". This one reads what the channel
says about itself, for every DMR signal in a wideband block: colour code,
Tier III network and site, the neighbour sites a control channel announces,
equipment maker or vendor trunking system, whether each of the two time
slots carried voice, data or nothing, and whether calls were flagged as
encrypted. The full decoder and its limits are in [dmr.md](dmr.md); this
is the same code as an experiment that a radio can run live.

```mermaid
flowchart LR
    rec["wideband block<br/>2-20 MS/s"] --> scan["narrow signals<br/>above the noise"]
    scan --> sync["sync words on a<br/>30 ms grid"]
    sync --> st["slot types:<br/>colour code, use"]
    sync --> ctl["control blocks:<br/>network, sites, maker"]
    sync --> lc["call headers:<br/>encryption flag only"]
```

It never decodes voice or messages, drops the radio and talkgroup numbers
and contains no decryption. Many repeaters transmit only while somebody
talks, so one quiet block says little. Let it run: the dashboard's
[DMR networks panel](dmr.md#dashboard) collects the channels heard over
hours or days.

```sh
python3 -m sdrdsp invent demo dmr
python3 -m sdrdsp record rtlsdr 438.8M --rate 2.4M --seconds 4 --out /srv/sdr/dmr
python3 -m sdrdsp invent run dmr /srv/sdr/dmr.sigmf-meta
python3 -m sdrdsp invent live dmr rtlsdr --freq 438.8M     # one scan per 2.5 s block
```

**References.** [ETSI TS 102 361 (DMR air interface)](https://www.etsi.org/deliver/etsi_ts/102300_102399/10236101/) · [DSDcc (reference decoder used in CI)](https://github.com/f4exb/dsdcc)

<a id="radiosonde"></a>

## Weather balloons: position, height, wind and temperature

**Idea.** Weather services launch a radiosonde under a balloon, most of them
twice a day about an hour before 00 and 12 UTC. It rises for about two hours
to 30 km, bursts, and comes down on a parachute. All the way it sends its
position, height and temperature once a second on 400-406 MHz, for anyone to
receive. A balloon at 20 km is above the horizon for 500 km around, so one
antenna hears several stations. People follow them and collect the sonde
where it lands.

**Signal.** Four families of sondes are read, each with its own frame:

| Sonde | On the air | Protection | Calibration |
| --- | --- | --- | --- |
| Vaisala RS41 | 4800 bit/s GFSK, 320 bytes a second | two interleaved Reed-Solomon words repair up to 12 broken bytes each, and every block has a CRC-16 | sent 16 bytes at a time: a full set takes 51 seconds |
| Graw DFM-06, DFM-09, DFM-17 and PS-15 | 2500 bit/s Manchester-coded, a frame every 0.224 s | Hamming code, one wrong bit in each 8 | sent in turn with the measurements |
| Meteomodem M10 | 9600 bit/s Manchester-coded | a checksum, no repair | none needed: a thermistor |
| Meteomodem M20 | 9600 bit/s Manchester-coded | a checksum, no repair | none needed: a thermistor |

```mermaid
flowchart LR
    rec["band slice<br/>400-406 MHz"] --> scan["narrow signals<br/>above the noise"]
    scan --> fsk["bits of each make,<br/>frame header"]
    fsk --> rs["repair and<br/>checksums"]
    rs --> gps["GPS:<br/>position, speed"]
    rs --> cal["measurements,<br/>calibration"]
    gps --> wind["height, climb,<br/>wind"]
    cal --> temp["temperature,<br/>humidity, pressure"]
    wind & temp --> map["map, Tracks,<br/>message log"]
    wind --> land["expected<br/>landing"]
```

**What it reads.** Every sonde in the slice at once: serial number, model,
position, height, climb, the wind (the balloon drifts with the air, so its
speed over the ground is the wind at that height) and the temperature. The
RS41 adds the number of satellites, the battery voltage, the humidity, and the
pressure when it carries that sensor. The M20 adds the pressure and the newer
DFM the battery voltage. A live watch keeps the calibration, and the halves of
a DFM's serial number, from block to block. A DFM is listed without a name
until its serial number is complete, which takes up to 15 seconds. A live
watch also counts the frames it read and those that were sent meanwhile, which the
[3D reception map](reception-3d.md#weather-balloons) uses to judge the antenna. Each
position goes to the [Map](traffic-map.md) and to [Tracks](tracks.md) like any
other decode.

**Where it lands.** The map shows the expected landing: a dashed line, a cross
and a circle. The way down goes through the winds that the balloon itself
measured on the way up, or the last ones where it has none. A climbing balloon
is taken to burst at 30 km, give or take 4 km. The parachute falls at 5 m/s
near the ground, give or take 1.5 m/s, and faster in thin air; once the sonde
falls, its own speed replaces the guess. The circle holds the landings of all these
guesses. It is wide before the burst and shrinks on the way down. The height
of the ground is not looked up: the forecast ends at the height where the box
first heard the balloon if that was below 1500 m, and else at sea level. In the
mountains the sonde comes down earlier than shown.

MeteoSwiss [flies the RS41](https://opendatadocs.meteoswiss.ch/b-data-atmosphere/b1-radio-sounding)
from Payerne since 2018 and launches at 11:00 and 23:00 UTC.

**Limits.** Humidity is not computed for the DFM, M10 and M20, nor pressure
for the DFM and M10. Other makes (iMet, LMS6, MRZ, MTS01) are not read. The
military RS41-SGM encrypts its position and measurements: it is listed by
serial number as encrypted, and nothing here tries to open it.

**Evidence.** CI reads published recordings of real balloons:

- three RS41 [from rs1729/RS](https://github.com/rs1729/RS): every frame of two
  RS41-SG (60 and 120 frames), and 41 frames of an encrypted RS41-SGM that
  match another decoder's published bytes;
- two DFM-06 in one recording from the same place, at the positions the
  reference decoder gives;
- a DFM-09, an M10 and an M20 [from airframes.io](https://github.com/airframesio/xng/releases/tag/bench-fixtures-v1).
  The M10 was recorded without a GPS fix, so its position is only checked on
  made-up signals.

The RS41 humidity is within 1.5 % relative humidity of eight published values
of [another decoder](https://github.com/SondeFox/libsonde). The landing
forecast is checked on made-up flights only. Nothing was tried on the box's own
antennas yet.

```sh
python3 -m sdrdsp invent demo radiosonde
python3 -m sdrdsp invent live radiosonde airspy --freq 403M -v
python3 -m sdrdsp record rtlsdr 403M --rate 2.4M --seconds 60 --out /srv/sdr/balloons
python3 -m sdrdsp invent run radiosonde /srv/sdr/balloons.sigmf-meta
```

`sdrdsp hub fetch sondehub` tells which balloons are in the air now, to compare.

**References.** [RS41 frame format (bazjo)](https://github.com/bazjo/RS41_Decoding) · [CUSF landing predictor](https://github.com/jonsowman/cusf-standalone-predictor) · [rs1729/RS (radiosonde decoders)](https://github.com/rs1729/RS) · [SondeHub (balloons in the air now)](https://sondehub.org/)

<a id="fm-stations"></a>

## FM station finder: names, countries and distant reception

**Idea.** Every FM station sends its name and a code beside its sound (RDS).
Reading all of them in a slice of the band names what is on the air here. On
some days the list grows: a layer of warm air bends FM over the horizon, or in
summer the ionosphere throws it 1,000 to 2,000 km. The code tells which
station and country it is, so the finder can say that the band is open.

**Signal.** RDS is 1187.5 bit/s on a faint 57 kHz subcarrier beside the sound.
The carrier's frequency is measured once by squaring; it also gives the bit
clock, because the standard ties both to one oscillator. So the decoder needs
no loops that take time to lock, and a second of signal is enough for the code.

**How far.** With the station's position set, the distance comes from:

| Known | Distance shown |
| --- | --- |
| The transmitter is in a [register](rf-map.md#official-registers) of the RF map (Switzerland, Austria, United Kingdom, Italy, United States, Canada, Australia) or in [your own list](rf-map.md#your-own-list) there, by its code, name or channel | kilometres and direction to that transmitter |
| Only the country is known from the code | "at least" the distance to the nearest point of that country, less 20 km because the outlines are coarse. Its islands count: the Canary Islands, the Azores, Madeira, Hawaii and the French overseas parts |
| Nothing | no distance |

A station is *distant* from 250 km on (`--set far=`). The first digit of the
code is shared by several countries. Stations that also send the extended code
name theirs exactly; for the others the finder takes the nearest candidate, so
it calls a station distant only if every candidate is. Candidates are the
countries whose codes this part of the world uses, and those within 2,200 km,
the reach of one reflection in the ionosphere. Without a position they are the
countries of Europe and around it.

Germany, Spain and France have no register that names stations. Write the
transmitters that you know into [your own list](rf-map.md#your-own-list).

In the United States, Canada and Mexico, codes and programme
types are read by the North American rules (NRSC-4): there the first digit
names the country, and the code of an American or a Canadian station follows
from its call sign.

**The band.** The country [whose frequencies
count](regions.md#whose-frequencies-count) tells which band to search.
`--set country=JP` says it by hand.

| Where | FM band | Source |
| --- | --- | --- |
| Japan | 76 to 99 MHz (to 95 MHz until May 2025) | [Ministry of Internal Affairs and Communications](https://www.soumu.go.jp/menu_seisaku/ictseisaku/housou_suishin/fm-seibi.html) |
| Brazil | 76 to 108 MHz | [Anatel, Resolução 721/2020](https://informacoes.anatel.gov.br/legislacao/resolucoes/2020/1383-) |
| Other countries of Asia and the Pacific (ITU Region 3) | 87 to 108 MHz | [ITU](https://www.itu.int/en/ITU-R/terrestrial/broadcast/Pages/bands.aspx) |
| Everywhere else | 87.5 to 108 MHz | the same |

sdrbox takes the same bands for its FM profiles, the antenna survey and the band
names ([regions.md](regions.md#the-band-plan-itu-regions-1-2-and-3)).

A country can allow less than its region has. Stations that send no RDS are
listed with their frequency and level only.

**Limits.** One radio sees one slice of the band (2.4 MHz by default); the
band is 20.5 MHz wide in Europe. A weak station 200 kHz beside one that is 30 dB
stronger is missed. In a very full slice the analysis can take as long as the
block itself on a small computer, and then blocks are skipped. Traffic
announcements, radio text and alternative frequencies are not read.

**Evidence.** CI reads a [published recording](https://github.com/windytan/redsea)
of a real station (code 6201, YLE YKSI) without an error. Names, countries,
distances, the bands of Japan and Brazil, your own list and the edge of the
slice are tested on made-up bands. Canadian codes were compared with eleven
that listeners noted off the air. On the box's
own antennas a HackRF One and an Airspy R2 read three station names on six
frequencies; none was matched to a transmitter, so the distances are not
checked on real signals.

```sh
python3 -m sdrdsp invent demo fm-stations
python3 -m sdrdsp invent live fm-stations rtlsdr --freq 98M --set home=46.5:7.0 -v
python3 -m sdrdsp invent live fm-stations rtlsdr --freq 82M --set country=JP -v
python3 -m sdrdsp invent run fm-stations /srv/sdr/fm.sigmf-meta --set far=400
```

The dashboard's [FM stations panel](dashboard.md#fm-stations-panel) collects
the stations of hours or days, distant ones first. A recording that lost samples
says so in its metadata, and the result then carries the same `overflows` and
`lost_s`. They are those of the whole file, of which at most 10 seconds are read.

**References.** [RDS, IEC 62106 (Radio Data System)](https://en.wikipedia.org/wiki/Radio_Data_System) · [redsea (RDS decoder)](https://github.com/windytan/redsea) · [FMLIST (stations and distant reception)](https://www.fmlist.org/)

<a id="known-senders"></a>

## Known senders: beacons, VOR, DAB+ transmitters, time signals, satellites

**Idea.** Some senders are on day and night, and everybody may know where they stand: the VOR of
an airport, a DAB+ transmitter, the beacon of a radio club, the clock signal from Mainflingen,
a satellite above the equator. Each of them is a free test signal for an antenna. What is
heard says how far the antenna reaches on that band, and what is missing says where it
is deaf.

**The frequency chooses the kind**, and with it how wide and how long one look is:

| Kind | `--freq` | One look | How a sender is told |
| --- | --- | --- | --- |
| VOR and ILS | 108 to 118 MHz | 10 s of 2.4 MHz | by its tones, its name in Morse, and the direction it sends us |
| DAB+ transmitters | the middle of a block, 174 to 240 MHz | 2 s | by its own code in the null symbol (TII), one for each transmitter of a network that shares the frequency |
| Amateur beacons | 28.2 to 28.33, 50.0 to 50.52, 70.0 to 70.1, 144.25 to 144.5, 432.25 to 432.55, 1296 to 1297.1 MHz | a minute of 250 kHz | by its call in Morse, and its place from the locator it sends |
| Amateur FM repeaters | 144.5 to 148 and 430 to 450 MHz | 2.5 s of 2.4 MHz | by its CTCSS tone and frequency; nobody's speech is decoded or kept |
| Short-wave beacons (NCDXF) | 14.1, 18.11, 21.15, 24.93 and 28.2 MHz | the three minutes of a round | by the clock and its call; the four dashes say how much weaker than 100 W it is still heard |
| Time senders | 77.5 kHz (DCF77), 60 kHz (MSF, WWVB, JJY), 40 kHz (JJY), 162 kHz (ALS162) | a minute | by the shape of its seconds |
| Orbcomm | 137.5 MHz | 20 s | by its symbol rate; which satellite, by the Doppler shift |
| Iridium | 1626.27 MHz | 20 s | by the bursts that every satellite sends to everybody |
| Inmarsat | 1537.1, 1537.7 and 1541.45 MHz | 6 s | by the symbol rate of the channel that all ships listen to |

In sdrbox every look goes into the 3D reception map: [**Fixed senders**](reception-3d.md#senders-that-never-move)
for what stands on the ground, and [**Every band**](reception-3d.md#every-band) for all of it. The
antenna survey can [take turns](antenna-survey.md#every-source-in-turn) with them.

**What it needs.** The clock of the computer must be right within a second for the short-wave
beacons and the satellites. The receiver's clock may be up to 7 ppm off for the
short-wave beacons, 5 ppm for Iridium and 30 ppm for Orbcomm. Iridium, Inmarsat,
short wave and long wave each need an antenna for their band.

**Limits.** The carrier of an Orbcomm or Iridium satellite is measured, and nothing it
carries is read. A beacon that sends its call in a digital mode only is not read. Of two
beacons within 150 Hz of each other the weaker one can stay unread. DAB+ transmitters on one block whose
codes have the same sub part cannot be told apart and stay unnamed.

**Evidence.** Every reader finds made-up signals made after the published rules, and finds nothing
in noise, in a plain carrier and in the signal of a neighbour. No reader has seen a real signal
yet: [#577](https://github.com/fantuznet/SDR-revival/issues/577) has the list of what to try.

```sh
python3 -m sdrdsp invent demo known-senders
python3 -m sdrdsp invent live known-senders rtlsdr --freq 113M -v      # VOR and ILS
python3 -m sdrdsp invent live known-senders rtlsdr --freq 227.36M -v   # DAB+ block 12C
python3 -m sdrdsp invent live known-senders rtlsdr --freq 144.45M -v   # beacons on 2 m
python3 -m sdrdsp invent live known-senders hackrf --freq 14.1M -v     # short-wave beacons
python3 -m sdrdsp invent run known-senders /srv/sdr/vor.sigmf-meta
```

The list of 3,651 VOR comes from [OurAirports](https://ourairports.com/data/), which gives its data to
the public domain.

**References.** [DAB, ETSI EN 300 401 (transmitter identification)](https://www.etsi.org/deliver/etsi_en/300400_300499/300401/) · [welle.io (DAB+ receiver that reads TII)](https://github.com/AlbrechtL/welle.io) · [NCDXF/IARU beacons](https://www.ncdxf.org/beacon/) · [BIPM, time signals](https://www.bipm.org/en/time-ftp/annual-reports) · [OurAirports (places of the VOR)](https://ourairports.com/data/) · [ORBCOMM-receiver](https://github.com/fbieberly/ORBCOMM-receiver) · [gr-iridium](https://github.com/muccc/gr-iridium)

<a id="gps-watch"></a>

## GPS interference watch: jamming seen through the aircraft overhead

**Idea.** Each aircraft with ADS-B reports how good its own GPS position is.
Where GPS is jammed, that report collapses for every aircraft that flies
through. An aircraft at cruising height is heard 400 km away, so a roof
antenna shows interference far beyond its own country. The public map
[gpsjam.org](https://gpsjam.org/faq/) does this for the world, one day at a
time. This does it with your own receiver, for the last hours.

**Analysis.** Two numbers count: the accuracy category NACp and the integrity
category NIC. The [ADS-B rules](https://www.law.cornell.edu/cfr/text/14/91.227)
ask for an accuracy better than 0.05 nautical miles (NACp 8) and an integrity
better than 0.2 (NIC 7). Below either, a report is *poor*. Aircraft are counted
in areas of 50 km (`--set cell=`) and by hour, with gpsjam.org's formula:
100 × (poor - 1) / all, at least 2 % is *some* and more than 10 % *high*.

```mermaid
flowchart LR
    ac["aircraft.json:<br/>NACp, NIC, position"] --> keep["airborne, own position,<br/>ADS-B version 1 or 2"]
    keep --> cells["count per 50 km area<br/>and per hour"]
    cells --> old{"good at another<br/>time or place?"}
    old -- "yes, two or more" --> jam["interference likely"]
    old -- "no" --> eq["old equipment possible"]
```

A poor report alone proves little, since some aircraft never report better. So
the watch calls interference *likely* only where at least two aircraft lost an
accuracy that they had at another time, or where more than half of at least
five aircraft report poorly. Aircraft whose position stops altogether count
too: readsb marks them, and says where they were last good. Positions that
jump farther than an aircraft can fly are counted as a hint of a false GPS
signal.

**Limits.** It shows where aircraft are affected, not where the jammer is: a
transmitter on the ground reaches high aircraft hundreds of kilometres around.
Interference on the ground nearby can stay unseen. Aircraft with ADS-B version
0 send no accuracy and are left out. Hard turns can hide the antenna of a
military trainer and look the same. Checked on made-up traffic with a made-up
jammer only, so far.

**Run it.** The dashboard does it by itself from the stored aircraft: see the
[GPS interference panel](dashboard.md#gps-interference-panel). By hand:

```sh
python3 -m sdrdsp invent demo gps-watch
python3 -m sdrdsp invent run gps-watch /srv/sdr/aircraft-snaps --set home=46.5:7.0
python3 -m sdrdsp invent live gps-watch json:/run/readsb/aircraft.json
```

The result counts aircraft and names none.

**References.** [GPSJAM: how the daily map is made](https://gpsjam.org/faq/) · [14 CFR 91.227: the accuracy ADS-B must report](https://www.law.cornell.edu/cfr/text/14/91.227) · [readsb aircraft.json fields](https://github.com/wiedehopf/readsb/blob/dev/README-json.md) · [Locating GNSS interference sources using ADS-B (NAVIGATION, 2025)](https://navi.ion.org/content/72/3/navi.716)

<a id="trunk-stats"></a>

## Trunked-radio traffic: talkgroups, Erlangs and blocking

**Idea.** A trunked system (DMR Tier III, P25, NXDN, MPT1327) shares a
few voice channels among many talkgroups, steered by a control channel
that announces every call: system, site, talkgroup, channel, flags.
Decoders such as trunk-recorder and SDRTrunk log that metadata. Without
listening to anyone, it tells how busy the system is, and whether it has
enough channels.

```mermaid
flowchart LR
    cc["control channel"] --> dec["trunk-recorder / SDRTrunk<br/>(audio recording off)"]
    dec --> log["call metadata JSON lines<br/>talkgroup · start · stop · flags"]
    log --> st["trunk-stats"]
    st --> out["talkgroup table · Erlangs per hour<br/>Erlang B blocking · channels needed"]
```

**Analysis.** Calls are grouped per talkgroup (count, airtime, mean
length, busiest hour) and summed per hour into offered traffic in Erlangs
(1 E = one channel busy all the time). With the number of voice channels
N, the Erlang B formula gives the probability that a new call finds all
channels busy, and the smallest N that keeps it under 2 %: queueing
theory on real radio traffic. The share of encrypted calls and the
emergency flags are counted; radio IDs are only counted through salted
hashes, never listed. The demo simulates three hours of Poisson traffic
on four channels (0.6 E) and recovers the offered traffic and a blocking
probability of about 0.3 %.

**Run it.**

```sh
python3 -m sdrdsp invent demo trunk-stats
python3 -m sdrdsp invent run trunk-stats calls.jsonl --set channels=4
```

The simple input form is one JSON object per line with `talkgroup`,
`start` and `stop` (unix seconds), optionally `system`, `encrypted`,
`emergency` and `source` (radio ID); trunk-recorder's call JSON (`start_time`,
`stop_time`, `srcList`) is read as is. Keep the decoder's audio recording
off: only the metadata is needed.

**References.** [trunk-recorder](https://github.com/robotastic/trunk-recorder) · [SDRTrunk](https://github.com/DSheirer/sdrtrunk) · [Erlang B formula (Wikipedia)](https://en.wikipedia.org/wiki/Erlang_(unit)#Erlang_B_formula)

<a id="pmr446"></a>

## PMR446 walkie-talkie channel census

**Idea.** PMR446 is the licence-free walkie-talkie band in Europe:
446.0-446.2 MHz, 500 mW. Analogue radios use 16 channels 12.5 kHz apart
(446.00625 MHz + 12.5 kHz per channel), digital ones dPMR446 (6.25 kHz)
or DMR446. Hunters, ski schools, building sites, events and families all
share them, so before a field day it pays to know which channels are
quiet. The Americas, Japan, Australia, New Zealand and China have other
handhelds on other frequencies: there `invent live pmr446`
[says so](#in-another-country) and does not start.

**Analysis.** An `rtl_power` or `hackrf_sweep` log over the band gives,
per channel, the share of sweeps with a carrier 10 dB over the floor, the
number of key-ups and the occupied width: about 11 kHz means analogue FM
or DMR446, about 5 kHz dPMR446 (or NXDN) on a 6.25 kHz sub-channel. The
three quietest channels are suggested. An FM-demodulated recording of one
channel gives the CTCSS code the group uses ("channel 8, code 10"),
numbered as on consumer radios. The demo puts an analogue group on
channel 1, a family on 8 and a dPMR user on 13, and finds all three with
the right kind and the CTCSS code.

**Run it.**

```sh
python3 -m sdrdsp invent demo pmr446
rtl_power -f 446.0M:446.2M:1k -i 1 -e 1h pmr.csv
python3 -m sdrdsp invent run pmr446 pmr.csv --set audio=channel8.wav
```

**References.** [PMR446 (Wikipedia)](https://en.wikipedia.org/wiki/PMR446) · [rtl_power (rtl-sdr)](https://osmocom.org/projects/rtl-sdr/wiki)

<a id="sidereal"></a>

## The sidereal day and the length of the year from drift scans

**Idea.** Point the hydrogen-line horn (or the satellite dish with its
LNB on a power logger) at a fixed spot and log the total power for a few
days. The Earth turns the sky through the beam. Radio sources transit
once per *sidereal* day, 23 h 56 min 4 s, so they come back about
3 min 56 s earlier every day; the Sun transits once per solar day and
comes back at the same clock time (give or take the equation of time).

```mermaid
flowchart LR
    log["total power, 3-4 days"] --> b["find bumps<br/>(running baseline)"]
    b --> m["pair each bump with the one a day later<br/>cross-correlate the shapes"]
    m -->|"about -236 s/day"| sky["sky sources<br/>-> sidereal day"]
    m -->|"about 0 s/day"| sun["the Sun"]
    sky --> yr["year = T_sid / (86400 - T_sid)"]
```

**Analysis.** Bumps are found over a 4-hour running baseline that follows
gain drift, each one is matched with the bump a day later, and the
daily shift is refined by cross-correlating the two shapes (which also
copes with a lopsided beam). Shifts near -236 s are sky sources, shifts
near zero the Sun. The mean sky shift gives the sidereal day, and because
a year holds exactly one more sidereal day than solar days, it also gives
the length of the year. The demo (four days, two sources and the Sun)
finds the sidereal day to a few seconds and the year to within a few days.

**Run it.**

```sh
python3 -m sdrdsp invent demo sidereal
python3 -m sdrdsp invent run sidereal drift.csv     # unix time, power
```

**References.** [Sidereal time (Wikipedia)](https://en.wikipedia.org/wiki/Sidereal_time) · [Equation of time (Wikipedia)](https://en.wikipedia.org/wiki/Equation_of_time)

<a id="refraction"></a>

## Atmospheric refraction: the k-factor from ADS-B range

**Idea.** The refractive index of air falls with height, so VHF and
microwave rays bend down and reach beyond the optical horizon.
Engineers fold this into an effective Earth radius k x 6371 km: k = 4/3
in the standard atmosphere, more under a temperature inversion, and past
about 4 the waves duct along the ground. Every aircraft on 1090 MHz is a
free probe: from height h it can be heard at most
d = sqrt(2 k R h) + sqrt(2 k R h_antenna) away.

**Analysis.** Positions are grouped by altitude above the antenna; the
furthest aircraft of each band traces the horizon, and a least-squares
fit of d against sqrt(h) gives k (sectors blocked by hills do not matter,
since only the furthest aircraft counts). Fitted per 6-hour block, the
same log shows the night-time inversion lifting k, and flags ducting days.
The demo simulates a standard day (k = 4/3) and an inversion night
(k = 2) with hills in one sector, and recovers both within 0.1.

**Run it.**

```sh
python3 -m sdrdsp invent demo refraction
python3 -m sdrdsp invent run refraction /srv/sdr/adsb/ --set home=46.5:7.0 --set alt=400 --set mast=10
```

`home`, `alt` (antenna ground height above sea level, m) and `mast`
(antenna height above ground, m) are your own and stay on the box.

**References.** [ITU-R P.453: radio refractive index](https://www.itu.int/rec/R-REC-P.453/en) · [Radio horizon (Wikipedia)](https://en.wikipedia.org/wiki/Radio_horizon)

## Wave 4: time of flight, the ionosphere, radio self-tests and fun

Eleven more, all built to run on an **Airspy R2 and a HackRF One** (the two
radios used for testing): every one has a demo frequency, a `record`
command for either radio, and the same input checks and plain-language
errors as the others (`sdrdsp invent show NAME`). Nothing in this wave
transmits; two self-tests say how to use the HackRF as a test source
through attenuators, behind the [TX guard](transmit.md#the-tx-guard-and-the-radio).

| Experiment | What it measures | Airspy R2 | HackRF One |
| --- | --- | --- | --- |
| `gps-tof` | GPS satellites, Doppler, sub-ms time of flight | yes, bias tee | yes, bias tee; `--set search=40000` without TCXO |
| `echo-tof` | echo delays of a DAB+ block, extra path in km; a cable's velocity factor | yes | yes |
| `moon-echo` | GRAVES radar echo off the Moon at its predicted Doppler, 2.5 s of flight | yes | yes |
| `faraday` | ionospheric electron content from polarisation fades of a cubesat | yes | yes |
| `johnson-noise` | noise figure from a resistor in ice and hot water | yes | yes (amp on) |
| `radio-check` | ppm, image rejection, phase noise, DC spike, spurs, clipping | yes | yes |
| `gain-linearity` | 1 dB compression and dynamic range per gain setting | yes | yes |
| `talk-o-meter` | how much an FM station talks | yes | yes |
| `sky-bingo` | a daily plane-spotting card from ADS-B | yes (readsb) | yes (readsb) |
| `band-music` | a band's activity as a melody (WAV) | yes (recording) | yes (recording or `hackrf_sweep`) |
| `fuzz` | crashes in the box's own parsers and experiments | no radio | no radio |

```sh
python3 -m sdrdsp invent live gps-tof airspy --setting biastee=true -v
python3 -m sdrdsp invent live echo-tof hackrf -v              # DAB+ 12C by default
python3 -m sdrdsp invent live talk-o-meter airspy --freq 98.0M -v
python3 -m sdrdsp invent run fuzz all --set cases=200         # the software's own health check
```

<a id="gps-tof"></a>

## GPS satellites and their signal's time of flight

**Idea.** Each GPS satellite sends a 1023-chip C/A code every millisecond
at 1575.42 MHz, 20 dB below the noise. Correlating a recording with each
satellite's code over a grid of Doppler shifts pulls it out. The peak's
position is the **code phase**: the part of the signal's time of flight
below one millisecond (the whole flight is 67 to 86 ms, one millisecond of
code is 299.79 km of range). Its frequency is the **Doppler**: the
satellite's speed towards you (up to about 800 m/s) plus your radio's own
clock error.

```mermaid
flowchart LR
    ant["active GPS antenna<br/>bias tee on"] --> rx["Airspy R2 / HackRF<br/>2 MS/s at 1575.42 MHz"]
    rx --> fft["FFT circular correlation<br/>32 codes x Doppler grid<br/>10 ms summed"]
    fft --> out["PRN · Doppler · code phase<br/>-> radial speed, range mod 300 km"]
```

**Analysis.** The codes come from the two 10-bit shift registers of the
GPS interface specification (checked against the published first chips).
Each Doppler is wiped off once and all 32 codes are correlated against the
same spectra; 10 ms are summed without phase, so a navigation bit flip
does no harm. A satellite counts when its peak stands 2.2 times above the
next one; parabolas through the peak refine the Doppler and the code
phase. The simulation hides four satellites at 46 dB-Hz (realistic for an
antenna with a clear sky) and finds all four, with their Dopplers to
300 Hz and code phases to a fraction of a chip, and no false ones.

**Use cases.** See which satellites are up without a GPS receiver; check
the antenna and its cable (C/N0 per satellite); measure the radio's clock
error (the Dopplers of many satellites average near zero); a first step
towards a home-made GPS fix; with the GNSS interference idea below, see
jamming as falling C/N0.

**Run it.**

```sh
python3 -m sdrdsp invent demo gps-tof
python3 -m sdrdsp record airspy 1575.42M --rate 2.5M --setting biastee=true --seconds 2
python3 -m sdrdsp invent run gps-tof <recording>.sigmf-meta -v
python3 -m sdrdsp invent run gps-tof hackrf-gps.sigmf-meta --set search=40000   # HackRF crystal
```

**References.** [GPS signals (Wikipedia)](https://en.wikipedia.org/wiki/GPS_signals) · [Gold code (Wikipedia)](https://en.wikipedia.org/wiki/Gold_code)

<a id="echo-tof"></a>

## Time of flight of broadcast echoes (and of a cable)

**Idea.** A DAB+ transmitter reaches you directly and, microseconds later,
by reflection off hills, mountains and buildings. Each echo is a delayed
copy, so the received spectrum ripples: |1 + a·e^(−j2πfτ)|² repeats every
1/τ in frequency. The Fourier transform of the flattened spectrum is a
delay profile with a peak at every echo delay τ; the echo travelled c·τ
further than the direct wave. A 1.5 MHz DAB+ block resolves 0.65 µs, about
200 m of extra path.

```mermaid
flowchart LR
    tx["DAB+ transmitter"] -->|direct| rx["Airspy / HackRF"]
    tx -->|"+ c·τ"| m["mountain"] --> rx
    rx --> psd["averaged spectrum<br/>flattened"]
    psd --> prof["FFT -> delay profile<br/>peaks at τ"]
    prof --> km["extra path c·τ (km)"]
```

**Analysis.** The averaged spectrum (500 Hz bins) is divided by a smooth
curve through the band (the transmitter's and the radio's filters), the
ripple left over is windowed and transformed. Peaks closer than 4
resolution cells to zero are skipped (they blur into the band shape), as
are the ghosts a power spectrum always has at differences and doubles of
real delays, and the cyclic-prefix peak of OFDM (1 ms for DAB, 224-896 µs
for DVB-T, `--set ofdm=dvbt`). The simulation puts echoes at 12.3 µs
(a = 0.3) and 41.7 µs (a = 0.15) and gets both to 0.05 µs and their
strengths to a few percent.

**A cable instead of a mountain.** Split one signal (noise source or a
strong broadcast) into two cables of different length and join them again
in front of the radio: the longer one is an echo. `--set length=<extra m>`
gives the wave speed and velocity factor, `--set vf=0.66` then gives c.
With a reflector at a known extra distance, `--set path=<m>` gives c
directly. The counterpart of [coax-light](#coax-light), in the time domain.

**Run it.**

```sh
python3 -m sdrdsp invent demo echo-tof
python3 -m sdrdsp record airspy 227.36M --rate 2.5M --seconds 2
python3 -m sdrdsp invent run echo-tof <recording>.sigmf-meta -v
python3 -m sdrdsp invent run echo-tof cable.sigmf-meta --set length=10 --set vf=0.66
```

**References.** [Multipath propagation (Wikipedia)](https://en.wikipedia.org/wiki/Multipath_propagation) · [Power cepstrum (Wikipedia)](https://en.wikipedia.org/wiki/Cepstrum)

<a id="moon-echo"></a>

## Moon echo of the GRAVES radar, found by its predicted Doppler

**Idea.** GRAVES, the French space surveillance radar near Dijon, lights
the southern sky at 143.050 MHz. When the Moon is in its beam, a little of
that comes back to Europe after about 770 000 km: a **time of flight of
2.5 s**. The echo is far too weak to see, but its frequency is known in
advance: the path |Moon − GRAVES| + |Moon − you| changes as the Earth turns
and the Moon moves, so the echo is shifted by
f_d = −(f/c)·d(path)/dt, which swings by hundreds of hertz over a day.

```mermaid
flowchart LR
    g["GRAVES 143.050 MHz"] -->|"~385 000 km"| moon(("Moon"))
    moon -->|"~385 000 km"| you["2 m Yagi + Airspy / HackRF<br/>143.049 MHz"]
    eph["lunar theory<br/>Moon position each second"] --> dop["bistatic Doppler<br/>prediction"]
    you --> stack["remove the prediction<br/>stack 1 s spectra"]
    dop --> stack
    stack --> line["a line at the predicted spot<br/>= the Moon"]
```

**Analysis.** A low-precision lunar theory (the main periodic terms of
longitude, latitude and distance) gives the Moon's position to a fraction
of a degree and a few kilometres; it reproduces the textbook example
(Meeus, 12 April 1992) to 0.006° and 20 km. The Earth-fixed positions of
GRAVES and of the receiver turn that into a path length every second, and
the Doppler is its slope. The recording is multiplied by the inverse of
the predicted Doppler (so the echo stands still at the GRAVES offset),
1 s spectra are averaged, and a peak within 30 Hz of the expected spot
with 6 dB over its surroundings counts. The output also says whether the
Moon was above both horizons and in GRAVES' southern beam at all. The
simulation buries an echo 18 dB under the noise next to a strong steady
decoy (a direct path or a spur, which does not follow the Moon) and finds
the echo within 1.5 Hz.

**Use cases.** A real Earth-Moon-Earth detection without a transmitter;
the time of flight to the Moon and back; checking the radio's frequency
accuracy against a celestial clock; a long night project for the meteor
set-up.

**Run it.**

```sh
python3 -m sdrdsp invent demo moon-echo
python3 -m sdrdsp record airspy 143.049M --rate 2.5M --channel 8k --seconds 600
python3 -m sdrdsp invent run moon-echo <recording>.sigmf-meta --set home=46.5:7.0
```

The recording's own start time (`core:datetime`) is used; `--set t0=<unix>`
overrides it.

**References.** [GRAVES (Wikipedia)](https://en.wikipedia.org/wiki/Graves_(system)) · [Earth-Moon-Earth communication (Wikipedia)](https://en.wikipedia.org/wiki/Earth%E2%80%93Moon%E2%80%93Earth_communication)

<a id="faraday"></a>

## Faraday rotation: ionospheric electron content from satellite fades

**Idea.** Many cubesats send their beacons from a simple linear antenna.
The ionosphere's free electrons in the Earth's magnetic field turn the
wave's plane of polarisation by Ω = 2.365·10⁴ · B∥ · TEC / f² (radians,
SI units), so a linear antenna on the ground sees the signal fade every
time the polarisation turns through 90° to it. During a pass the slant
path through the ionosphere changes, and each fade is one more half turn:
about 6 TECU per fade at 145.9 MHz, 55 at 437 MHz (1 TECU = 10¹⁶
electrons/m²).

```mermaid
flowchart LR
    sat["cubesat<br/>linear antenna"] -->|"polarisation turns<br/>Ω ∝ B·TEC/f²"| iono["ionosphere"]
    iono --> ant["linear 2 m antenna<br/>Airspy / HackRF"]
    ant --> lvl["carrier level<br/>4 per second"]
    lvl --> fades["fades (prominence > 6 dB)"]
    fades --> tec["ΔTEC = fades × TECU per fade"]
```

**Analysis.** The level is the strongest bin within ±5 kHz every 0.25 s
(it follows the Doppler). Fades are minima that dip at least 6 dB below
the lower of the two surrounding peaks (their prominence), after a 1 s
smoothing. The count times the TECU per fade (B∥ = 45 µT by default,
`--set b=`) is the change of electron content along the pass. A
satellite that tumbles fades too, but like a clock; the output says which
it looks like from how regular the gaps are. The simulation of a pass
through an 18 TECU ionosphere at 145.9 MHz gets the number of fades right
to one or two.

**Run it.**

```sh
python3 -m sdrdsp invent demo faraday
python3 -m sdrdsp record hackrf 145.9M --rate 2M --channel 48k --seconds 600
python3 -m sdrdsp invent run faraday <recording>.sigmf-meta --set freq=145.9e6
```

**References.** [Faraday effect (Wikipedia)](https://en.wikipedia.org/wiki/Faraday_effect) · [Total electron content (Wikipedia)](https://en.wikipedia.org/wiki/Total_electron_content)

<a id="johnson-noise"></a>

## Johnson noise thermometer: noise figure from a hot and cold resistor

**Idea.** Every resistor hisses with a power k·T·B, proportional to its
absolute temperature. Put a 50 Ω terminator on the radio's input, dip it
(sealed in a bag) in ice water, leave it at room temperature, then put it
in hot water, recording a few seconds each time. The radio reports
P = G·k·B·(T + T_rx): a straight line in T whose zero crossing is −T_rx,
the radio's own noise temperature. A perfect radio's line would cross
zero at absolute zero (−273.15 °C); yours crosses lower by exactly its
noise.

```mermaid
flowchart LR
    ice["terminator in ice water 0 °C"] --> rx["Airspy / HackRF"]
    room["room 22 °C"] --> rx
    hot["hot water 98 °C"] --> rx
    rx --> p["noise power per temperature"]
    p --> line["straight line P = g (T + T_rx)"]
    line --> nf["T_rx, noise figure,<br/>zero crossing below -273 °C"]
```

**Analysis.** The noise power is the median of an averaged spectrum away
from DC and the band edges (so the DC spike and spurs do not count). A
least-squares line through the points gives T_rx and the noise figure
10·log10(1 + T_rx / 290 K); the classic two-point Y-factor between the
coldest and hottest points is given too, and the residuals say how
straight the line is. The simulation of a 4.1 dB receiver comes out
within 0.35 dB. The Airspy R2 (about 3.5 dB) shows the hot water clearly;
a HackRF is near 10 dB without its amplifier, so turn the amplifier on and
record longer.

**Run it.**

```sh
python3 -m sdrdsp invent demo johnson-noise
python3 -m sdrdsp record airspy 100M --rate 2.5M --seconds 5 --label ice   # and room, hot
printf 'temp_c,recording\n0,ice.sigmf-meta\n22,room.sigmf-meta\n98,hot.sigmf-meta\n' > noise.csv
python3 -m sdrdsp invent run johnson-noise noise.csv
```

The second column can also be a power in dB you read elsewhere.

**References.** [Johnson-Nyquist noise (Wikipedia)](https://en.wikipedia.org/wiki/Johnson%E2%80%93Nyquist_noise) · [Y-factor (Wikipedia)](https://en.wikipedia.org/wiki/Y-factor)

<a id="radio-check"></a>

## Radio self-test: ppm, image rejection, phase noise, spurs

**Idea.** Record a few seconds of one clean carrier off the centre of the
band, and measure what the datasheet promises: frequency error, image
rejection (a ghost of the carrier mirrored around the centre when the I
and Q paths differ), phase noise, the DC spike, spurs and clipping. The
carrier can be a harmonic of the 10 MHz GPSDO, a signal generator, or the
HackRF transmitting into the Airspy through 60 dB or more of attenuators
(behind the TX guard, on an amateur band, with your callsign; never into
an antenna).

```mermaid
flowchart LR
    src["clean carrier<br/>GPSDO harmonic / generator /<br/>HackRF + 60 dB attenuators"] --> rx["radio under test"]
    rx --> spec["averaged spectrum<br/>Blackman, 64k bins"]
    spec --> ppm["carrier vs ref -> ppm"]
    spec --> img["mirror image -> IRR dB"]
    spec --> pn["skirt at 1/10/100 kHz -> dBc/Hz"]
    spec --> dc["DC spike, spurs, clipping"]
```

**Analysis.** The carrier's frequency comes from the phase slope after a
coarse FFT estimate (so it is good to millihertz), its power from the
bins around it corrected for the window's noise bandwidth. The image is
the power at the mirrored offset; phase noise is the mean level 1, 10 and
100 kHz away per hertz relative to the carrier; spurs are narrow peaks 15
dB above their neighbourhood. Each check passes or warns against a
threshold (2 ppm, 30 dB image rejection, −80 dBc/Hz at 10 kHz, a DC spike
under −20 dBFS, no clipping). A figure that only shows the noise around a weak
carrier is `unknown`, and the verdict `incomplete`. So is a poor image rejection of a carrier
below −35 dBFS: that is only a few steps of an 8-bit converter, and a healthy HackRF then
showed a ghost 2 dB below the 120 MHz harmonic of its GPSDO. More gain helps. The simulation with 1.2 ppm, a 0.3 dB / 1.5° IQ
imbalance (33.3 dB rejection), known phase noise and a spur gets all of
them to within 0.02 ppm, 1.5 dB and 2 dB.

A station with sound or data is refused with an error, because its modulation
would be measured instead of the radio; an FM station in a moment of silence
can still pass for a carrier. Up to version 0.23.0 the self-test warned on
every radio: it took such stations for the carrier, counted the normal DC spike
of a HackRF or bladeRF as a fault, and in a live run tuned the reference to the
centre, under that spike
([#313](https://github.com/fantuznet/SDR-revival/issues/313)).

**Use cases.** Accept a second-hand radio; compare the Airspy and the
HackRF before choosing one for a job; repeat monthly to see a radio
ageing, a TCXO drifting or a cable failing; check the ppm before a TDOA
session.

**Run it.**

```sh
python3 -m sdrdsp invent demo radio-check
python3 -m sdrdsp record airspy 99.8M --rate 2.5M --seconds 2        # carrier at 100 MHz
python3 -m sdrdsp invent run radio-check <recording>.sigmf-meta --set ref=100e6
python3 -m sdrdsp invent live radio-check hackrf --set ref=100e6     # tunes to 99.8 MHz
```

**References.** [Image rejection ratio (Wikipedia)](https://en.wikipedia.org/wiki/Image_response) · [Phase noise (Wikipedia)](https://en.wikipedia.org/wiki/Phase_noise)

<a id="gain-linearity"></a>

## Gain linearity: 1 dB compression and dynamic range per gain setting

**Idea.** Feed a carrier in steps of known level (a step attenuator, or
the HackRF into the Airspy through attenuators, behind the TX guard) and
note what the radio reports. A perfect receiver follows the input dB for
dB; a real one has a floor below and compresses above. The **1 dB
compression point** is where the output falls 1 dB below the straight
line; between the floor and it lies the dynamic range, and it moves with
the gain setting.

```mermaid
flowchart LR
    gen["carrier + step attenuator"] --> rx["radio, one gain setting at a time"]
    rx --> csv["CSV: input dB, output dBFS, gain"]
    csv --> fit["line where 1 dB in = 1 dB out"]
    fit --> p1["P1dB, floor,<br/>dynamic range per gain"]
```

**Analysis.** The linear region is where the slope is close to one; the
gain is the median offset there, refined on the points that sit on the
line. Below it, the signal is subtracted from the output to leave the
noise floor; above it, the first crossing of −1 dB (interpolated between
steps) is P1dB. With a third column (the gain setting) every setting gets
its own result and the one with the widest dynamic range is named. The
simulated pair of gain settings in 3 dB steps comes out within 1.5 dB.

**Run it.**

```sh
python3 -m sdrdsp invent demo gain-linearity
python3 -m sdrdsp invent run gain-linearity steps.csv     # input_db,output_dbfs,gain
```

**References.** [Gain compression (Wikipedia)](https://en.wikipedia.org/wiki/Gain_compression) · [Spurious-free dynamic range (Wikipedia)](https://en.wikipedia.org/wiki/Spurious-free_dynamic_range)

<a id="talk-o-meter"></a>

## Talk-o-meter: speech versus music on an FM station

**Idea.** Speech comes in syllables, four or five a second, with short
pauses between words: many 20 ms frames are nearly silent. Music is
denser and rarely silent. The module demodulates an FM station, scores
every two seconds, and keeps score: the share of talk, the longest
monologue, how often the presenter interrupted the music, and a verdict
from "wall-to-wall music" to "the DJ cannot stop talking".

```mermaid
flowchart LR
    fm["FM station<br/>Airspy / HackRF 250 kS/s"] --> demod["FM demodulation<br/>16 kHz audio"]
    demod --> frames["20 ms loudness frames"]
    frames --> pauses["share of near-silent frames<br/>per 2 s"]
    pauses --> label["talk / music, 10 s majority"]
    label --> score["talk %, longest monologue,<br/>interruptions, verdict"]
```

**Analysis.** A window is talk when more than 18 % of its frames are
below half the window's mean loudness (`--set pauses=`); a majority over
five windows keeps a quiet bar in a song from counting as talk. The
2-8 Hz share of the loudness envelope (the syllable rate) is reported too,
but a drum beat can have as much, so it does not decide. The simulated
programme (music, a presenter, music) is scored within 12 points and
with exactly one interruption. Only loudness statistics are kept, not the
audio.

**Run it.**

```sh
python3 -m sdrdsp invent demo talk-o-meter
python3 -m sdrdsp invent live talk-o-meter airspy --freq 98.0M -v
python3 -m sdrdsp invent run talk-o-meter show.wav       # a WAV works too
```

**References.** [Speech/music discrimination (Wikipedia: Audio classification)](https://en.wikipedia.org/wiki/Sound_recognition) · [Syllable rate (Wikipedia: Speech tempo)](https://en.wikipedia.org/wiki/Speech_tempo)

<a id="sky-bingo"></a>

## Sky bingo: a daily plane-spotting card filled in by ADS-B

**Idea.** A new 5 × 5 card every day (the date is the seed) of things to
spot: a heavy jet, a helicopter, a glider, a balloon, a drone, above
FL400, below 2000 ft, faster than 550 kt, heading due north, climbing at
3000 ft/min, a palindrome callsign, a Swiss or French registration, two
aircraft at the same flight level, thirty at once, an emergency squawk
(rare: hope you never get it). The ADS-B receiver marks squares as the day
goes on, with the callsign and time of the first sighting. Five in a row
is BINGO.

**Analysis.** Each square is a small test on readsb's fields (category,
alt_baro, gs, track, baro_rate, squawk, flight, hex, version, mlat) or on
a whole snapshot. Damaged values (strings where numbers belong) are
ignored, not trusted. "Farther than 250 km" joins the deck when you give
your position. The simulation builds a day that satisfies a known set of
squares and checks that exactly those, and a BINGO, are found.

**Run it.**

```sh
python3 -m sdrdsp invent demo sky-bingo
python3 -m sdrdsp invent run sky-bingo /srv/sdr/aircraft-snaps --set home=46.5:7.0
python3 -m sdrdsp invent live sky-bingo station:adsb     # the sdrbox adsb station
```

**References.** [readsb aircraft.json fields](https://github.com/wiedehopf/readsb/blob/dev/README-json.md) · [ADS-B emitter categories (Wikipedia: ADS-B)](https://en.wikipedia.org/wiki/Automatic_Dependent_Surveillance%E2%80%93Broadcast)

<a id="band-music"></a>

## Band music: turn a band's activity into a melody (WAV)

**Idea.** Each slice of the band becomes a note of a pentatonic scale (so
whatever plays, it never sounds wrong); the busier the slice, the louder
its note. Every sweep or quarter second of IQ is one beat. A steady
carrier holds a long note, WiFi bursts play staccato, a hopper runs up and
down the scale and a quiet band rests. Out comes a WAV, which slice plays
lead, and a guess of the genre: ambient drone, jazz, techno or John
Cage's 4'33".

**Analysis.** One noise floor for the band (a per-slice floor would hide
steady carriers), activity is the rise above it, up to 30 dB, averaged
per slice and gated. The simulated 2 m sweep with a steady beacon and a
bursty repeater makes the beacon's note the lead, the repeater's a
staccato and leaves the others silent.

**Run it.**

```sh
python3 -m sdrdsp invent demo band-music
hackrf_sweep -f 2400:2500 -w 500000 -N 120 > wifi.csv
python3 -m sdrdsp invent run band-music wifi.csv            # writes wifi-music.wav
python3 -m sdrdsp invent run band-music fm.sigmf-meta --set beat=0.15 --set out=fm.wav
```

**References.** [Sonification (Wikipedia)](https://en.wikipedia.org/wiki/Sonification) · [Pentatonic scale (Wikipedia)](https://en.wikipedia.org/wiki/Pentatonic_scale)

<a id="fuzz"></a>

## Fuzzer for the box's own parsers and experiments

**Idea.** Real recordings and logs are messy: a recording stopped after
one sample, a log cut mid-line, NaN where a number belongs, a JSON field
that is a string today and a list tomorrow, a Flipper file edited by hand.
The fuzzer makes thousands of such inputs from valid seeds (every
experiment's own input, Flipper `.sub`, Mayhem `.C16`/`.TXT`, SigMF, APRS
lines, POCSAG bits, sweep CSV) and pushes each through the same path as
`sdrdsp invent run`: the input check, then the analysis.

```mermaid
flowchart LR
    seeds["valid seeds<br/>(each experiment's input,<br/>.sub, .C16, SigMF, APRS, POCSAG)"] --> mut["damage: flip, cut, duplicate,<br/>NaN/inf, JSON type swaps,<br/>edge-case IQ, odd options"]
    mut --> run["input check + run()<br/>time limit per case"]
    run --> ok["ok / clean refusal"]
    run --> crash["crash: type, file:line,<br/>input, reproduce command"]
```

**Analysis.** A clean refusal (ValueError, KeyError, a missing file: the
CLI turns those into a sentence) is fine. Anything else counts as a crash:
a TypeError, an IndexError, a division by zero, a result that is not
JSON, or a case over the time limit. Crashes are grouped by kind and
place, with the input that caused them and a command that reproduces
them; `--set out=DIR` keeps the files. The demo fuzzes a toy parser with
two planted bugs and must find both.

The first full run found about forty distinct crashes in the existing
experiments and parsers (an empty sweep file, NaN samples, a recording
with no frequency, duplicate timestamps, aircraft with text where numbers
belong, absurd options such as `--set window=0`); they are fixed, and the
test suite runs the fuzzer on every target so they stay fixed. Only the
box's own code is a target: nothing here touches a radio, another device
or a network.

**Run it.**

```sh
python3 -m sdrdsp invent demo fuzz
python3 -m sdrdsp invent run fuzz all --set cases=200
python3 -m sdrdsp invent run fuzz aprs,sub,sigmf --set cases=2000 --set out=/tmp/crashes
python3 -m sdrdsp invent run fuzz meteors --set seed=7
```

**References.** [Fuzzing (Wikipedia)](https://en.wikipedia.org/wiki/Fuzzing) · [Hypothesis (property-based testing)](https://hypothesis.readthedocs.io/)

## More ideas, not coded yet

| Idea | Why it is fun | Inv | Use | Diff | What it needs |
| --- | --- | --- | --- | --- | --- |
| Landing on real ground | The balloon landing forecast ends at the launch height or sea level; the terrain files of the [3D reception map](reception-3d.md) know the hill it comes down on | 2 | 3 | 2 | A height lookup at the end of the forecast in `sdrbox.landing` |
| AIS on the lake | Passenger steamers and other boats on a map | 2 | 3 | 1 | AIS-catcher on a free RTL, 162 MHz |
| GPS noise floor watch | Jamming on the ground nearby shows as a raised L1 noise floor, where [aircraft](#gps-watch) see only what reaches the sky | 4 | 4 | 3 | Airspy or HackRF at 1575.42 MHz with an active GPS antenna, `noisemap` over time |
| Aircraft position integrity | Compare an aircraft's claimed position with its multilateration fix | 4 | 3 | 4 | `sdrdsp adsb-sync` with three nodes already does the timing; OpenSky (`sdrdsp hub fetch opensky`) as a second opinion |
| Jupiter decametric bursts | Io-controlled storms at 18-24 MHz | 5 | 2 | 4 | HF dipole pair, Airspy + SpyVerter, Radio JOVE predictions |
| Moon bounce reception | Hear 2 m and 23 cm stations off the Moon | 4 | 2 | 5 | A big Yagi or the dish, GPSDO, WSJT-X JT65/Q65 |
| DCF77 phase vs GPSDO | Ionospheric path changes, sunrise in phase | 4 | 2 | 3 | XB-200 at 77.5 kHz, the `clocks` carrier tracker |
| Weather satellite images | Meteor-M LRPT pictures of the Alps | 2 | 4 | 2 | Already scheduled by sdrbox (satellite passes); SatDump |

## Legal limits

Receiving is broadly allowed in Switzerland and France, but **using or
passing on the content of non-public communications not meant for you is
not** (Swiss telecommunications law, French postal and electronic
communications code). So here:

- only public broadcasts (Remote ID, ADS-B and Mode S, navigation
  beacons, radars, time and VLF carriers, satellites, amateur radio such
  as WSPR and APRS, maritime safety broadcasts) are decoded fully;
- Inmarsat traffic addressed to ships or companies is counted and
  dropped, never stored;
- uploads to public platforms are off by default and need both a switch in
  `/etc/sdrbox/sharing.toml` and `--send` ([data-sharing.md](data-sharing.md));
- from other people's devices (ISM sensors, WiFi) only metadata is used:
  type, timing, level; identifiers are hashed with a daily salt and only
  counts are kept, on the box;
- professional and trunked radio (DMR, TETRA, TETRAPOL, P25, NXDN, PMR446)
  is only identified from its waveform and counted from control-channel
  metadata: no experiment decodes or records voice, encrypted traffic stays
  encrypted, radio IDs are hashed. Recording clear DMR and TETRA calls and texts is a job of its
  own, outside the inventions, with its own permission
  ([clear-traffic.md](clear-traffic.md));
- nothing is decrypted, jammed, spoofed or retransmitted, and nothing here
  transmits. Where a self-test uses the HackRF as a signal source, it goes
  through attenuators into the other radio, never an antenna, behind the
  TX guard on an amateur band with your callsign. Pagers, phones and DECT
  are out of scope;
- the fuzzer only feeds the box's own software: it never touches a radio,
  another device or a network.

This is a description of what the code does, not legal advice.
