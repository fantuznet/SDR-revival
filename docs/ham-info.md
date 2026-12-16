# Ham info: space weather, band outlook, sun, passes

The dashboard's **Ham info** panel, and `sdrdsp spacewx` on the command line,
put what a radio amateur checks before operating in one place:

| Part | What it shows | Where it comes from |
| --- | --- | --- |
| Indices | Solar flux (SFI), sunspot number, Kp and its level, A index, X-ray flux and flare class, >=10 MeV protons and the S level | NOAA SWPC JSON and text products |
| NOAA scales | Radio blackout (R), radiation storm (S), geomagnetic storm (G) now, and the odds for three days | `noaa-scales.json` |
| Warnings | A short banner: blackout, radiation or geomagnetic storm in effect, X-ray at M or X now, protons above S1, a big flare in the last 6 h, SWPC warnings and watches | computed from the above |
| Alerts | SWPC alerts, warnings, watches and summaries of the last 72 h, full text on click | `alerts.json` |
| Flares | C1 and bigger of the last 7 days, the biggest of 24 h and 7 days, an X-ray sparkline of 6 h | GOES primary |
| 3-day forecast | Kp per 3 hours and the daily maximum (with G level), S1 and R1-R2 / R3 odds, the rationale | `3-day-forecast.txt` |
| Band outlook | A 24-hour grid, one row per amateur band from 160 m to 23 cm, green where the band is likely open; MUF and LUF for 500, 1500 and 3000 km; foF2 (from the nearest ionosonde when one is within 1000 km and fresh, else the model); the best openings | the TX-window planner ([propagation.md](propagation.md)) fed with the live SFI, Kp and X-ray |
| Sun | Elevation now, dawn, sunrise, sunset, dusk, solar noon, day length | computed for `location:` |
| Grey line | Windows when the Sun is between 6° below and 6° above the horizon, the low-band DX time along the terminator | computed |
| Aurora | Your geomagnetic latitude, the Kp at which radio aurora (6 m / 2 m auroral scatter) and visible aurora reach you, and the odds now and over the next 3 days | rule of thumb (below) |
| Satellite passes | The next passes of the ISS, the satellites in the stations file's `ham:` section, and every scheduled satellite | orbital elements, as for [schedules](architecture.md) (needs `sgp4`) |
| This box | Decodes per kind and per hour for 24 h, decodes per band (from the station frequencies), distinct ADS-B aircraft per hour, WSPR spots per band, APRS stations | the message store and the WSPR / APRS logs |
| References | Band plans, Swiss and international rules, space-weather and propagation services | the list below |

## Offline first

Nothing is fetched while a page waits. A background thread in `sdrbox serve`
runs `sdrdsp spacewx` every two minutes; each SWPC product is fetched only
when it is due (X-ray every 5 minutes, scales and alerts every 10, Kp every
15, the 3-day forecast hourly, the daily indices every 3 hours), in parallel,
each with a 20-second timeout. Every answer goes into a small cache, one file
per source, in `/var/lib/sdrbox/spacewx` (`--spacewx-dir`). A source that
fails keeps its last good copy and records the error, so with no network the
panel shows the cached data, says how old each part is, and marks it in orange
once it is older than three refresh periods. At start the panel is filled from
the cache before the first fetch.

`/api/hamwx` returns the latest snapshot at once. **Refresh now**
(`POST /api/hamwx/refresh`) fetches every source immediately, at most once a
minute. `sdrbox serve --spacewx-offline` never fetches.

## On the command line

```sh
sdrdsp spacewx                               # summary at the station's location
sdrdsp spacewx --lat 46.5 --lon 7.0 --json   # everything, as JSON
sdrdsp spacewx --offline                     # the cache only
sdrdsp spacewx --force                       # fetch every source now
```

The position comes from `--lat`/`--lon`, `$SDRBOX_LAT`/`$SDRBOX_LON` or
`location:` in `/etc/sdrbox/stations.yaml`. Without a location the dashboard
uses the project's made-up example point and says so: the indices are global,
but the sun times and band outlook then are not yours.

## Settings

```yaml
location: {lat: 46.5, lon: 7.0, alt: 500}   # made-up example point
ham:
  satellites: [ISS]        # passes to list (scheduled satellites are added)
  min_elevation: 10        # degrees
```

## How far to trust it

- **Band outlook** is a planning model, not a measurement: an empirical foF2
  fit scaled by the live solar flux and Kp, George-Bradley absorption, and the
  X-ray flux for flare fade-outs. It is right about the shape of the day (low
  bands at night, high bands around noon) and within a few MHz of ionosondes
  on quiet days. A nearby ionosonde, live spots (PSKReporter, WSPR) and your
  own WSPR decodes beat it.
- **Aurora**: aurora shows low on the poleward horizon down to about
  66 − 2 Kp degrees geomagnetic latitude (Kp 5 at 56°, Kp 9 at 48°), and VHF
  auroral scatter works about 6° (some 700 km) further. The geomagnetic
  latitude comes from a centred dipole, good to a degree or two. Use the NOAA
  aurora forecast for the real oval.
- **Grey line** windows use a −6° to +6° band; propagation along the
  terminator does not switch on and off at those angles.
- **NOAA scales** in the banner are what SWPC reports, not a prediction made
  here.

## References

Every link was checked in December 2026.

### Band plans and rules

- [IARU Region 1 band plans (HF, VHF and up)](https://www.iaru-r1.org/on-the-air/band-plans/)
- [USKA: band plans and repeater list (Switzerland)](https://uska.ch/de/funkamateure/repeater-liste-und-bandplaene/)
- [OFCOM (BAKOM): amateur radio licence, rules, frequency table](https://www.bakom.admin.ch/en/amateur-radio)
- [Swiss National Frequency Allocation Plan 2026 (PDF)](https://www.bakom.admin.ch/dam/it/sd-web/Y3GtudExOtP2/Swiss_National_Frequency_Allocation_Plan_2026.pdf)
- [OFCOM: notify contest, remote, satellite or special stations](https://www.egov.swiss/en/amateur-radio/special-frequency-usage)
- [CEPT T/R 61-01: operating abroad with the CEPT licence](https://docdb.cept.org/document/925)
- [ITU Radio Regulations (2024 edition)](https://www.itu.int/pub/R-REG-RR-2024)

### Space weather

- [NOAA SWPC radio communications dashboard](https://www.spaceweather.gov/communities/radio-communications)
- [NOAA space weather scales (R, S, G) explained](https://www.spaceweather.gov/noaa-scales-explanation)
- [NOAA aurora 30-minute forecast](https://www.spaceweather.gov/products/aurora-30-minute-forecast)
- [SWPC 3-day forecast (text)](https://services.swpc.noaa.gov/text/3-day-forecast.txt)

### Propagation and spots

- [KC2G: live MUF and foF2 maps from ionosondes](https://prop.kc2g.com/)
- [GIRO: ionosonde data](https://giro.uml.edu/)
- [PSKReporter: who hears whom, live map](https://pskreporter.info/pskmap.html)
- [WSPR.live: every WSPR spot, searchable](https://wspr.live/)

### Satellites

- [AMSAT: amateur satellite status](https://status.amsat.org/)
- [SatNOGS DB: satellites and transmitters](https://db.satnogs.org/)

The edges in `sdrdsp/propagation/bands.toml` only drive the outlook; what you
may transmit on is your licence and the current OFCOM table.
