# RF-pollution map: where is it quiet?

`sdrdsp rfmap` estimates how noisy each spot around the site is from open
data, then suggests quiet receive sites and TDOA node layouts. It is a way
to decide where to look: a measurement at the spot (`sdrdsp noisemap`,
[calibration.md](calibration.md)) settles it.

```sh
python3 -m sdrdsp rfmap demo                         # made-up town, self-checked
python3 -m sdrdsp rfmap fetch --radius 15k           # OpenStreetMap via Overpass, kept per area
python3 -m sdrdsp rfmap data                         # what is kept; rfmap forget AREA
python3 -m sdrdsp rfmap map --freq 7.1M --svg hf.svg
python3 -m sdrdsp rfmap sites --freq 145M --count 5
python3 -m sdrdsp rfmap tdoa --freq 1090M --nodes 3 --toml nodes.toml
```

The dashboard's [RF map panel](dashboard.md#rf-map-panel) draws the same
layers in the browser, per band, with the quiet sites on top. Open it directly
at `https://<box>:8080/spectrum#p-rf-map`.

## Download terrain in the dashboard

1. Open **Spectrum & RF → RF map**. Leave **made-up demo town** off.
   Use the station location, or choose **Pick a spot…**, enter latitude
   and longitude and press **Map this spot**. This leaves the saved station
   location unchanged. You can also use the browser's position on trusted
   HTTPS or localhost.
2. Open **Terrain tiles** (`/spectrum#rm-terrain-tools`). Check the displayed
   coordinates and choose **Current map** or **50 km antenna survey**.
   **Check tiles** reads local coverage. It costs no network download.
3. Press **Download missing tiles**. The box checks each file before keeping
   it, then displays **Terrain elevation**. For cached data press **Show
   elevation**. No transmitter list, survey readings or radio are required.
   The display uses a sampling grid. A high point between cells can be
   higher than the maximum on the legend.
