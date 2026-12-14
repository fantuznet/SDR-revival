# Inventions: fun and useful things to do with the box

Nineteen experiments for the radios on the desk (three RTL sticks,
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
python3 -m sdrdsp invent show meteors         # physics, hardware, input format
python3 -m sdrdsp invent run meteors /srv/sdr/graves.sigmf-meta --set t0=1765670400
```

Like the rest of the repository, all of this is built and tested against
simulated signals; none of it has been run on the real radios yet.

**Everything here only receives.** Nothing decrypts, jams, spoofs or
transmits. Where a signal carries other people's data (ISM sensors, WiFi),
only public metadata is used, identifiers are hashed with a salt that
changes every day, and only counts are kept. See
[Legal limits](#legal-limits).

## The catalogue

Ratings from 1 to 5. **Inv** = inventiveness (how unusual and surprising),
**Use** = usefulness (how much you will look at the result), **Diff** =
difficulty (hardware and fiddling). **Score** = 2 Inv + 2 Use - Diff.

| # | Invention | Inv | Use | Diff | Score | Main hardware |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | [Winds and temperature aloft from airliners](#aircraft-weather) `aircraft-weather` | 5 | 4 | 2 | 16 | ADS-B antenna + RTL (readsb, already running) |
| 2 | [Drone Remote ID decoder](#remote-id) `remote-id` | 4 | 5 | 2 | 16 | BLE sniffer or Pi Bluetooth, monitor-mode WiFi |
| 3 | [Speed of light and coax velocity factor](#coax-light) `coax-light` | 4 | 4 | 1 | 15 | HackRF sweep, a T, a cable stub |
| 4 | [ISM census of 315/433/868 MHz transmitters](#ism-census) `ism-census` | 3 | 5 | 2 | 14 | RTL sticks + rtl_433, Pi nodes for location |
| 5 | [Meteor scatter counter (GRAVES radar)](#meteors) `meteors` | 4 | 4 | 2 | 14 | Any radio, 2 m Yagi or VHF vertical |
| 6 | [WSPR propagation panel](#wspr) `wspr` | 3 | 5 | 2 | 14 | HF wire + Airspy/SpyVerter or bladeRF/XB-200 |
| 7 | [APRS station, track and weather map](#aprs) `aprs` | 2 | 5 | 1 | 13 | RTL on 144.800 MHz (Dire Wolf) |
| 8 | [Quartz crystal warm-up and temperature coefficient](#crystal-tempco) `crystal-tempco` | 3 | 4 | 1 | 13 | GPSDO, each radio, a thermometer |
| 9 | [Photon detector: 21 cm hydrogen line and Sun scans](#hydrogen) `hydrogen` | 5 | 3 | 3 | 13 | Airspy R2 + LNA + dish or horn; the satellite dish |
| 10 | [Human presence and breathing detector](#presence) `presence` | 4 | 4 | 3 | 13 | Any radio on a steady carrier |
| 11 | [Allan deviation of every radio vs the GPSDO](#clocks) `clocks` | 3 | 4 | 2 | 12 | GPSDO + each radio |
| 12 | [Lightning sferics counter (VLF)](#sferics) `sferics` | 4 | 3 | 2 | 12 | bladeRF + XB-200 or sound card, wire |
| 13 | [Solar flare detector (VLF sudden ionospheric disturbances)](#sid) `sid` | 4 | 3 | 2 | 12 | bladeRF + XB-200 or sound card, loop or wire |
| 14 | [Drone video link and WiFi load watch](#spectrum-watch) `spectrum-watch` | 3 | 4 | 2 | 12 | HackRF + 2.4/5.8 GHz antenna |
| 15 | [Satellite closest approach from Doppler](#doppler-pass) `doppler-pass` | 4 | 3 | 3 | 11 | Any radio, satellite antenna; GPSDO |
| 16 | [Inmarsat: geostationary wobble and safety broadcasts](#inmarsat) `inmarsat` | 4 | 3 | 3 | 11 | Airspy or HackRF + L-band patch, GPSDO |
| 17 | [VOR radial and ILS localizer decoder](#navaids) `navaids` | 4 | 3 | 3 | 11 | Any radio, airband antenna |
| 18 | [Passive radar on DAB+/DVB-T](#passive-radar) `passive-radar` | 5 | 3 | 5 | 11 | Two coherent channels, two antennas |
| 19 | [WiFi client counter with distance rings](#wifi-census) `wifi-census` | 2 | 3 | 2 | 8 | Monitor-mode WiFi card (no SDR) |

The table and the references are checked against the code by the test
suite (`tests/test_inventions.py`), so they cannot drift apart. The
dashboard's **WSPR and APRS** panel shows two of them live.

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
6. **The speed of light from a T-piece**: a cable stub and a HackRF sweep
   measure c (or your coax's velocity factor) on the kitchen table.
7. **WSPR** shows which bands are open where, day and night, from your own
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
position; comparison with the Payerne radiosonde twice a day. The same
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
and sensors, 915 MHz ones are out of place too). The position is an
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
SuperSID network does this with a sound card.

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

The dashboard shows the same summary in its **WSPR and APRS** panel
(`sdrbox serve --wspr-log ... --wspr-locator ...`).

**References.** [WSPR protocol (K1JT)](https://wsjt.sourceforge.io/wsjtx.html) · [wspr.live archive](https://wspr.live/) · [WSPRnet](https://www.wsprnet.org/)

<a id="aprs"></a>

## APRS station, track and weather map

**Idea.** APRS is the amateur packet network on 144.800 MHz in Europe:
cars, hikers, balloons, weather stations and digipeaters send position,
course, altitude and weather. Dire Wolf already decodes it on the box;
this turns its log into a station table and a map.

**Analysis.** All four position formats are decoded: plain
(`4630.00N/00700.00E`), compressed (base-91, with course and speed or
altitude), Mic-E (latitude hidden in the destination callsign) and
objects; weather reports give temperature, wind, gusts, rain, humidity and
pressure in metric units. Each station records whether it was heard
directly or through a digipeater (a `*` in the path), how far it is and
how far it moved. Messages between stations are counted, not kept.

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

The dashboard's **WSPR and APRS** panel draws the stations around the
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

**References.** [GMDSS and SafetyNET (IMO)](https://www.imo.org/en/OurWork/Safety/Pages/GMDSS.aspx) · [Inmarsat (Wikipedia)](https://en.wikipedia.org/wiki/Inmarsat)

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

## More ideas, not coded yet

| Idea | Why it is fun | Inv | Use | Diff | What it needs |
| --- | --- | --- | --- | --- | --- |
| Radiosondes from Payerne | MeteoSwiss launches twice a day; follow and find them | 3 | 4 | 2 | radiosonde_auto_rx as a decoder station ([ideas.md](ideas.md)) |
| AIS on the lake | Passenger steamers and other boats on a map | 2 | 3 | 1 | AIS-catcher on a free RTL, 162 MHz |
| GNSS interference watch | Jamming near the airport shows as a raised L1 noise floor | 4 | 4 | 3 | Airspy or HackRF at 1575.42 MHz with an active GPS antenna, `noisemap` over time |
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
- nothing is decrypted, jammed, spoofed or retransmitted, and nothing here
  transmits. Pagers, phones, DECT and private radio are out of scope.

This is a description of what the code does, not legal advice.
