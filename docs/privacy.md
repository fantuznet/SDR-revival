# What the box asks online, and how to stop it

SDR box has no account, no telemetry and no server of its own. What the radios hear stays on
the box. A few parts ask public services by themselves, because a weather panel or a map is of
little use without. This page lists all of them.

## Turn it all off

- **On the dashboard:** System page, **What goes online**, tick **Nothing goes online by itself**.
- **On the command line:** `sudo sdrbox online off`, and `sudo sdrbox online on` for the way back.
  Windows needs no `sudo`.
- **On Windows, at the installation:** the setup program asks for it on its page of additional tasks.

It counts at once and stays after an update. The pages then show what is stored, with its age.
Receiving, decoding, recording and alerts on the box go on. A button that you press, such as a
search for a place, still asks.

## What is asked by itself

<!-- services: tests/test_online.py compares this table with sdrbox/online.py -->

| What | Who is asked | What they learn | When | Off alone |
| --- | --- | --- | --- | --- |
| Space weather | NOAA SWPC, KC2G, GFZ Potsdam | nothing about the box | every 5 minutes to 3 hours, each source at its own pace | `serve --spacewx-offline` |
| Magnetic field | INTERMAGNET | the name of the observatory nearest to the box | every 15 minutes | `serve --spacewx-offline` |
| Weather | Open-Meteo | the place of the box, rounded to about 1 km | every 30 minutes, once a place is set | `serve --spacewx-offline` |
| Street map | OpenStreetMap | which part of the map is looked at, so usually the area of the box | while a map is open, for pictures that are not stored yet | `serve --map-tiles off` |
| Orbits of satellites | CelesTrak | the numbers of the satellites, or which list | every 12 hours, with `sdrbox[sat]` installed | `satellites: {tle_file: ...}` in the stations file |
| Reports about amateur satellites | AMSAT | nothing about the box | every 45 minutes, while their passes are planned or listed | `satellites: {amsat_reports: false}` in the stations file |

Like every web page, each of them sees the internet address of your connection. The questions
carry the name `sdrbox` and no number that tells one box from another.

For a [station that moves](gps.md#a-station-that-moves) the weather is asked for with the place
rounded to about 50 km, so that the questions of a day show no track. No track is written on the
box either.

apt is not part of this. Where it looks for updates by itself, as on the Raspberry Pi images and a
system installed from the live stick, it asks the archives of the distribution once a day, and in
images made after release 0.30.0 also the [apt repository of SDR box](apt-repository.md) on GitHub's
web server. They learn which package lists are fetched. The switch above does not change that;
[turning the repository off](apt-repository.md#go-back-a-version-or-turn-it-off) does for SDR box.

## Only if you switch it on

| What | Who is asked | What they learn | When | Off again |
| --- | --- | --- | --- | --- |
| Repeater directories | HearHam, ÖVSV | nothing about the box | once a day, after “Enable daily updates” on the Spectrum & RF page | the same button |
| New version | GitHub | nothing about the box | once a day | `sdrbox online releases off` |

[Alerts](maintenance.md) and the [sign of life](maintenance.md#when-the-whole-box-falls-silent)
go to the address that you write into the stations file. [MQTT](home-assistant.md) sends
readings and states to the broker that you name there, normally one in your own home. Uploads to
WSPRnet and APRS-IS need a setting and `--send` ([data hub](data-sharing.md#share-opt-in)).
OpenWebRX+ and WSJT-X have their own settings for uploads, such as PSK Reporter.

## Only when you press or type it

| What | Who is asked | What they learn |
| --- | --- | --- |
| Search for a place | OpenStreetMap Nominatim | the words you type |
| Download terrain | Copernicus on Amazon S3 | which squares of one degree, so roughly where |
| Transmitters around the box | OpenStreetMap Overpass, the registers of the countries | the area you ask for |
| Which aircraft the antenna misses | adsb.fi | the place of the box and how far to look |
| Frequencies of a satellite | SatNOGS | the number of the satellite |
| `sdrbox firmware`, updates and installation | GitHub, the makers of the radios, the package archives | what is downloaded |
| `sdrdsp hub`, `sdrdsp context`, `sdrdsp spacewx` | the service that you name | what you type; for weather and earthquakes the place |
| The ship map of AIS-catcher (port 8100) and the aircraft map tar1090 (port 8078), pages of those programs | the map services of the page, such as OpenFreeMap or OpenStreetMap, from your browser; tar1090 also asks planespotters.net for a photo of an aircraft that you select | which part of the map is looked at, so usually the area of the box; which aircraft |
| The page `/docs` of the dashboard, which describes its API | jsDelivr and fastapi.tiangolo.com, from your browser | nothing about the box |

## A new version

The box does not look for updates unless you let it: tick **Ask GitHub once a day for a new version**
on the System page, or run `sudo sdrbox online releases on`. The System page then says when one is
out, and the [Fleet page](fleet.md#which-version-a-box-runs) names every box that is older. Nothing is
installed by itself. `sdrbox online check` asks once, now.
