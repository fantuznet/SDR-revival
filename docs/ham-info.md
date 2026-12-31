# Ham info: space weather, band outlook, sun, magnetic field, weather, passes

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
| Band outlook | A 24-hour grid, one row per amateur band from 160 m to 23 cm as your licence country has them ([edges](propagation.md#which-bands-it-looks-at) on hover), green where the band is likely open; MUF and LUF for 500, 1500 and 3000 km; foF2 (from the nearest ionosonde when one is within 1000 km and fresh, else the model); the best openings | the TX-window planner ([propagation.md](propagation.md)) fed with the live SFI, Kp and X-ray |
| Sun | Elevation now, dawn, sunrise, sunset, dusk, solar noon, day length | computed for `location:` |
| Grey line | Windows when the Sun is between 6° below and 6° above the horizon, the low-band DX time along the terminator | computed |
| Aurora | Your geomagnetic latitude, the Kp at which radio aurora (6 m / 2 m auroral scatter) and visible aurora reach you, and the odds now and over the next 3 days | rule of thumb (below) |
| Magnetic field: model | Declination (where a compass points), inclination (dip), horizontal, vertical and total field, and their change per year, at the station | World Magnetic Model WMM2025, built in (`sdrdsp/geomag.py`), works offline |
| Magnetic field: observatory | The nearest INTERMAGNET observatory (for Switzerland Fürstenfeldbruck, FUR): a local K estimate per 3 hours, H's deviation from its 2-day median, the fastest change in the last hour, how old the data is, a 24-hour trace | BGS GIN web service, 1-minute data |
| Magnetic field: indices | Hp30 (half-hourly planetary index, like Kp but faster), Dst (ring current, the depth of a storm), solar wind at L1: Bz, Bt, speed, density, with a plain-words outlook and 6 h of Bz | GFZ Potsdam; NOAA SWPC (`kyoto-dst.json`, real-time solar wind) |
| Weather | Now: condition, temperature and feels-like, dew point, humidity, pressure and its 3-hour tendency, wind and gusts, cloud, visibility. Next 24 h: temperature, rain chance, pressure. Next 3 days: min/max, rain, gusts | Open-Meteo forecast for the station |
| Weather for radio | Hints: thunderstorms (QRN; unplug antennas), gusts (masts, beams), icing (SWR, ice load), heavy rain (10 GHz rain scatter), fog (inversions), and a 24-hour tropo strip with super-refraction and ducts from the forecast's pressure levels | `sdrdsp/localwx.py` and the tropo model ([propagation.md](propagation.md)) |
| Satellite passes | The next passes of the ISS, the satellites in the stations file's `ham:` section, and every scheduled satellite | orbital elements, as for [schedules](architecture.md) (needs `sgp4`) |
| Nearby repeaters | Up to 64 nearest listed outputs within 100 km: mode, shift, tone, colour code, true bearing and separate matches from the box; a [scan list](#scan-list-for-chirp) to download | Local HearHam, ÖVSV and CSV directories, WSPR log, APRS message store and RF surveys |
| Beacons | Which of the 18 NCDXF/IARU HF beacons sends now on each of its five bands, with distance and bearing; listed VHF, UHF and microwave beacons within 500 km | the clock and a built-in table (`sdrdsp/beacons.py`); the ÖVSV and CSV directories |
| Satellite downlinks | Receive frequencies, modes and descriptions by NORAD catalogue number | SatNOGS DB, fetched on demand |
| This box | Decodes per kind and per hour for 24 h, decodes per band (from the station frequencies), distinct ADS-B aircraft per hour, WSPR spots per band, APRS stations | the message store and the WSPR / APRS logs |
| References | Band plans, Swiss and international rules, space-weather, magnetic-field, weather and propagation services | the list below |
| Station position | Where the box is, and where that comes from; change it with latitude and longitude, a Maidenhead locator or the browser's position; **Restart SDR box suite** | below |

## Offline first

Opening the panel reads a snapshot. A background thread in `sdrbox serve`
runs `sdrdsp spacewx` every two minutes. Each SWPC product is fetched only
when it is due (X-ray every 5 minutes, scales and alerts every 10, Kp every
15, the 3-day forecast hourly, the daily indices every 3 hours), in parallel,
each with a 20-second timeout. Every answer goes into a small cache, one file
per source, in `/var/lib/sdrbox/spacewx` (`--spacewx-dir`). A source that
fails keeps its last good copy and records the error, so with no network the
panel shows the cached data, says how old each part is, and marks it in orange
once it is older than three refresh periods. At start the panel is filled from
the cache before the first fetch.

The magnetic and weather sources follow the same rules: the solar wind every 5
minutes, the observatory every 15, Dst, Hp30 and the weather every 30. The
weather and the observatory depend on the place: after a move they are fetched
at once, and a cached copy for another place is never shown for this one.

`/api/hamwx` returns the latest snapshot at once. **Refresh now**
(`POST /api/hamwx/refresh`) requests weather updates at most once a minute.
[What goes online](privacy.md) on the System page stops all updates by themselves.
`sdrbox serve --spacewx-offline` uses cached weather and disables the
SatNOGS lookup. Satellite orbital elements have separate settings. Use a
local `satellites.tle_file` to predict passes without fetching elements.

## HF listening

On **Ham radio → HF listening**, choose a starting frequency or type one
from 3 to 30 MHz. The calculations run in the browser and leave receivers
alone. They work offline without a radio. The broadcast presets mark places
to start searching in AM. They make no assertion about a station's schedule.

- **FT8** and **WSPR** use dial frequencies in USB, before adding the audio
  tone. Check the computer's UTC clock. FT8 uses 15-second slots. A two-minute
  WSPR interval begins on an even minute. Check the local frequency plan and
  the mode settings in the [WSJT-X User Guide](https://wsjtx.github.io/wsjtx/guide-full.html#WSPR).
- **Time signals** include CHU, WWV and WWVH. A missing signal at one
  frequency may simply indicate poor propagation. See [calibration](calibration.md)
  before using a signal for a clock check.
- **Receive path** translates the dial to the signal at the receiver input.
  For example, the 20 m WSPR dial at 14.095600 MHz through a 125 MHz
  upconverter is 139.095600 MHz in USB. Selecting the difference
  125 − 14.095600 MHz gives 110.904400 MHz and reverses USB to LSB.
  Use the output the hardware actually filters. If the receiver software
  already applies the conversion, enter the original RF dial there.
  **Map** opens RF Map at that original frequency to compare local noise.
  It leaves the saved location unchanged and starts no survey.
- **Dipole lengths** use the RF wavelength in free space. Start with two
  quarter-wave legs shortened by 5% for end effects. Height, nearby
  conductors and insulation affect the final length.
- **Compare propagation by distance** uses the latest [HF model](propagation.md#ionosphere-hf)
  from Ham info at 500, 1,500 and 3,000 km. Check the timestamp. The
  displayed window runs from the lowest to the maximum usable frequency.
  Reception also depends on interference, fading and antenna direction.
  Compare with the [beacon schedule](#beacons) or actual WSPR spots.

## Nearby repeaters

1. Set the station position. Open **Ham radio → Ham info → Nearby repeaters**.
   Choose **Manage directory in RF Map** and
   [enable daily updates](rf-map.md#find-nearby-repeaters-without-a-csv)
   or download a directory once: HearHam for the whole world, the ÖVSV's
   for Austria. The box matches the listings to your location locally.
   You can also import a permitted CSV with output frequencies in MHz.
   Manual entries take priority for duplicate listings. OpenStreetMap adds
   the repeaters that no other list has, from each area you
   [fetched in RF Map](rf-map.md#openstreetmap-and-local-directories),
   if a mapper wrote the output frequency.
2. Give the box a minute to refresh its local statistics. The list uses the
   station position, even when RF Map is exploring another spot. Filter the
   nearest 64 listings within 100 km by name, mode, tone or MHz. Bearing is
   clockwise from true north. Select a frequency to open the map at that
   frequency. Use **Pick a spot…** for distant sites outside the map.
3. Read each column independently. **Call in logs** checks the last 24 hours
   of the WSPR log tail and up to 512 recent APRS messages. APRS station
   suffixes from `-0` to `-15` are ignored. A call can appear on a different
   band or via a digipeater. **Latest local survey** shows the newest
   non-simulated local reading within 100 km centred on that exact frequency,
   with its age. A 1 MHz noise floor in dBFS depends on the receiver and
   antenna. Compare like setups in **Survey profile**.

**Shift · tone** says how to open the repeater, where its directory knows:

| Shown | Meaning |
| --- | --- |
| `−0.6 MHz` | The repeater listens 0.6 MHz below the listed output. Point at it for the input frequency. |
| `88.5 Hz` | The CTCSS tone that opens it. |
| `DCS 023` | The DCS code that opens it, with `inverted` where the list says so. |
| `1750 Hz burst` | A short tone at the start opens it. |
| `sends 123.0 Hz` | The tone on its own signal, for a receiver's tone squelch. |
| `CC1` | The DMR colour code. |

A HearHam copy from an earlier version has no shifts or tones: download it
once more. An empty cell means that the directory does not say, not that
the repeater needs no tone.

These matches use local files. They cannot establish that a repeater is
active. Demo mode suppresses reception matches. Opening a frequency link
does not switch antenna power, tune a receiver or start a recording.

### Scan list for CHIRP

**Scan list** downloads the listed repeaters as `repeaters-chirp.csv`
(`GET /api/hamwx/repeaters.csv`), in the
[generic CSV format of CHIRP](https://chirpmyradio.com/projects/chirp/wiki/CSV_HowTo).
Import it there to program a handheld, or read it with any other program.

- Shift and access tone are set. The repeater's own tone goes into the
  comment only, so a wrong listing cannot silence the channel.
- A repeater without a known input gets `off` as duplex and `input not listed`
  in the comment. That memory cannot transmit until you set the shift, if the
  radio has such a setting. About a third of the radios in CHIRP have none:
  there CHIRP makes it a simplex memory, which **sends on the repeater's
  output**. Look for the comment and set the shift or delete the memory.
- A tone or code that CHIRP does not have goes into the comment. About a
  quarter of the radios cannot send a digital code without also waiting for one:
  CHIRP then refuses that memory and says so.
- With several modes FM comes first. Without a listed mode the memory is FM
  and the comment says so. Modes that CHIRP has no name for, such as TETRA,
  are left out.
- CHIRP programs almost no DMR radio, and refuses the DMR memories for the
  others. Copy those lines into the radio's own program, which also wants a
  contact and a slot.
- The memories begin at 1, because CHIRP leaves a memory 0 out for a radio that
  begins at 1. The file sets no power: CHIRP takes the step nearest to 50 W, on a
  handheld the highest.

The file was opened with the real CHIRP of February 2024 and November 2025, and its
import was run against CHIRP's 515 radio models, without a radio. It was not yet
written into one. Whether you may transmit there is your licence and the local rules.

### Where the lists come from, by country

The box only downloads a list whose owner allows it. For the others it links
to the owner's page under **References**. You may still import a file that
you got yourself, if its terms allow you to.

| Country | List | Terms | In the box |
| --- | --- | --- | --- |
| Worldwide, with the Americas | [HearHam](https://hearham.com/repeaters) | "Free to use and free to use in your application" | download |
| Austria | [ÖVSV repeater database](https://repeater.oevsv.at/), with beacons | CC BY 4.0 (stated in the ÖVSV's printed list and by HearHam, not on the page itself) | download |
| All | OpenStreetMap | ODbL | with the area's open data, fetched in RF Map |
| France | [REF](https://www.r-e-f.org/index.php?option=com_content&view=article&id=1279&Itemid=492), with beacons | none stated | link |
| Germany | [DARC, by DL3EL](https://relaislisten.darc.de/) | © DL3EL, no licence stated | link |
| Great Britain | [RSGB ETCC](https://www.ukrepeater.net/) | none stated | link; the CSV that you download there can be [imported](rf-map.md#openstreetmap-and-local-directories) |
| Italy | [ARI's map](https://www.ari.it/buono-a-sapersi/4427-mappa-interattiva-dei-ripetitori-radioamatoriali.html), by IK2ANE and IZ8WNH | free to download, but all rights reserved on the map's own site | link |
| Spain | [URE](https://www.ure.es/repetidores/), with beacons | no terms on reuse | link |
| Switzerland | [USKA](https://uska.ch/de/funkamateure/repeater-liste-und-bandplaene/) | © USKA, no licence stated | link |
| Americas and worldwide | [RepeaterBook](https://www.repeaterbook.com/) | bulk copies need its written permission | link |
| IARU Region 1, beacons | [IARU R1 C5](https://github.com/IARU-R1-C5/beacons) | no licence stated | link |

In the linked countries the box knows what HearHam and OpenStreetMap know.
BrandMeister's interface was not used: its pages turn programs away and no
terms were found. The table is what the pages said in December 2026.

The parsers are tested on small made-up files shaped like each documented
format. The project's "Live data sources" check downloads the real HearHam
and ÖVSV lists every week and counts the shifts, tones and colour codes.
When this was written, in December 2026, the ÖVSV parser and the new HearHam,
OpenStreetMap and CSV fields had only seen such files.

## Beacons

Open **Ham radio → Ham info → Beacons**.

**HF.** Eighteen beacons of the
[NCDXF and the IARU](https://www.ncdxf.org/beacon/) share 14.100, 18.110,
21.150, 24.930 and 28.200 MHz. Each sends for ten seconds, then moves up one
band, and the next one takes its place; after three minutes it starts again.
The panel says who sends now on each band, from where, how far and in which
direction, and counts the seconds. Tune a receiver to the frequency in CW:
the call comes at 22 words per minute with 100 W, then four one-second dashes
with 100, 10, 1 and 0.1 W. The last dash that you hear tells how good the
path is.

This needs no download, but a right clock: the schedule runs on UTC, and the
panel uses the box's clock, not the browser's. Beacons reported off the air
are marked. That is a note from NCDXF's page on the date shown, kept in the
code, so a beacon may have come back or gone since. Half a year after that
date the box stops showing it, and all eighteen count as on the air.

**VHF and up.** Beacons within 500 km come from the ÖVSV's directory or from a
CSV with `beacon` in its [`kind` column](rf-map.md#openstreetmap-and-local-directories).
No open list for the other countries was found; the REF, URE and
IARU Region 1 lists are under **References**.

```sh
sdrdsp beacons                                # who sends now, seen from the station
sdrdsp beacons --all                          # and the whole list with start times
sdrdsp beacons --locator JN36                 # seen from another place
sdrdsp beacons --units miles                  # distances in miles
sdrdsp beacons --lat 46.5 --lon 7.0 --json    # as JSON, always in km
sdrdsp beacons --at 2026-12-26T12:00:00Z      # at another time
```

## Satellite downlinks

With a station position and orbital elements, open **Satellite passes**
and select **Downlinks** for a listed satellite. The box queries
[SatNOGS DB](https://db.satnogs.org/about/) by the NORAD catalogue number
from the orbit. It sends no coordinates, logs or callsigns. The service
sees the box's public network address. Opening the dashboard and refreshing
weather do not query SatNOGS. Offline, simulated and saved-response modes
disable the lookup.

The results are a filtered view of SatNOGS DB under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
The panel shows up to 32 distinct confirmed entries marked active from
9 kHz to 6 GHz, with amateur-service entries first. Frequencies are
nominal downlinks. Reception depends on the satellite's operating
schedule, Doppler shift, receiver and antenna.

`POST /api/hamwx/downlinks/{norad}` accepts only satellites in the current
pass list. The box allows one outstanding lookup, with a ten-second worker
deadline, a 256 KiB response limit and at most 256 input rows. It caches
up to 24 successful results in memory for six hours. Allow three seconds
between network requests or 30 seconds after a failure.

## On the command line

```sh
sdrdsp spacewx                               # summary at the station's location
sdrdsp spacewx --lat 46.5 --lon 7.0 --json   # everything, as JSON
sdrdsp spacewx --offline                     # the cache only
sdrdsp spacewx --force                       # fetch every source now
sdrdsp spacewx --observatory NGK             # another magnetometer than the nearest
```

The position comes from `--lat`/`--lon` or `--locator`, `$SDRBOX_LAT`/`$SDRBOX_LON`, the
position set in the dashboard, or `location:` in `/etc/sdrbox/stations.yaml`.
Without a location the dashboard uses the project's made-up example point and
says so: the indices are global, but the sun times, band outlook, weather and
magnetic field then are not yours.

## Changing the station position

**Change position…** at the top of the panel takes latitude and longitude, a
Maidenhead locator (`JN36dm`) or the browser's own position, and an optional
height in m. The locator field shows the square of the coordinates you type.
No special option is needed:

- Without `--allow-edit`, sdrbox saves the position in its own file,
  `/var/lib/sdrbox/location.yaml`. That file wins over `location:` in the
  stations file everywhere the stations file is read: sdrbox, `sdrbox adsb`,
  and every `sdrdsp` command (`sdrdsp/site.py`). **Use the stations file**
  deletes it again.
- With `--allow-edit`, the position goes into the stations file itself (with a
  backup, as station edits do), and the dashboard's own file is removed.
- `sdrbox serve --lock-location` turns the button off for a box whose
  position must not move.

The Ham info panel, the RF map and satellite passes follow at once. Running
decoders, OpenWebRX+ and the ADS-B map keep the old position until they
restart. In another country the receivers also stay on the old country's
frequencies until then, and the panel says so
([regions.md](regions.md#whose-frequencies-count)). The panel offers **Restart SDR box suite**: sdrbox writes
`/var/lib/sdrbox/suite-restart`, and the root unit `sdrbox-suite-restart.path`
(installed and enabled by the sdrbox package) runs
`/usr/lib/sdr-box/scripts/suite-restart.sh`. That rewrites the ADS-B map's
`.env` and recreates it, restarts OpenWebRX+ and then sdrbox with the services
around it; the dashboard is back after about 20 seconds. Each step is skipped
when that part is not installed or not running. Without the unit (a source
checkout) the button says to run `sudo systemctl restart sdrbox` by hand. What
the restart did is in `journalctl -u sdrbox-suite-restart`.

```text
GET    /api/location         the position, its source, whether it can change
PUT    /api/location         {"lat": 46.5, "lon": 7.0, "alt": 500}
DELETE /api/location         back to the stations file's location:
GET    /api/suite            whether the suite can be restarted from here
POST   /api/suite/restart    restart it (at most every 30 s)
```

## Settings

```yaml
location: {lat: 46.5, lon: 7.0, alt: 500}   # made-up example point
ham:
  satellites: [ISS]        # passes to list (scheduled satellites are added)
  min_elevation: 10        # degrees
  observatory: FUR         # magnetometer (default: the nearest INTERMAGNET one)
```

`sdrbox serve --magnetic-observatory CODE` does the same as `observatory:`.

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
- **Magnetic model**: WMM2025 is the main field from the Earth's core, good to
  about half a degree in declination; local rock, buildings and cars shift a
  real compass more than that. It does not show storms: the observatory does.
- **Local K** is an estimate: the 3-hour range of the X and Y components after
  removing a straight-line trend, on the observatory's K scale (K9 from its
  geomagnetic latitude, 500 nT for central Europe). The official K uses a
  quiet-day curve, so on quiet days this one may read a step high or low.
  Observatory data are preliminary ("best available") and can be late by
  minutes to hours, or held back by an observatory: the panel shows the age.
- **Solar wind** is measured about an hour upstream of the Earth: a long,
  strongly southward Bz (below −10 nT) with fast wind is the classic start of
  a storm, so it warns before Kp moves.
- **Weather** is a forecast model on a grid of a few kilometres, not a station
  on your roof; mountains make local winds and fog differ. The tropo strip
  comes from the forecast's pressure levels (every 200-500 m), so thin ducts
  near the ground can be missed.

Data: INTERMAGNET (non-commercial use, with thanks to the national institutes
that run the observatories), GFZ Potsdam (CC BY 4.0), NOAA SWPC and NCEI
(public domain), Kyoto WDC for Dst, weather data by Open-Meteo.com (CC BY 4.0).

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

### Repeaters and beacons by country

- [Austria: ÖVSV repeater database (CC BY 4.0)](https://repeater.oevsv.at/)
- [France: REF list of repeaters and beacons](https://www.r-e-f.org/index.php?option=com_content&view=article&id=1279&Itemid=492)
- [Germany: DARC regional lists, with CHIRP and CSV export](https://relaislisten.darc.de/)
- [Great Britain: RSGB ETCC repeater list](https://www.ukrepeater.net/)
- [Italy: ARI interactive repeater map](https://www.ari.it/buono-a-sapersi/4427-mappa-interattiva-dei-ripetitori-radioamatoriali.html)
- [Spain: URE repeaters and beacons](https://www.ure.es/repetidores/)
- [Switzerland: USKA repeater list](https://uska.ch/de/funkamateure/repeater-liste-und-bandplaene/)
- [Americas and worldwide: RepeaterBook](https://www.repeaterbook.com/)
- [IARU Region 1: coordinated VHF and microwave beacons](https://github.com/IARU-R1-C5/beacons)

### Space weather

- [NOAA SWPC radio communications dashboard](https://www.spaceweather.gov/communities/radio-communications)
- [NOAA space weather scales (R, S, G) explained](https://www.spaceweather.gov/noaa-scales-explanation)
- [NOAA aurora 30-minute forecast](https://www.spaceweather.gov/products/aurora-30-minute-forecast)
- [SWPC 3-day forecast (text)](https://services.swpc.noaa.gov/text/3-day-forecast.txt)

### Propagation and spots

- [KC2G: live MUF and foF2 maps from ionosondes](https://prop.kc2g.com/)
- [GIRO: ionosonde data](https://giro.uml.edu/)
- [PSKReporter: who hears whom, live map](https://pskreporter.info/pskmap.html)
- [NCDXF and IARU HF beacon schedule](https://www.ncdxf.org/beacon/)
- [WSPR.live: every WSPR spot, searchable](https://wspr.live/)

### Magnetic field and weather

- [NOAA SWPC real-time solar wind](https://www.spaceweather.gov/products/solar-wind)
- [GFZ Potsdam: Hp30 and Hp60 indices](https://kp.gfz.de/en/hp30-hp60)
- [INTERMAGNET data portal (magnetic observatories)](https://intermagnet.org/data_download.html#intermagnet-data-portal)
- [NOAA NCEI: World Magnetic Model](https://www.ncei.noaa.gov/products/world-magnetic-model)
- [Open-Meteo: weather forecast data](https://open-meteo.com/)

### Satellites

- [AMSAT: amateur satellite status](https://status.amsat.org/)
- [SatNOGS DB: satellites and transmitters](https://db.satnogs.org/)

The outlook advises, it does not allow: what you may transmit on is your licence
and the rules of the country you are in, which **Rules where you stand** on the
same page shows ([countries.md](countries.md)).
