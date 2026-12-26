# Propagation: terrain, reflections, ducting and TX windows

`sdrdsp prop` models how radio gets from A to B over real terrain, how the
weather bends it, and when each amateur band is likely open from the site.
The TX-window planner only advises: nothing here keys a transmitter or
widens what sdrdsp may transmit on (`/etc/sdrdsp/tx-bands.toml` and the licence
decide that, see [regions.md](regions.md)).

```sh
python3 -m sdrdsp prop demo                    # made-up landscape, self-checked
python3 -m sdrdsp prop dem-fetch --radius 50k  # Copernicus GLO-30 tiles around the site
python3 -m sdrdsp prop profile 46.5,7.0,10 46.6,7.3,15 --freq 145M --svg path.svg
python3 -m sdrdsp prop windows --hours 48      # best hours per band, and why
```

Positions are `lat,lon[,metres above ground]`; the examples use the
project's made-up point (46.5, 7.0). Your real position stays in
`/etc/sdrbox/stations.yaml`.

## Terrain

Use [Terrain tiles in the dashboard](rf-map.md#download-terrain-in-the-dashboard)
to prepare an area without a shell. The dashboard and command-line tools
read the same one-degree tiles when running with the same DEM directory.
`$SDRDSP_DEM` overrides the default of `/var/lib/sdrbox/dem` when the box
directory is writable, otherwise `~/.cache/sdrdsp/dem`. Manually supplied
files take priority over dashboard downloads in `dashboard-glo30/`, and the
coarser ones for the [3D reception map](reception-3d.md#get-the-terrain) in
`dashboard-glo90/`.

- **Copernicus GLO-30** (30 m, free licence, no account) from the
  [public AWS bucket](https://registry.opendata.aws/copernicus-dem/);
  `prop dem-fetch` or `--fetch` downloads what a command needs (about 40 MB
  per tile; GLO-90 with `--res 90` is about an eighth of that).
- **SRTM** `.hgt` files (1" or 3") dropped into the same folder.

The GeoTIFF reader is numpy and zlib only (tiles or strips, Deflate,
predictors 2 and 3), checked against a real Copernicus tile, so no GDAL
is needed. `--demo-terrain` uses a made-up valley, ridge and peak instead.

The reader accepts grids up to 4,096 samples per side, GeoTIFFs up to
96 MiB and decoded blocks up to 16 MiB. A visibility calculation samples
at most 8,192 points per path in batches of up to 65,536 points across
paths. The RF map and band comparison share visibility results and a
budget of 256 million samples and 4,096 distinct masks. Reduce the area
or detail if the map reaches either limit. A terrain grid must have 2 to
1,024 cells per side and stay clear of the poles.

| Command | What it gives |
| --- | --- |
| `prop profile A B --freq F --svg out.svg` | Distance, bearing, line of sight, worst Fresnel clearance, loss split into free space, diffraction and troposcatter, the diffracting edges; side view as SVG |
| `prop horizon` | Skyline elevation every 5°: where low-angle VHF DX, satellites and moonrise are blocked |
| `prop viewshed --radius 20k --tif cover.tif` | Which places see the antenna; GeoTIFF for QGIS |
| `prop reflectors A B` | Mountain faces both ends see, ranked by echo strength, with the extra delay: multipath and passive-radar clutter |

The dashboard's [3D reception map](reception-3d.md) runs the same terrain,
diffraction and reflection code against signals the box really received, and
colours the land up to 200 km around by how a signal gets here.

## What the loss model does

| Effect | Model |
| --- | --- |
| Free space | Friis |
| Earth curvature and refraction | Effective Earth radius k x 6371 km (k = 4/3 standard; `--k` or from the weather) |
| Obstacles | Knife-edge diffraction, ITU-R P.526 J(v), several edges by the Deygout method (up to three) |
| Ground reflection | Two-ray over a flat reflector (lakes, plains). On the 3D map, for stations on the ground: plane-earth loss, joined to the diffraction as the root of the sum of squares (Blomquist and Ladell) |
| Beyond the horizon | Troposcatter, ITU-R P.452 (time percentage `--time-pct`) |
| Echoes from terrain | Bistatic radar equation per DEM cell, with how squarely the slope faces both ends |

It is not the full Longley-Rice (ITM) model: there is no clutter (forest,
buildings) and no statistics over locations. On clear-air mountain paths
the diffraction physics is the same and the estimate is within a few dB;
it is weakest on long paths over many rounded hills, where Deygout
overestimates the loss.

## Troposphere: bending and ducting

Radio waves bend with the refractivity gradient of the air. From pressure,
temperature and humidity at several heights (Open-Meteo pressure levels,
fetched by `sdrdsp context fetch --source weather`, or a radiosonde),
`prop tropo` gives per hour:

- refractivity N (ITU-R P.453) and its gradient over the lowest kilometre
  and in the steepest layer;
- the state: sub-refractive, normal (0 to -79 N/km), super-refractive
  (-79 to -157) or ducting (below -157);
- the k-factor, and each duct (layer where the modified refractivity
  M = N + 0.157 h decreases) with the lowest frequency it traps,
  `lambda_max = 2.5 d sqrt(dM 1e-6)`.

Pressure levels are about 200 m apart, so thin surface and evaporation
ducts (over lakes, at dawn) are missed; a duct that the model does see is
real enough to try 70 cm and 23 cm.

## Ionosphere (HF)

A planning model, not a forecast service: sunspot number from the 10.7 cm
flux (ITU-R P.371), solar zenith angle at the site, a smooth mid-latitude
foF2 fit (winter anomaly, short summer nights, storm-time depression), MUF
by the secant law for a 300 km layer, and D-layer absorption (George and
Bradley, as in ITU-R P.533) for the LUF, raised by X-ray flares. With
`--use-ionosonde` the nearest measured foF2 (KC2G) replaces the fit.

## TX windows

`prop windows` scores every hour and amateur band from 0 to 1 with the modes
and reasons:

| Band | Modes considered |
| --- | --- |
| 160 m to 10 m | F2 between LUF and 0.85 x MUF for 500, 1500, 3000 and 8000 km; sporadic E from 15 m up in season; flare fade-outs; storm flutter |
| 6 m | F2 when the 4000 km MUF passes 50 MHz; sporadic E (May to August, mornings and evenings); aurora at Kp 6+; meteor showers; tropo |
| 4 m | Sporadic E in the season, less often than on 6 m; aurora at Kp 6+; meteor showers; tropo |
| 2 m | Tropo and ducts; meteor showers (best before noon); aurora at Kp 7+; rare sporadic E at the June peak |
| 1.25 m, 70 cm, 33 cm, 23 cm | Tropo and ducts (with the duct's lowest trapped frequency) |

```json
{"band": "70 cm", "from": "2026-12-14T00:00:00+00:00", "to": "2026-12-14T09:00:00+00:00",
 "peak": 0.85, "modes": ["tropo duct"], "why": ["duct 472-773 m traps above 161 MHz"]}
```

### Which bands it looks at

```bash
sdrdsp prop windows                    # the country and class of your licence
sdrdsp prop windows --country US       # as in the USA, all licence classes
sdrdsp prop windows --country CH-HB3   # one licence class
sdrdsp prop windows --country CH,FR    # what Switzerland and France both allow
```

The bands and their edges come from the country data in
`sdrdsp/countries/data/`. A band that the country does not open is left out,
and 4 m, 1.25 m and 33 cm show only where a country has them. Without
`--country`, `licence:` in the stations file counts. The Ham info panel and
`sdrdsp spacewx` do the same. The output names the country (`rules`), the
licence class (`classes`) and the edges (`bands_mhz`).

- The licence class comes from the stations file:

  ```yaml
  licence: {country: CH, callsign: HB3XYZ}             # HB3 shows the class
  licence: {country: AT, callsign: OE1ABC, class: 4}   # an Austrian call does not
  ```

  `class` is the name in the country file (`sdrdsp country` lists them). Where
  the call shows it, as in Switzerland, Germany, France and the United Kingdom,
  the call is enough. Without a class every class of the country counts, and
  the output says "all licence classes" with their names. A class that the
  country does not have is reported in `notes`, and all count.
- Abroad, both sets of rules count. With a saved position the Ham info panel,
  `sdrdsp spacewx` and `sdrdsp prop windows` see by themselves that the box is in another country; on the
  command line `--country CH,FR` asks for a Swiss guest in France
  ([docs/countries.md](countries.md)). A visitor gets the class that the visited
  country gives to the licence: HB3 counts as class E in Germany. In France it
  counts for nothing, so no band is left, and `notes` says why.
- For a country without a file the planner takes the amateur bands of its ITU
  region and says so in `notes`. The country may allow less.
- With no country at all it uses `sdrdsp/propagation/bands.toml`, the plan of
  IARU Region 1.

How often sporadic E reaches 4 m is a rule of thumb here (its score is 0.4 of
the season and hour, against 0.7 on 6 m), not a measurement.

This is advice only. What may be sent is decided elsewhere
([transmit.md](transmit.md#limits)).

It uses whatever `sdrdsp context fetch` stored (Kp and its forecast, solar
flux, X-ray flux, weather); `--kp` and `--f107` override them for a
what-if. See [environment.md](environment.md).

Choosing where to put an antenna or a remote node is the other half:
[rf-map.md](rf-map.md) ranks sites by how noisy they are likely to be.