4. For RF estimates, add [open data](dashboard.md#open-data-for-the-area)
   or measured points and select an RF layer. **Terrain shadows** models
   obstructions using the local heights. Gaps are transparent on the
   elevation layer. RF shadow calculations assume sea level in gaps, so
   check partial coverage before interpreting them. An [antenna
   survey](antenna-survey.md) skips an incomplete skyline.

![Dashboard elevation map around Teide on Tenerife using one downloaded tile](img/rfmap-terrain.png)

Terrain view produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and
© Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the
European Union and ESA; all rights reserved.

Only the download button asks the [public Copernicus
GLO-30 bucket](https://registry.opendata.aws/copernicus-dem/) for elevation.
AWS receives one-degree tile names and the box's network address. Street
maps and Overpass use separate data sources. The box needs internet access
and a writable [terrain directory](propagation.md#terrain) for the initial
download. Cached heights work offline. **Cancel download** keeps completed
tiles. **Clear downloaded tiles here** removes dashboard downloads for this
area after confirmation. Nearby areas may share them. Manually installed
tiles are preserved.

Each request allows up to 12 tiles, 96 MiB per tile and 384 MiB in total.
The dashboard cache is limited to 1 GiB and reserves 128 MiB of free space.
Choose a smaller radius if the area needs too many tiles. After a timeout
or interrupted download, check local coverage and request the remainder.

For dense areas, the box checks the terrain work for the map and band
comparison together before tracing paths. If it exceeds the sample or mask
budget, both views use the unshaded estimate and show a warning. Cached
elevation, survey readings and listings remain available. Reduce the radius
or grid detail and press **Show** to try shadows again.

If an empty area displays an unsolicited demo or a missing-layer error,
check that **sdrbox and sdrdsp come from the same release**. Restart the
dashboard after updating both and reload the page. A browser refresh alone
cannot update the DSP helper.

## Data

| Source | What it adds | Terms |
| --- | --- | --- |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) via [Overpass](https://overpass-api.de/) (`rfmap fetch`) | Masts and towers with their communication tags (FM, DAB, TV, mobile), airports, navaids, radars, power lines with voltage, substations, electrified railways, industrial, commercial and residential land use | ODbL, credit "© OpenStreetMap contributors"; keep queries to your area; `$SDRDSP_OVERPASS` selects another instance |
| Transmitter list CSV (`rfmap import transmitters`) | `name,lat,lon,freq_mhz,erp_kw,kind` with real powers, for example from the regulator's open data on transmitter sites | As published |
| [OpenCelliD](https://opencellid.org/) CSV (`rfmap import opencellid`) | Mobile cell sites | CC BY-SA 4.0, download with your token |
| [WiGLE](https://wigle.net/) (`rfmap import wigle` or `rfmap wigle-api`) | WiFi density as a sign of built-up areas and 2.4/5 GHz occupancy | Your account, non-commercial |
| `sdrdsp invent run wifi-census` | This box's own WiFi count | Yours |

WiFi data is reduced to counts per map cell on import: MAC addresses and
network names are dropped and never stored. `rfmap wigle-api` asks the API
only for the number of networks per tile (`$WIGLE_API_NAME`,
`$WIGLE_API_TOKEN`, a few calls per map).

Everything is stored under the context store (`rfmap/` next to the
environment data, [environment.md](environment.md)), never in the
repository. Tests use made-up places in `tests/fixtures/rfmap/`.

### Got once per area, kept

`rfmap fetch` (or **Get open data for this area** in the dashboard's
[RF map panel](dashboard.md#open-data-for-the-area)) asks Overpass once for
the square around the place (`--radius`, 1 to 40 km) and keeps the answer
as one area in `rfmap/areas/`, with its box, when and from where. Areas
add up: a map uses every area that overlaps it, each OpenStreetMap element
once, so the map is computed from the box's own copy, offline too. Nothing
is fetched by itself: ask again for a new place, or to refresh (the panel
suggests it after 90 days). `rfmap data` lists the areas and imports,
`rfmap forget AREA` (or `transmitters`, `opencellid`, `wifi`) drops one.
A single `rfmap/overpass.json` from older versions still counts as an area.

Imports add to what is there; `--replace` starts that kind afresh. For a
box that is never online:

```sh
python3 -m sdrdsp rfmap query --lat 46.5 --lon 7.0 --radius 15k > area.overpassql
# on any computer: paste it at https://overpass-turbo.eu, Export > raw data (JSON)
python3 -m sdrdsp rfmap import overpass area.json
```

sdrbox runs sdrdsp as its own user (`sdr`), whose store is
`/var/lib/sdrbox/context/rfmap`. Run by hand as another user, `rfmap
fetch` keeps the data in that user's `~/.cache/sdrdsp/context` unless
`--dir /var/lib/sdrbox/context` (or `$SDRDSP_CONTEXT`) says otherwise, and
the dashboard does not see it: getting the data from the panel avoids that.

## Regional repeaters and survey profiles

In **Spectrum & RF → RF map**, pick the area and press **Get open data
for this area**. The same Overpass request includes sites tagged
`communication:amateur_radio=yes` or `amateur_radio=repeater`. Coverage
depends on local contributors. A site tag alone supplies no output
frequency or evidence of a working repeater. If you already have an
older area, use **Refresh this area** to update it.

Open **HAM repeaters and sites → Import repeater CSV…** to add a local
club or regulator directory that you have permission to use. Supply the
**output** frequency heard by the receiver, in MHz. Use a UTF-8 file
with a header, decimal degrees and optional mode. Here is a fictional
two-band example.

```csv
callsign,lat,lon,freq_mhz,mode
TEST-1,46.51,7.01,145.625,FM
TEST-1,46.51,7.01,439.500,DMR
```

The CLI equivalent is `sdrdsp rfmap import repeaters sites.csv`.
The limit is 2 MiB per file and 10,000 listings after merging. A bad
row rejects the import before replacing the existing list. Records match
on callsign, output frequency and coordinates rounded to five decimal
places. **Kept areas → Forget** removes the imported directory.
OpenStreetMap data stays with the downloaded area.

- Diamonds show the nearest 256 listings inside the map square, including
  sites without frequency data. Gold marks an exact frequency match, cyan
  another listed frequency, and violet an OpenStreetMap site. Use the table
  for overlapping sites or on touch screens.
- Filter by **All bands**, **Current band** or **Exact frequency**.
  The band filter uses broad international ranges for browsing. Check
  local band plans separately. Selecting an output changes the map and
  checks receiver availability. It neither starts a capture nor transmits.
- Use **Measure here** at the receiver's actual position. **Survey profile**
  lists the latest 64 frequency and receiver setups in the map square,
  with the reading count, median, most recent floor and any clipping
  warning. Select a frequency to revisit it. A reading covers 1 MHz and
  cannot identify a specific transmitter.
- Imported listings never add invented power to the noise model.
  Simulated readings remain labelled in profiles and CSV exports. When a
  band contains real readings, the heatmap excludes simulated points.

## Measured points

Open data says where noise *should* be; readings say where it *is*.
`sdrdsp.rfmap.measured` keeps noise-floor readings (dBFS from `sdrdsp
noisemap`, with radio, gain, place and time) in `rfmap/measurements.json`
and bends the estimate towards them: per group (same radio, gain, antenna label, power state and band)
each reading's residual against the estimate, minus the group's median,
is spread with a Gaussian of a few cells (at least 700 m) and added to
`noise_db`; the score is recomputed from it. A group needs two readings to
say anything relative. The dashboard takes readings ("Measure here", a
walking survey) and imports or exports them as CSV
([dashboard.md](dashboard.md#measured-points-a-real-survey)); the layer
`measured_db` shows the readings alone, against their median.

## Layers

All layers are for one receive frequency (`--freq`):

| Layer | How |
| --- | --- |
| `manmade_db` | ITU-R P.372 man-made noise for the environment category (city, residential, rural, quiet rural) derived from land use around each cell, in dB above thermal noise |
| `lines_db` | Corona noise near power lines (by voltage) and arcing near electrified railways and substations, falling about 20 dB per decade of frequency and with distance (CISPR 18 trends); fair weather, rain adds more |
| `noise_db` | Power sum of man-made, line and galactic noise |
| `inband_dbm` | Strongest transmitter whose band covers the frequency, at an isotropic antenna; with `--terrain` the DEM shadows it |
| `overload_dbm` | Total power of strong transmitters in any band a wideband SDR sees (FM, DAB, TV, mobile): above about -30 dBm an RTL-SDR or HackRF starts making intermodulation products |
| `wifi_per_km2` | WiFi networks per km² |
| `score` | 0 (bad) to 1 (quiet), from the noise above the quietest possible at this frequency, overload and in-band occupancy |

At HF, man-made noise and power lines dominate: a quiet rural site is
about 20-25 dB quieter than a town at 7 MHz. At VHF and up, galactic and
receiver noise take over and strong nearby transmitters (overload) matter
more. `rfmap map --layer overload_dbm` shows where a broadcast filter is
needed ([rf-frontend.md](rf-frontend.md)).

## Sites and TDOA nodes

`rfmap sites` lists the quietest cells at least `--min-sep` metres apart
inside the radius, with why each scores as it does. `rfmap tdoa` picks
node sites for locating transmitters ([tdoa.md](tdoa.md)): it starts at
the quietest candidate and adds the one that most lowers the median
position error over the area (the same expected-error model as
`sdrdsp tdoa plan`), penalising noisy sites. `--toml` writes a nodes-file
skeleton; check access, power and network at each site before using it.
