# Ships and aircraft messages: AIS and ACARS

Two more decoder stations, on any of the radios (also an [Airspy HF+](airspy-hf.md)):

| Station | Decoder | Band | What you get |
| --- | --- | --- | --- |
| `decoder: ais-catcher` | [AIS-catcher](https://github.com/jvde-github/AIS-catcher) v0.71 | 161.975 and 162.025 MHz | Ships and boats: MMSI, name, position, speed, in the dashboard's messages and on AIS-catcher's own map |
| `decoder: acarsdec` | [acarsdec](https://github.com/f00b4r0/acarsdec) v4.7 with [libacars](https://github.com/szpajder/libacars) v2.2.3 | 131.525, 131.725, 131.825 MHz in Europe | Short text messages between aircraft and their airlines: registration, flight, label, text |

Both are receive only. `ais` and `acars` work as decoder names too.

## Install

Neither Debian nor Ubuntu ships them, so a script builds both from source at
pinned releases (each tag is checked against its commit), the same on both
systems:

```bash
sudo scripts/10-ais-acars.sh               # AIS-catcher, libacars and acarsdec
sudo scripts/10-ais-acars.sh --ais-only    # or --acars-only, --dry-run
```

It takes a few minutes, and a second run finds them installed and builds
nothing. The live USB and Raspberry Pi images already have both.

## Stations

```yaml
stations:
  ships:  {device: airspy, run: decoder, decoder: ais-catcher, freq: 162M, autostart: false}
  acars:  {device: rtl-3,  run: decoder, decoder: acarsdec, freq: 131.725M, autostart: false}
```

Start them from the dashboard, or set `autostart: true` on the one station of
that radio that should run at boot.

### Which radio does what

| Radio | AIS-catcher | acarsdec |
| --- | --- | --- |
| RTL-SDR | its own driver | its own driver |
| Airspy | its own driver | its own driver |
| HackRF | its own driver | `sdrdsp iq` slice |
| bladeRF | `sdrdsp iq` slice | `sdrdsp iq` slice |
| any radio on an edge node | `sdrdsp iq` over SoapyRemote | `sdrdsp iq` over SoapyRemote |

Where the decoder cannot open the radio itself, sdrbox runs

```bash
sdrdsp iq <radio> <freq> --channel <rate> --out fd:3 3>&1 1>&2 | decoder ...
```

`sdrdsp iq` tunes the radio, cuts the band the decoder needs out of it (288
kS/s around 162.000 MHz for AIS, 576 kS/s over the ACARS channels) and writes
it as 16-bit IQ, which AIS-catcher (`-r CS16 .`) and acarsdec (`--iqfile`)
read on stdin. This is how a bladeRF reaches 162 and 131 MHz: the device's
`options: {xb200: auto}` goes to the radio as a setting, which neither
decoder can do itself. HackRF and bladeRF are tuned off the channel so their
DC spike stays out of the slice (`center:` to choose). It needs the sdrdsp
package (GNU Radio); the job log says so when it is missing. `sdrdsp iq`
also works by hand, e.g. `sdrdsp iq airspy 162M --channel 288k --out fd:1 |
AIS-catcher -r CS16 . -s 288000`.

### AIS keys

| Key | Meaning |
| --- | --- |
| `freq` | `162M` (AIS-catcher listens to both channels around it; anything else is refused) |
| `gain` | RTL-SDR: tuner gain in dB (default auto). Airspy: linearity step 0 to 21. HackRF: LNA 0 to 40 dB (default 40) |
| `vga_gain`, `amp` | HackRF: baseband gain 0 to 62 dB (default 28, or 40 when `gain` is set), RF amplifier on |
| `bias_tee` | `true` powers a mast preamplifier (RTL-SDR Blog V3/V4, Airspy, HackRF; not the bladeRF x115), [bias-tee.md](bias-tee.md) |
| `map_port` | AIS-catcher's ship map, default `8100` (`http://<box>:8100`; on Windows only on the PC itself, `http://127.0.0.1:8100`); `0` turns it off. The page loads its background map from [a public map service](privacy.md#only-when-you-press-or-type-it). A second ship station, on another radio, runs without a ship map unless it names a port of its own here, such as `8101` (open it in the firewall yourself). The dashboard's Map shows the ships of both |
| `rate` | radio sample rate, when the default does not suit |

The stations file's `location:` becomes AIS-catcher's receiver position
(`-Z`), so the map is centred on the antennas. Port 8100 is in the firewall's
list: it answers on the local network only ([security.md](security.md)).

### ACARS keys

| Key | Meaning |
| --- | --- |
| `freq` | any of the channels, e.g. `131.725M` (shown in the dashboard) |
| `channels` | the channels to decode, up to 8 within 2 MHz; default `[131.525M, 131.725M, 131.825M]` (Europe). In North America e.g. `[129.125M, 130.025M, 130.450M, 131.550M]` |
| `gain` | RTL-SDR: dB (default AGC). Airspy: linearity 0 to 21 (default 18) |
| `bias_tee` | `true` for a mast preamplifier (RTL-SDR Blog V3/V4, Airspy, HackRF), [bias-tee.md](bias-tee.md) |
| `station_id` | name acarsdec puts in each message (default: the station name) |

## Antennas

AIS is vertically polarised at 162 MHz: a marine VHF antenna, or the 2 m
antenna (close enough). ACARS at 131 MHz is the airband: the airband or
ADS-B-free VHF antenna does. On a lake or near the sea, passenger ships and many
private boats send AIS; ACARS is busiest near an airport.

## What the dashboard shows

Each AIS message is stored with kind `ais` (MMSI and ship name), each ACARS
message with kind `acars` (registration, or flight, and text). Filter by
kind in the **Message log** panel on the **Decoders** page (`/decode`), or `sdrbox messages search --kind acars`.

### Aircraft positions in ADS-C reports

An aircraft can report its position in an ACARS message. The [Map](traffic-map.md)
shows these reports under **Sondes and other**. The [search by
place](../sdrbox/README.md#search-by-place) finds them too. The report can arrive
by relay or satellite, so it contributes nothing to antenna coverage or the
[3D reception map](reception-3d.md), even with a recent ADS-B fix for the same aircraft.

sdrbox reads the [basic report and its emergency and event forms](https://github.com/szpajder/libacars/blob/88402846bd0521627503e13c7c69e513f37979a0/examples/adsc_get_position.c#L68-L86)
from the first 64 tags of `arinc622.adsc.tags`. It uses the first valid current
position, converts altitude from feet to metres, and skips predicted waypoints,
failed checksums and reports marked with a decoding error or lost navigation.
For the latest fix the Map marks ADS-C as potentially relayed. A value such
as **< 0.25 NM** is the aircraft's reported accuracy class in nautical miles.
It does not measure reception range. Earlier replay points and reports without
a recognised accuracy class have no bound.
The tests use synthetic JSON in the following decoder formats.

| Decoder | Where the ACARS application data starts |
| --- | --- |
| acarsdec | `libacars` |
| dumpvdl2 | `vdl2.avlc.acars` |
| dumphfdl | `hfdl.lpdu.hfnpdu.acars` |

After an update the box checks older messages in the background, including
copies from paired boxes. Existing places stay searchable. The original
messages and their kinds stay as stored, so an older VDL2 or HFDL report
can still have kind `other`. Leave the kind filter open to include those.

## Tested how

- `sdrdsp testsignal --ais N` writes a recording with N synthetic class A
  position reports (GMSK, both channels). CI decodes it with the real
  AIS-catcher directly and through the exact command a bladeRF station runs
  (`sdrdsp iq` from the recording into AIS-catcher).
- `scripts/ci/ais-acars-test.sh` builds both on Debian 13 and Ubuntu 26.04
  and checks that a second run builds nothing. acarsdec then has to decode the
  seven messages of the airband recording in its own source, put back on four
  channels as the IQ slice sdrbox gives it.
- ACARS has been received on real radios: 67 messages with an RTL-SDR, and
  one each with an Airspy R2 and a HackRF One
  ([record](support-levels.md#decoders-on-real-signals)). No ship has been
  received on a real radio yet.
