# Environment context: quakes, lightning, storms, space weather

`sdrdsp context` collects open environmental data next to what the radios
hear, and tests honestly whether the two move together. It answers
questions like "is the 40 m noise floor higher when Kp is up?", "did the
meteor counter's rate jump after that flare?" or "do my detections follow
local thunderstorms?".

```sh
python3 -m sdrdsp context fetch            # all live sources, stored on the box
python3 -m sdrdsp context show             # Kp, solar flux, flares, quakes, storms, ionosonde
python3 -m sdrdsp context correlate noise.jsonl --field level_db --with kp
```

The site position comes from `--lat/--lon`, `$SDRBOX_LAT/$SDRBOX_LON` or
`location:` in `/etc/sdrbox/stations.yaml`. Data is kept in
`/var/lib/sdrbox/context` (or `$SDRDSP_CONTEXT`): the raw response of each
source and one de-duplicated `records.jsonl`.

## Sources

| Source | What | Terms |
| --- | --- | --- |
| `usgs` | [USGS earthquake catalogue](https://earthquake.usgs.gov/fdsnws/event/1/), quakes within `--radius` km | Public domain |
| `emsc` | [EMSC seismic portal](https://www.seismicportal.eu/), better coverage of small European quakes | Free, credit EMSC |
| `kp` | [NOAA SWPC](https://www.swpc.noaa.gov/) planetary K index, observed and 3-day forecast | Public domain |
| `f107` | SWPC 10.7 cm solar radio flux (drives the HF model in [propagation.md](propagation.md)) | Public domain |
| `xray` | SWPC GOES X-ray flux; flares (M1 and up) are extracted as events | Public domain |
| `weather` | [Open-Meteo](https://open-meteo.com/) forecast: thunderstorms (WMO codes 95-99), CAPE, rain, gusts, pressure, and temperature and humidity on pressure levels for tropospheric ducting | Free for non-commercial use, CC BY 4.0 |
| `ionosonde` | [KC2G](https://prop.kc2g.com/) station list: measured foF2 and MUF of ionosondes within 1500 km | Free, credit KC2G |

**Lightning has no built-in fetcher.** [Blitzortung](https://www.blitzortung.org/)
data is for its participants' private use, and automated downloads are not
allowed. If you run a Blitzortung station, export your strikes as CSV
(`time,lat,lon`) or JSON lines and load them with
`sdrdsp context import-strikes strikes.csv`. The box can also count
lightning itself: `sdrdsp invent run sferics` on a VLF recording
([inventions.md](inventions.md)).

Every parser is tested against saved responses in
`tests/fixtures/context/` (real formats, made-up values), so CI needs no
network. `context fetch --from-dir DIR` reads such saved files instead of
the services. The weekly "Live data sources" workflow on GitHub calls the
real services to catch format changes early. It fails on an answer the
parsers cannot read. A provider that is down only gets a warning.

The data hub, `sdrdsp hub` ([data-sharing.md](data-sharing.md)), also pulls
NOAA space weather together with radio networks (WSPR, SondeHub, SatNOGS)
for export and sharing; `sdrdsp context` keeps what the correlation tests
and the TX-window planner need, in its own store.

To refresh on a schedule, add an sdrbox job that runs
`sdrdsp context fetch` every few hours; the planner and the correlations
read whatever is in the store.

## Correlating, without fooling yourself

Weather, geomagnetic activity and your noise floor all have daily cycles,
so two unrelated series often look correlated. Each test therefore builds
its null distribution from the data itself:

- **Lagged correlation** (`correlate --with kp`): both series binned
  (`--step`, default one hour), Pearson r at every lag up to `--max-lag`
  bins. The p-value comes from circular shifts of the context series: they
  keep each series' own rhythm, and the maximum over all lags is compared,
  so trying many lags is paid for.
- **Superposed epoch** (`--epoch`): your series averaged around each
  event (a flare, a storm hour, a Kp crossing of `--threshold`), next to the
  same average at random times. Offsets where the mean leaves the 95 % band
  are reported in `outside_null`.
- **Coincidence after events** (`--window SECONDS`): how many of your
  events fall within the window after a context event, against what the
  fraction of covered time predicts, with a Poisson p-value.

Your side is a JSON-lines file with a time (`t`, `ts` or `time`, seconds
or ISO) and, with `--field`, a number per line; without `--field` each
line is an event and they are counted per bin. CSV `time,value` works too.
The sdrbox message store, `sdrbox calibrate noise`, `sdrdsp noisemap` and
the inventions all write suitable logs.

```sh
# Noise floor against Kp, 3-hour bins, plus the average around Kp >= 5
sdrdsp context correlate noise.jsonl --field level_db --with kp --step 10800 --epoch --threshold 5
# Meteor pings within an hour after X-ray flares
sdrdsp context correlate meteors.jsonl --with flare --window 3600
# Detections within a day after quakes above M3 within 200 km
sdrdsp context correlate events.jsonl --with quake --min-mag 3 --radius 200 --window 86400
```

## What to expect

| Effect | Mechanism | Shows up as |
| --- | --- | --- |
| Solar flare (M, X) | Sudden ionospheric disturbance: D-layer absorption on the sunlit side | HF fade-out for minutes to an hour; VLF transmitters jump (`invent sid`) |
| Geomagnetic storm (Kp 5+) | Auroral oval moves south, F2 layer depressed | HF noisy and fluttery; 6 m and 2 m aurora at Kp 6-7 at 46° N |
| Thunderstorm within ~100 km | Lightning impulses | Static crashes on LF to HF, impulses in the noise blanker counts |
| Temperature inversion, high pressure | Tropospheric ducting | VHF/UHF reach hundreds of km ([propagation.md](propagation.md)) |
| Heavy rain | Rain scatter, wet antennas, wet insulators on power lines | Scatter on 10 GHz; more power-line noise on HF |
| Earthquakes | Claimed radio precursors are not established | Expect no correlation; the tests above say whether your data disagrees |
