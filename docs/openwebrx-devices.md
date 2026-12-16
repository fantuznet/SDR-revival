# OpenWebRX+ device setup

sdrbox manages OpenWebRX+'s device list. A station with `run: openwebrx` in
`/etc/sdrbox/stations.yaml` gives its device to OpenWebRX+ while it runs;
stopping it, or starting another station on the same device, takes the
device back. Each time, sdrbox rewrites OpenWebRX+'s device settings and
restarts the container. You can still add devices by hand in the web UI
(Settings > SDR devices and profiles); sdrbox leaves those alone.

## How it works

OpenWebRX+ keeps everything set in its web UI in `settings.json` in its data
folder: `/var/lib/openwebrx`, the same path in the container and on the host
with this repository's [docker-compose.yml](../openwebrx/docker-compose.yml).
The sdrbox package creates it as group plugdev (mode 2775), so sdrbox, which
runs as user `sdr`, can write the device list there.

Coming from an older checkout that kept it in `openwebrx/data/`? Move it once:

```bash
cd openwebrx && docker compose down
sudo install -d -m 2775 -g plugdev /var/lib/openwebrx
sudo cp -r --preserve=timestamps data/. /var/lib/openwebrx/
sudo chgrp -R plugdev /var/lib/openwebrx && sudo chmod -R g+rw /var/lib/openwebrx
docker compose up -d
```

1. A `run: openwebrx` station starts or stops (dashboard, CLI, autostart).
2. After 2 s of quiet (so switching three devices causes one restart), sdrbox
   builds one `sdrs` entry per device held by a running openwebrx station.
3. It merges them into `settings.json`: only entries whose id starts with
   `sdrbox-` are replaced or removed; every other setting and every device
   you added yourself stays as it is. The first time it changes the file it
   keeps a copy of the original as `settings.json.sdrbox-orig`. The new file
   is written to a temporary file and renamed, so OpenWebRX+ never reads half
   of it. A file that is not valid JSON is left alone and reported.
4. If the file changed, it restarts OpenWebRX+. sdrbox has no Docker rights,
   so by default (`restart: request`) it writes
   `/var/lib/sdrbox/openwebrx-restart` and the root unit
   `sdrbox-openwebrx-restart.path` runs `docker restart openwebrx`. Without
   that unit the default is to run `docker restart openwebrx` directly.
   Nothing changed, no restart.

The dashboard's "OpenWebRX+ bridge" panel shows the devices given to
OpenWebRX+, the last write and restart, and any errors (also posted to the
Decoded feed). "Sync now" forces a check.

See what would be written, without writing:

```bash
sdrbox openwebrx render                       # the autostart openwebrx stations
sdrbox openwebrx render --station airband     # a chosen set
sdrbox openwebrx render --merged              # the whole settings.json after merging
```

Before the first run, remove OpenWebRX+'s own example devices (or the
`sdrs` section) if you never configured devices by hand: a device entry with
no serial grabs the first stick of its kind, which may be one sdrbox gave to
a decoder. Once sdrbox writes `sdrs`, OpenWebRX+'s built-in example devices
are no longer used.

## Settings in stations.yaml

```yaml
stations:
  hf:      {device: airspy, run: openwebrx, profiles: [40m, 20m], offset: 120M, bias_tee: true}
  vhf-uhf: {device: bladerf, run: openwebrx, profiles: [2m, 70cm]}

openwebrx:
  settings: /var/lib/openwebrx/settings.json   # the default
  restart: request                             # or a command (string or list); "" never restarts
  debounce: 2                                               # seconds of quiet before writing
  profiles:
    2m: {start_freq: 145.6M}                                # change one field of a built-in profile
    noaa: {name: "137 MHz satellites", low: 137.0M, high: 138.0M,
           start_freq: 137.9M, start_mod: nfm, tuning_step: 5000}
```

`sdrbox serve --openwebrx-settings FILE` overrides the path;
`--no-openwebrx-bridge` turns the bridge off.

A station's `gain` becomes `rf_gain`, `offset` becomes `lfo_offset`, and
`bias_tee` / `direct_sampling` (on the station or in the device's
`options`) become the OpenWebRX+ fields of the same name. Other device
`options` (for example `xb200: auto`) are added to the SoapySDR device string.

## Profiles

Built-in profiles follow the IARU Region 1 band plan: `160m 80m 60m 40m 30m
20m 17m 15m 12m cb 10m 6m fm airband 2m aprs marine 70cm ism433 pmr446
ism868 23cm`. Each has band edges, a start frequency, a start mode and a
tuning step. For each device sdrbox picks the smallest of the device's good
sample rates that covers the band (at most 10 MS/s, which a small box can
still compute waterfalls for). A band wider than that is covered around the
start frequency, kept inside the band edges. A profile can instead fix
`center` and `rate`. Any other key in a profile (`initial_squelch_level`,
`waterfall_levels`, ...) is copied into OpenWebRX+ as it is.

| Device | `type` written | `device` written | Rates used | Notes |
| --- | --- | --- | --- | --- |
| RTL-SDR Blog V3, NooElec NESDR | `rtl_sdr` | the serial, e.g. `00000002` | 1.024, 2.048, 2.4 MS/s | HF bands on the Blog V3 need `options: {direct_sampling: 2}` on the device; sdrbox then sets `direct_sampling: 2` on the HF profiles only |
| Airspy R2 + SpyVerter | `airspy` | `serial=<hex serial>` | 2.5, 10 MS/s | HF needs `offset: 120M` (written as `lfo_offset`: OpenWebRX+ tunes the radio to centre + offset) and `bias_tee: true` to power the SpyVerter; declare the SpyVerter on the device with `upconverter: spyverter` (nothing assumes one: `sdrbox doctor`/health warns about an offset without it). Without SpyVerter: 2 m, 70 cm, no offset |
| bladeRF x115 + XB-200 | `bladerf` | `serial=...,xb200=auto` | 2, 4, 5, 10 MS/s | Below 300 MHz needs the XB-200: `options: {xb200: auto}` on the device |
| HackRF + PortaPack | `hackrf` | `serial=...` | 2, 4, 8, 10 MS/s | Usually kept `free` for SDR++ and TX; PortaPack must be in HackRF mode |
| Airspy HF+, SDRplay | `airspyhf`, `sdrplay` | `serial=...` | per device | Not in this box, but rendered if added |

sdrbox refuses (and reports) a profile the device cannot tune, with a hint:
HF on an Airspy without `offset`, HF on an RTL stick without direct
sampling, or 6 m/2 m on a bladeRF without the XB-200.

The field names and type names come from the OpenWebRX+ source
(`owrx/source/*.py` and `owrx/config/` in
[luarvique/openwebrx](https://github.com/luarvique/openwebrx)): the mandatory
profile keys are `name`, `center_freq`, `samp_rate`, `start_freq`,
`start_mod` and `tuning_step`, and settings files carry `"version": 8`.

## Sharing a device

Only one program can hold a device. Stop the openwebrx station (or press
"Free" on the dashboard) before using the device in SDR++, SatDump or GNU
Radio; sdrbox then removes it from OpenWebRX+ and restarts the container.
