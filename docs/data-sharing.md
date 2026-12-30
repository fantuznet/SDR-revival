# Data hub: archives in, your data out (opt-in)

`sdrdsp hub` connects the box to the public radio and space-weather
platforms. It **fetches** archives and live data to compare with what the
radios hear, **exports** the box's own decodes in open formats, and
**shares** them with community networks when, and only when, you switch
that on.

```mermaid
flowchart LR
    subgraph inp["Fetch (read-only)"]
        swpc["NOAA SWPC<br/>X-ray flux, Kp"]
        wl["wspr.live<br/>WSPR archive"]
        os["OpenSky<br/>aircraft"]
        sn["SatNOGS DB<br/>transmitters"]
        sh["SondeHub<br/>radiosondes"]
        af["aprs.fi<br/>(API key)"]
        ais["APRS-IS<br/>listen only"]
    end
    inp --> rec["records<br/>one shape: source, kind, time, id,<br/>lat, lon, alt, freq, snr, temp ..."]
    box["the box's decoders<br/>WSPR · APRS · ..."] --> rec
    rec --> files["JSON lines · GeoJSON · CSV"]
    rec --> inv["sdrdsp invent run ...<br/>dashboard panels"]
    box -. "opt-in + --send" .-> share["WSPRnet<br/>APRS-IS igate"]
```

Everything here is a command you type (or a timer you set up yourself).
The dashboard does ask a few public services by itself, for weather, maps and orbits:
[privacy.md](privacy.md) lists them and says how to stop that. The Map page has one more
question of this kind: which aircraft the antenna misses
([adsb.md](adsb.md#what-the-antenna-misses)), also only when you press the button.

## Fetch

```sh
python3 -m sdrdsp hub sources                      # the list below
python3 -m sdrdsp hub fetch swpc-xray              # GOES X-ray flux, last 24 h, with flare classes
python3 -m sdrdsp hub fetch swpc-kp                # planetary K index
python3 -m sdrdsp hub fetch wspr --set call=N0CALL --set hours=24 --out wspr.jsonl
python3 -m sdrdsp hub fetch opensky --set box=45.5,5.5,47.5,8.5 --format geojson --out aircraft.geojson
python3 -m sdrdsp hub fetch satnogs --set norad=25544
python3 -m sdrdsp hub fetch sondehub --set near=46.5:7.0 --set km=300
python3 -m sdrdsp hub fetch aprs-fi --set calls=N0CALL-9,N0CALL-7     # needs an aprs.fi key
python3 -m sdrdsp hub fetch aprs-is --set near=46.5:7.0 --set km=50 --set count=100
```

| Source | Data | Use with |
| --- | --- | --- |
| `swpc-xray` | GOES X-ray flux (0.1-0.8 nm) with flare class | [`sid`](inventions.md#sid): did your VLF jump match a flare? |
| `swpc-kp` | Planetary K index | [`wspr`](inventions.md#wspr): storms close polar HF paths |
| `wspr` | WSPR spots sent or heard by a callsign (wspr.live) | [`wspr`](inventions.md#wspr): your receiver vs the world |
| `opensky` | Aircraft states in a latitude/longitude box | [`aircraft-weather`](inventions.md#aircraft-weather), ADS-B coverage checks |
| `satnogs` | Transmitter frequencies and modes of a satellite | [`doppler-pass`](inventions.md#doppler-pass): the nominal frequency for the ppm check |
| `sondehub` | Radiosondes near a point: position, altitude, temperature, humidity | [`aircraft-weather`](inventions.md#aircraft-weather): compare airliner temperatures with a balloon |
| `aprs-fi` | Last position of callsigns (free API key) | [`aprs`](inventions.md#aprs): history beyond RF range |
| `aprs-is` | Live packets around a point, listen-only (passcode -1) | [`aprs`](inventions.md#aprs): the whole region, not just what RF hears |

Output is JSON lines by default; `--format geojson` makes points for any
map tool (QGIS, geojson.io, uMap), `--format csv` opens in a spreadsheet
(cells that look like formulas are neutralised). Requests carry a generic
User-Agent and only the parameters you give.

The parsers follow each platform's documented JSON and are tested
against recorded examples; the sandbox where they were written cannot
reach the platforms, so a format change upstream shows up as an error on
the first real fetch. Please report it.

## Export the box's own decodes

```sh
python3 -m sdrdsp hub export aprs /var/lib/sdrbox/aprs/packets.log --format geojson --out aprs.geojson
python3 -m sdrdsp hub export wspr ALL_WSPR.TXT --format csv --out spots.csv
```

Each record has the same keys as fetched ones (`source` = `box:aprs`,
`box:wspr`), so your data and the archives line up in one table or map.

## Share (opt-in)

Two networks take uploads straight from here:

| Sink | What leaves the box | Needs |
| --- | --- | --- |
| `wsprnet` | WSPR spots you decoded: time, frequency, SNR, the sender's call and locator, your call and locator | `enabled.wsprnet = true`, callsign, locator |
| `aprs_is` | APRS packets heard on RF, re-sent as a receive-only igate (`qAR`) | `enabled.aprs_is = true`, a licensed callsign |

Both stay in **dry run** unless the config switch is on **and** the
command says `--send`; the dry run prints exactly what would be sent:

```sh
sudo cp /usr/share/sdrdsp/examples/sharing.example.toml /etc/sdrbox/sharing.toml  # or config/ in the repo; edit it there
python3 -m sdrdsp hub share wsprnet ALL_WSPR.TXT          # preview
python3 -m sdrdsp hub share wsprnet ALL_WSPR.TXT --send   # upload, if enabled
python3 -m sdrdsp hub share aprs_is packets.log --send
```

Rules the code enforces:

- your locator is cut to `share_precision` characters (4 by default, a
  square of about 100 by 200 km) before anything is sent;
- the igate never forwards packets marked `NOGATE`, `RFONLY`, `TCPIP` or
  third-party traffic, and only ever logs in with your own callsign; the
  APRS-IS passcode is computed from it, as every igate does;
- the sharing file lives in `/etc/sdrbox/`, never in the repository; the
  example has `N0CALL` and `AA00aa`.

Other platforms have their own uploaders, which are better than anything
re-implemented here. Configure them in their tools:

| Platform | Data | How |
| --- | --- | --- |
| airplanes.live, adsb.lol, ADS-B Exchange | ADS-B and Mode S from readsb | a readsb `--net-connector` to the feeder's address ([adsb.md](adsb.md)); MLAT clients from the same feeders |
| SondeHub | radiosonde positions, temperature, humidity | radiosonde_auto_rx's built-in SondeHub upload; the box's own [balloon decoder](inventions.md#radiosonde) does not upload |
| SatNOGS | satellite observations, waterfalls, decoded frames | the SatNOGS client with a station registered on network.satnogs.org |
| PSKReporter | FT8, FT4, WSPR spots | WSJT-X's "Enable PSK Reporter Spotting" |
| Blitzortung | lightning stroke times | needs their GPS-timed hardware; the `sferics` experiment is a stand-alone cousin |

## What never leaves

ISM sensors, WiFi probes and Inmarsat traffic stay on the box: the
experiments keep counts and salted hashes only, and there is no sink for
them. Remote ID positions are public by law but are not uploaded anywhere
by this code either.
