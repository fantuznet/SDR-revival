# OpenWebRX+ device setup

sdrbox manages OpenWebRX+'s device list. A station with `run: openwebrx` in
`/etc/sdrbox/stations.yaml` gives its device to OpenWebRX+ while it runs;
stopping it, or starting another station on the same device, takes the
device back. The bridge updates OpenWebRX+ when the device list changes and
avoids restarting the container where it safely can, because a restart cuts
off every listener for about 10 s ([fewer restarts](#fewer-restarts)). You
can still add devices by hand in the web UI (Settings > SDR devices and
profiles); sdrbox leaves those alone.

## How it works

OpenWebRX+ keeps everything set in its web UI in `settings.json` in its data
folder: `/var/lib/openwebrx`, the same path in the container and on the host
with this repository's [docker-compose.yml](../openwebrx/docker-compose.yml).
The sdrbox package creates it as group plugdev (mode 2775), so sdrbox, which
runs as user `sdr`, can write the device list there.

Docker rotates the receiver's console logs at 10 MiB and keeps up to
three files. This applies when Compose creates or recreates the container.
Plan for a brief interruption to listeners on the first update. If logs grow
quickly, check the radio and driver versions before changing the limits.

Coming from an older checkout that kept it in `openwebrx/data/`? Move it once:

```bash
cd openwebrx && docker compose down
sudo install -d -m 2775 -g plugdev /var/lib/openwebrx
sudo cp -r --preserve=timestamps data/. /var/lib/openwebrx/
sudo chgrp -R plugdev /var/lib/openwebrx && sudo chmod -R g+rw /var/lib/openwebrx
docker compose up -d
```

1. A `run: openwebrx` station starts or stops. At launch, the bridge waits
   until the first inventory and the whole autostart pass are complete.
   A radio absent during that pass can still cause a later restart when
   [automatic recovery](maintenance.md) brings its station online.
2. After 2 s of quiet (so switching three devices causes one restart), sdrbox
   builds one `sdrs` entry per device held by a running openwebrx station.
   A device OpenWebRX+ must give up is removed live first, when sdrbox has an
   OpenWebRX+ login; a change that only adds devices or bands may wait for
   listeners to leave ([fewer restarts](#fewer-restarts)).
3. It merges them into `settings.json`: only entries whose id starts with
   `sdrbox-` are replaced or removed; every other setting and every device
   you added yourself stays as it is. The first time it changes the file it
   keeps a copy of the original as `settings.json.sdrbox-orig`. The new file
   is written to a temporary file and renamed, so OpenWebRX+ never reads half
   of it. Invalid JSON, input over 8 MiB or a result over 8 MiB leaves the
   original in place and produces a diagnostic. If the file changed while
   the bridge prepared its write, it merges again from the new file once.
4. If the file changed, it restarts OpenWebRX+. sdrbox has no Docker rights,
   so by default (`restart: request`) it writes
   `/var/lib/sdrbox/openwebrx-restart` and the root unit
   `sdrbox-openwebrx-restart.path` runs `docker restart openwebrx`. Without
   that unit the default is to run `docker restart openwebrx` directly.
   Reformatting the JSON alone does not trigger a restart.
5. After a successful restart command or request, the bridge waits 15 seconds
   and checks the saved device list against the current assignments. If
   OpenWebRX+ saved an older list, the bridge preserves the new settings and
   manual devices, restores its own entries, requests one more restart and
   checks once more. Further conflicts are reported with **Sync now**
   instructions. Only a new write replaces the pending check. A reload that
   leaves the device list unchanged preserves the check.

The dashboard's "OpenWebRX+ bridge" panel shows the devices given to
OpenWebRX+, the last write and restart, and any errors (also posted to the
Decoded feed). **Sync now** forces a check. A simultaneous request returns
HTTP 409 while the current sync completes. Reloading the station file updates
regional and custom profiles. The settings path and restart command stay fixed
until the controller is relaunched.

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

## Fewer restarts

A restart drops every listener on every device. Since issue
[#116](https://github.com/fantuznet/SDR-revival/issues/116) the bridge
restarts only when nothing gentler is safe:

| Change | What sdrbox does |
| --- | --- |
| A radio leaves OpenWebRX+ (its station stops, **Free**, or another station takes the radio) | With an OpenWebRX+ login: removes that device live, the same request as **Remove device** in OpenWebRX+'s settings. Listeners on the other devices stay. Without a login, or if the removal fails: writes `settings.json` and restarts at once, as before. Two programs must never hold one radio, so this never waits. |
| A radio joins OpenWebRX+, or a station's bands change | Waits while listeners are connected (count from OpenWebRX+'s public `/metrics.json`), then writes and restarts once. It waits at most `hold:` (10 minutes by default); **Sync now** applies it at once. A zero count releases the change. If the first poll fails, the bridge applies the change so an offline service can start. If a later poll fails during a hold, the original deadline still applies. |
| Nothing in the device list changed (reformatted JSON, unrelated web edits) | Nothing. |
| An install or update run | Recreates the container only when the compose file or image changed (`openwebrx_apply` in `scripts/lib.sh`). |

**Your own container settings.** To run another OpenWebRX+ image, or to share
more folders with it, write only the changes to `/etc/sdrbox/openwebrx.yml`:

```yaml
services:
  openwebrx:
    image: my-openwebrxplus:1.2.134
    pull_policy: never          # the image exists only on this box
```

`sudo ./scripts/12-openwebrx.sh` applies it, and every update merges it over
`openwebrx/docker-compose.yml` again. Use a regular file owned by root and
writable only by root. The scripts reject symbolic links. If the file can't be used, the
scripts say so and leave the container as it is. A `docker compose` command you
type yourself needs both files (`-f`); with one file it puts the stock image
back. Your image doesn't follow OpenWebRX+ updates: rebuild it when the pinned
version changes.

A bladeRF with FX3 firmware 2.5.0 or later needs this today. The pinned image
has libbladeRF 2022.11, which loses 0.6 % of the samples with that firmware and
fills the log with false overflow messages
([#258](https://github.com/fantuznet/SDR-revival/issues/258)).

The dashboard's bridge panel shows the deadline for a held change and the
last live removal. If the listener count becomes unavailable during a hold,
the panel marks the last count as stale. The bridge checks again every 20
seconds, or sooner at the deadline. A newer station change takes precedence
over an outstanding poll. The bridge checks assignments again after login
and before each live removal. If a station has already reclaimed the
radio, the pending removal is discarded.

**Local bridge account.** When OpenWebRX+ is running, `01-install.sh` and
`12-openwebrx.sh` can create the OpenWebRX+ user `sdrbox` and save its
random password in `/etc/sdrbox/openwebrx-login` (owner `sdr`, mode 0600).
An existing account or file is left untouched. If only one exists, check
the account with the operator before supplying the matching password file.
Live removal falls back to a restart when the login cannot be used.

The bridge connects only to HTTP(S) on numeric loopback (`127.0.0.1` or
`[::1]`). The installer login is selected automatically only for
`http://127.0.0.1:8073`. For another local port, explicitly configure
`login` as shown below. Use a regular password file with no group or
other permissions, at most 4096 bytes. The bridge attempts live removal
of up to eight devices at once. Login, removals and logout share a
five-second budget. Larger groups and failures use the normal settings
update and restart. The dashboard's browser link
(`--openwebrx-url`) is independent of the local bridge URL.

OpenWebRX+ accounts have full privileges. Protect the password and the
[backups](maintenance.md) that contain it. Set `SDRBOX_OWRX_LOGIN=0` to
skip account creation and `openwebrx: {login: false}` to disable its use.
To remove an account created for this bridge, use
`docker exec openwebrx openwebrx admin removeuser sdrbox`.

For a new account, the equivalent manual setup in Bash is

```bash
docker exec -it openwebrx openwebrx admin adduser sdrbox
read -rsp 'Repeat the OpenWebRX+ bridge password: ' bridge_password
printf '%s\n' "$bridge_password" | sudo install -m 0600 -o sdr /dev/stdin /etc/sdrbox/openwebrx-login
unset bridge_password
sudo systemctl try-restart sdrbox
```

Tested against a stand-in HTTP server that follows OpenWebRX+'s login and
remove routes (`sdrbox/tests/test_openwebrx.py`), and in CI against the
pinned OpenWebRX+ container (`scripts/ci/owrx-admin-test.sh`: it removes one
device live and checks that the other device, the settings and another admin
session are untouched; the job only warns when Docker Hub refuses the image).
On a real box with one radio (2026-12-24), a station start waited while a
listener was connected, and the bridge asked for the single restart about
16 s after the listener left. With two radios (Airspy R2 and HackRF One,
2026-12-26), freeing one left the listener on the other connected without a gap
in the data, both ways round, and a station start waited the full ten minutes
for a listener who stayed
([#204](https://github.com/fantuznet/SDR-revival/issues/204)). A failed live
removal falls back to the restart and says so in the Decoded feed.

## Check listener continuity

Select **Download listener report** in the dashboard's **OpenWebRX+ bridge**
panel before and after the [two-radio test](field-checklist.md#3-keep-an-openwebrx-listener-connected).
The download reads the last 32 bridge decisions from memory via
`GET /api/openwebrx/continuity.json`. It makes no request to OpenWebRX+.
Leave **Sync now** alone during the test, as it overrides a hold.

| Step | Expected evidence |
| --- | --- |
| Keep listening on A and free B | `live_request_ok` and no restart event. Confirm that audio on A continues. |
| Start B again while listening | `hold_started` with a positive listener count. A missed poll produces `metrics_lost` without resetting the deadline. |
| Leave A, or wait out the hold in a separate test | `listeners_left` or `hold_expired`, then one `restart_requested` for systemd or `restart_command_ok` for a successful direct command. |

The report records sequence numbers, elapsed milliseconds since the bridge
started, listener counts and event names. It omits radio identities, addresses,
paths, commands and credentials. Check `demo` and `truncated` before comparing
results. A controller restart clears the history. Verify actual restarts in
the service journal and check audio separately. A successful request alone
cannot establish listener continuity.

## Why a restart, not a live reload

Checked in the OpenWebRX+ source (luarvique/openwebrx `master` and
jketterl/openwebrx `develop`, December 2026; `owrx/config/dynamic.py` is the
same in both):

- `settings.json` is read once, when OpenWebRX+ first builds its
  configuration (`DynamicConfig.__init__`, through the `Config.get()`
  singleton in `owrx/config/__init__.py`). Nothing watches the file, so a
  change written to disk is ignored until the process restarts.
- Device edits in the web UI do apply without a restart, but only because the
  settings controllers (`owrx/controllers/settings/sdr.py`) change the
  in-memory configuration, which `SdrService`/`MappedSdrSources`
  (`owrx/sdr.py`) observe through property-layer callbacks. The file is
  written afterwards (`Config.store()`), from memory, as a whole.
- Those controllers are HTML form handlers behind an admin login session
  (`/settings/sdr/<id>`, `/settings/newsdr`); a new device gets a random
  UUID, not an id of sdrbox's choosing. There is no settings or reload API.

So sdrbox cannot make a running OpenWebRX+ re-read the device list without
either an OpenWebRX+ admin login driving the web forms or a change upstream.
Removing a device needs only one request with no form (`/settings/deletesdr/<id>`),
which is what the bridge does with its login. Adding one would mean filling
the per-type device and profile forms, under an id OpenWebRX+ picks, which is
too fragile to automate; additions therefore still restart, but wait for
listeners first ([fewer restarts](#fewer-restarts)). Other projects that
manage OpenWebRX+ (Docker images, Ansible roles, the Debian package's
configuration scripts) also write `settings.json` and restart; none we found
reloads devices live.

OpenWebRX+ saves the entire file from memory. Two independent writers have
no shared lock. Avoid editing settings during a switch. With `restart: request`,
success means the bridge wrote the request file. The delayed check verifies
the file on disk and cannot confirm that the container loaded it. If the
device list still differs after a slow restart, finish the edit, check
`journalctl -u sdrbox-openwebrx-restart.service` and press **Sync now**.

## Diagnosing interrupted Airspy reception

Use the [offline log comparison](airspy-report.md) to count Airspy
timeouts near USB events and after recorded profile changes. Keep the
original logs on the host.

Six seconds without a picture at a change of band, with `readStream timeout` in the
log, come from a change of the sample rate: see
[An Airspy that stops for 6 seconds between bands](#an-airspy-that-stops-for-6-seconds-between-bands).

To tell other gaps from a restart by the bridge, use the same receiver, USB port,
gain and sample rate for each baseline. Record the driver, firmware and container
versions. Use one receiver owner at a time.

1. Listen for an hour on one OpenWebRX+ profile at 2.5 MS/s.
2. Repeat for an hour while switching profiles at recorded times. Log each
   profile's sample rate and note whether other listeners disconnect.
3. Stop the OpenWebRX+ station, wait for it to release the radio and run a
   receive-only `sdrdsp` station at the baseline rate for an hour.

Align the UTC timestamps of profile changes, `readStream timeout` messages,
CPU peaks, restart requests and kernel USB events. The following commands
are read-only. Run the final two during the OpenWebRX+ sessions.

```bash
sudo journalctl --utc --since '1 hour ago' -u sdrbox.service -u sdrbox-openwebrx-restart.service
sudo journalctl --utc --since '1 hour ago' -k | grep -Ei 'usb|xhci'
sudo docker logs --timestamps --since 1h openwebrx
sudo docker stats openwebrx
```

Report counts per hour and the duration of listener gaps. Redact device
serials, listener addresses, location and credentials before sharing any
log excerpts. A stream timeout by itself does not identify a USB disconnect.

## Settings in stations.yaml

```yaml
devices:
  airspy:  {match: {driver: airspy}}            # add upconverter: spyverter only if one is fitted
  bladerf: {match: {driver: bladerf}}
stations:
  wide:    {device: airspy, run: openwebrx, profiles: [all]}
  vhf-uhf: {device: bladerf, run: openwebrx, profiles: [ham, satellite]}

openwebrx:
  settings: /var/lib/openwebrx/settings.json   # the default
  restart: request                             # or a command (string or list); "" never restarts
  debounce: 2                                               # seconds of quiet before writing
  url: http://127.0.0.1:8073                                # where OpenWebRX+ answers (listener count, live removal)
  hold: 10m                                                 # wait this long at most for listeners to leave; 0 never waits
  # login: {user: sdrbox, password_file: /etc/sdrbox/openwebrx-login}   # the default when that file exists; false: never
  profiles:
    2m: {start_freq: 145.6M}                                # change one field of a built-in profile
    club-net: {name: "Club net 145.375", low: 145.3M, high: 145.45M,
               start_freq: 145.375M, start_mod: nfm, tuning_step: 12500, group: ham}
```

`sdrbox serve --openwebrx-settings FILE` overrides the path;
`--no-openwebrx-bridge` turns the bridge off.

A station's `direct_sampling` (or the one in the device's `options`) becomes
the OpenWebRX+ field of the same name.
`bias_tee` (on the station, or on the device as `bias_tee:` or the old
`options: {biastee: true}`) becomes OpenWebRX+'s `bias_tee` field; on an
Airspy or a HackRF it is written as `false` when off, so a port an earlier
job left powered is switched off. OpenWebRX+ has no bias tee switch for the
bladeRF: the bridge refuses `bias_tee: true` there ([bias-tee.md](bias-tee.md)).
Other device `options` (for example `xb200: auto`) are added to the SoapySDR
device string.

### Gain

`gain:` and `gain_stages:` on the station become OpenWebRX+'s `rf_gain`. They
mean the same as in every other station ([gain.md](gain.md)): on an Airspy
`gain: 14` is step 14 of the linearity preset, and `gain_stages: {LNA: 32,
VGA: 20, AMP: 0}` sets the stages one by one. An Airspy `gain:` above 21 and
any `gain:` on a HackRF or bladeRF is the overall gain in dB. On a HackRF the LNA
gets its share first and the amplifier [stays off](gain.md#a-hackrfs-gain).

Without either, each band starts at the gain [pinned or tuned](gain.md) for that
radio and band, if there is one. A band without one starts at a gain that
receives something:

| Radio | Start | Why not automatic gain |
| --- | --- | --- |
| RTL-SDR | the tuner's automatic gain | |
| Airspy | linearity step 15 (LNA 9, MIX 6, VGA 11) | It covers LNA and mixer only. The VGA stays where the last program left it, at 0 after power-up, and weak signals are lost |
| HackRF | LNA 40, VGA 28, amplifier off. VGA 16 on the FM band | The HackRF has none, and SoapyHackRF's own start of 32 dB is low for 8 bits ([measured](gain.md#a-hackrfs-gain)) |
| bladeRF | 30 dB | A bladeRF 1 with an FPGA image older than 0.7.0 refuses it, and OpenWebRX+ gives up on the device |

These starts suit most antennas, not all. If strong broadcast stations appear
in the wrong place, lower the gain. `gain: agc` asks for automatic gain anyway
(the HackRF ignores it, with a warning).

To tune a band of a radio that OpenWebRX+ holds, open **Gain** on the dashboard,
enter a frequency of the band, tick **pause the station** and press **Tune now**.
The result reaches OpenWebRX+ like this:

- OpenWebRX+ reads its settings only at a start. A new gain alone restarts it
  when nobody is listening, and looks again every five minutes until then. It
  never cuts off a listener. **Sync now** applies it at once. A change of the
  stations takes the new gains along.
- A band often shows more spectrum than the tuner measured. Such a result only
  counts where it asks for less gain than the start above, because a strong
  station outside the measured part could overload the radio. On an RTL-SDR it is
  not used at all. A pinned gain always counts.
- A gain changed in OpenWebRX+'s own settings page stays, for a band or for the
  whole radio, and the bridge panel names it. Empty the field there to go back
  to the tuned gain. `gain:` in the stations file replaces it.
- `autotune: {prelaunch: off}` leaves every band at the start above, as in the
  other stations.

Tested with simulated radios and a stand-in for OpenWebRX+, not on a real radio.

### Clock error (ppm)

The device's `ppm:` is applied on every radio. OpenWebRX+ corrects an RTL-SDR
or an SDRplay in whole ppm. It has no correction for the Airspy, HackRF and
bladeRF. For those, and for the rest of a ppm, sdrbox moves the tuning of each
band by the error (`lfo_offset`). A radio locked to a GPS clock needs `ppm: 0`.

### Radios on another computer

A radio on an [edge node](raspberry-pi.md) uses OpenWebRX+'s `soapy_remote`
type, which has fewer switches than the local ones:

- Direct sampling can't follow the band, so an RTL-SDR Blog V3 offers no HF.
- The bias tee is set once, when the radio is opened, and only on an Airspy. On
  other radios sdrbox warns you to switch it on at the other computer.
- A SpyVerter can't be powered per band. `bias_tee: true` offers HF only,
  otherwise only the bands above it are offered.

## Profiles

A station's `profiles:` lists band ids, groups or `all`:

```yaml
profiles: [all]                 # every band this radio can receive
profiles: [ham, aviation]       # groups
profiles: [2m, 70cm, airband]   # single bands
```

Groups and `all` keep only the bands the radio really reaches, so a station
never offers a band that only shows noise. A band named on its own that the
radio cannot tune is left out with a warning saying why (the station fails
only if nothing is left). See which radio gets which band:

```bash
sdrbox openwebrx bands                 # every band, and the radios that reach it
sdrbox openwebrx bands airspy hackrf   # just these devices
```

Built-in bands follow the IARU Region 1 band plan (Europe, Africa, the Middle
East) and European allocations, listed by frequency. In the Americas, Asia and
the Pacific, sdrbox changes them to the plan there
([regions.md](regions.md#the-band-plan-itu-regions-1-2-and-3)):

| Group | Bands |
| --- | --- |
| `ham` | `2200m 630m 160m 80m 60m 40m 30m 20m 17m 15m 12m 10m 6m 4m 2m 2m-ssb aprs 70cm 70cm-rpt 23cm 13cm 9cm 6cm` |
| `broadcast` | `lw mw 120m 90m 75m 60m-bc 49m 41m 31m 25m 22m 19m 16m 15m-bc 13m 11m fm-low fm fm-high dab` |
| `aviation` | `hf-aero airband airband-high acars adsb` |
| `marine` | `marine` (VHF channels and AIS) |
| `pmr` | `cb pmr446`, in Switzerland also [`cb-data`](cb-radio.md) |
| `ism` | `ism433 ism868 ism2400 ism5800` |
| `satellite` | `wxsat 2m-sat 70cm-sat lband-wx` |
| `utility` | from the [regions](regions.md#built-in-regions): `radiosonde`, time signals (`dcf77`, `als162`, `msf`, `wwv`...), `wxradio` (US) |

Each band has edges, a start frequency, a start mode and a tuning step.
`aprs`, `acars`, `dab` and `adsb` start with their decoder on. The other
decoders (FT8, AIS, ISM, ...) are chosen in the receiver. An OpenWebRX+ of your
own may lack one of these decoders, and its page then can't open the band: set
`start_mod: nfm` for it under `openwebrx: profiles:`. OpenWebRX+ keeps the
frequency and mode you listen to when the next band also shows that frequency,
so `aprs` opened after `2m` can stay on 145.5 MHz. A profile under `openwebrx:
profiles:` may add `group:` to join a group. For each device sdrbox picks
the smallest of the device's good sample rates that covers the band (at most
10 MS/s, which a small box can still compute waterfalls for). A station's
`rate:` lowers that limit, for a slow computer or network. A band wider
than that is covered around the start frequency, kept inside the band
edges. On a radio that does 10 MS/s, `fm-low`, `fm` and `fm-high` together
cover 87.5-108 MHz (in Brazil `fm-ext` adds the part from 76 MHz), and
`airband` with `airband-high` and `acars` covers 118-137 MHz; an RTL-SDR shows only a part of each. A profile can instead fix
`center` and `rate`. Any other key in a profile (`initial_squelch_level`,
`waterfall_levels`, ...) is copied into OpenWebRX+ as it is.

On a bladeRF and a HackRF, sdrbox tunes beside the frequency a band opens on.
These radios add a constant (a DC offset) at their centre, which hides weak
signals there. Below 8 MS/s a HackRF also shows strong stations from beside the band
([why, and what helps](troubleshooting.md#the-same-station-twice-on-a-hackrf)).
Where the band is narrow enough, the centre sits outside it, else 250 kHz away.
`ism433` samples at 4 MS/s for this. `adsb` needs 2.4 MHz around 1090 MHz, so it
samples at 10 MS/s on a bladeRF and 8 MS/s on a HackRF. That costs processor
time: with `rate: 4M` on the station it is centred on the signal again, with a
shorter range. `dab` stays centred, because a DAB+ signal leaves its middle
empty. `fm-low` fills the whole view and stays centred too. A `center` you set
is kept.

Take your time when browsing many bands. OpenWebRX+ (1.2.134) counts band
changes less than 10 seconds apart, and four or five quick ones in a row make
it treat you as a robot: it bans your address for 12 hours. Restarting the
container lifts the ban. On a receiver that only you can reach, you can turn
this off in OpenWebRX+ under **Settings → General settings**, "Detect and ban
bots trying to connect".

### Treble of broadcast FM

OpenWebRX+ takes the treble of broadcast FM down with 50 µs, as Europe needs it.
Where the country in the stations file uses 75 µs, sdrbox writes
`wfm_deemphasis_tau: 7.5e-05` into its device entries. That wins over the
setting of the same name in the web UI. See
[regions.md](regions.md#broadcast-fm-treble).

### Programme types in North America

FM stations send a number for what they play. North America numbers them in
another way than Europe: 5 is rock there and education here. OpenWebRX+ reads
the European list by default. Where the stations file names the United States,
Canada, Mexico, Puerto Rico or the US Virgin Islands, sdrbox writes
`wfm_rds_rbds: true` into its device entries, which wins over the setting
"Decode USA-specific RBDS information" in the web UI. This was read in the
source of OpenWebRX+ 1.2.134 and not tried with a station.

### An Airspy that stops for 6 seconds between bands

On an Airspy, a change to a band with another sample rate costs about 6 seconds
without a picture ([measured](airspy-report.md)): its driver restarts the stream,
and OpenWebRX+ waits 5 seconds before it opens the radio again. Changes between
bands of the same rate take less than half a second, so one rate for all bands
avoids it. Pick what fits, on the Airspy's station:

| Setting | View | Cost |
| --- | --- | --- |
| nothing | each band in its own width, 2.5 or 10 MS/s | 6 seconds at a change between the two |
| `one_rate: true` | 10 MHz around every band | more processor time and data on USB on narrow bands, and a coarser waterfall there |
| `rate: 2.5M` | 2.5 MHz | FM, airband and 70 cm show only a part of the band |

```yaml
stations:
  wide: {device: airspy, run: openwebrx, profiles: [all], one_rate: true}
```

With `rate:` as well, `one_rate: true` takes the widest rate below it. It works on
every radio, but a HackRF changes its rate without a gap.

Measured with an Airspy R2 and OpenWebRX+ 1.2.133 on an Intel i5 from 2012
(26 December 2026), the same ten changes of band 12 seconds apart:

| | Without | With `one_rate: true` |
| --- | --- | --- |
| New picture after | 6.1 to 6.3 s where the rate changes (7 of 10), else 0.3 s | 0.3 to 0.4 s, all ten |
| `readStream timeout` in the log | 7 | 0 |
| Processor load of the whole computer on 2 m | 6 % | 14 % |
| The same on DAB+, 10 MS/s either way | 16 % | 16 % |

APRS on 144.8 MHz and ACARS on 131.725 MHz were decoded at 10 MS/s. How many messages
the narrower rate would have found was not compared.

### Converters

Only the device decides whether HF goes through a converter:

```yaml
devices:
  airspy: {match: {driver: airspy}, upconverter: spyverter}   # or ham-it-up, or the LO: 120M
```

With an upconverter declared, every band up to 60 MHz gets its own
`lfo_offset` (the LO) and, for a SpyVerter on an Airspy, `bias_tee: true` to
power it; every band above gets `lfo_offset: 0` and `bias_tee: false`, so the
converter is bypassed. A `bias_tee:` in the stations file (an LNA in front
of the SpyVerter) overrides this on every band, with a warning. Switching bands in OpenWebRX+ switches the LO with
it. A station `offset:` on a device that declares no upconverter is ignored
with a warning (it used to put HF bands on an Airspy that could not hear
them). A negative station `offset:` is a downconverter (a dish LNB) and
applies to every band of that station.

| Device | `type` written | `device` written | Rates used | Reaches |
| --- | --- | --- | --- | --- |
| RTL-SDR Blog V3, NooElec NESDR | `rtl_sdr` | the serial, e.g. `00000002` | 1.024, 2.048, 2.4 MS/s | 24 MHz-1.766 GHz; HF on the Blog V3 with `options: {direct_sampling: 2}` on the device (set on the HF bands only) |
| [RTL-SDR Blog V4](https://www.rtl-sdr.com/wp-content/uploads/2024/12/RTLSDR_V4_Datasheet_V_1_0.pdf) | `rtl_sdr` | the serial | 1.024, 2.048, 2.4 MS/s | 500 kHz–1.766 GHz with a V4-compatible driver and direct sampling off |
| Airspy R2 / Mini | `airspy` | `serial=<hex serial>` | R2: 2.5, 10 MS/s. Mini: 3, 6 MS/s with `rate: 6M` on the station | 24 MHz-1.8 GHz; HF only with `upconverter: spyverter` on the device |
| bladeRF x115 | `bladerf` | `serial=...,xb200=auto` | 2, 4, 5, 10 MS/s | 300 MHz-3.8 GHz; down to 60 kHz with the XB-200 (`options: {xb200: auto}`) |
| HackRF + PortaPack | `hackrf` | `serial=...` | 2, 4, 8, 10 MS/s | 1 MHz-6 GHz; usually kept `free` for SDR++ and TX, PortaPack in HackRF mode |
| Airspy HF+ Dual Port / Discovery | `airspyhf` | `serial=...` | 192, 384, 768 kS/s; [others](airspy-hf.md#sample-rates) with `rate:` on the station | 9 kHz–31 MHz and 64–260 MHz |
| SDRplay RSP | `sdrplay` | `serial=...` | 2, 4, 6, 8, 10 MS/s | The bridge allows 1 kHz–2 GHz. Check the [model and input](rf-frontend.md#check-the-receiver-input) before adding bands. |

### Manual HF and VHF stations

On a full Linux box, `sdrbox setup` offers newly detected receivers a manual
station with `profiles: [40m, 20m, 2m]` and `autostart: false`. The station
requires a unique, usable serial. Windows and edge nodes leave the SDRplay
free and give the Airspy HF+ [other work](airspy-hf.md#what-setup-proposes). The V4 keeps the usual RTL decoder assignments on
every platform. Existing stations stay in place. Preview the setup
and, after saving, check one station by its actual name.

```sh
sdrbox setup --dry-run
sdrbox openwebrx render --station airspyhf-web
```

| Default station | Fixed sample rate | Check before starting |
| --- | --- | --- |
| `rtl-v4-web` | 2.4 MS/s | The USB manufacturer and product must be `RTLSDRBlog` and `Blog V4`. Use a V4-compatible librtlsdr in OpenWebRX+. The V4 handles HF internally. |
| `airspyhf-web` | 768 kS/s | Check the SoapyAirspyHF driver and connect the antenna to the appropriate input on the Dual Port. |
| `sdrplay-web` | 2 MS/s | Check the SDRplay API, SoapySDRPlay driver and selected input. The wizard leaves antenna selection to the operator. |

SoapySDRPlay3 can [list several operating modes for one RSPduo](https://github.com/pothosware/SoapySDRPlay3/issues/95).
On a full Linux box, setup offers one manual station when the same serial
has exactly one single-tuner entry (`ST`). The other entries may each
advertise `DT`, `MA` or `MA8` once. Repeated modes, conflicting device
details and a slave entry (`SL`) leave the radio free. If another program
[holds the receiver](https://github.com/pothosware/SoapySDRPlay3/issues/42),
release it before scanning again.

Setup keeps existing stations. If an earlier setup created several entries
for one RSPduo, review their stations before consolidating them. Put
`mode: ST` in both `match` (to select the scan entry) and `options` (to
open it in single-tuner mode). Replace the example serial with your own.

```yaml
devices:
  duo:
    match: {driver: sdrplay, serial: "DUO1", mode: ST}
    options: {mode: ST}
stations:
  duo-web: {device: duo, run: openwebrx, profiles: [40m, 20m, 2m], rate: 2M, one_rate: true, autostart: false}
```

The host and the OpenWebRX+ installation both need the corresponding
drivers. The host gets the Airspy HF+ driver with
[`sdrbox extras install airspy-hf`](airspy-hf.md#install-the-driver), and the SDRplay driver
after you have installed [SDRplay's API service](sdrplay.md#install-the-driver) by hand. The
Airspy One module serves R2 and Mini. For the Blog V4, an older driver
can appear to tune successfully while showing [missing or misplaced signals](https://www.rtl-sdr.com/v4/).
Check the driver loaded by the receiving process before changing gain.

A generic RTL label or an R828D tuner alone cannot identify a V4.
The wizard includes both USB strings in the V4 match so that an offline
preview uses the same limits. Leave `direct_sampling` and `direct_samp` out.
The live `sdrdsp` jobs use the same limits: from 500 kHz on a V4, and the whole range
of an [SDRplay RSP](sdrplay.md). These setup and rendering paths have been
tested with simulated radios. Physical reception and sustained sample rates
remain to be checked on the installed hardware.

The [HF+ Dual Port](https://airspy.com/airspy-hf-plus/) and
[HF+ Discovery](https://airspy.com/airspy-hf-discovery/) share the same
driver. The bridge uses their common tuning ranges, retaining the 9 kHz
lower limit even though the Discovery is rated down to 0.5 kHz. Airspy
reports reduced performance at the upper end of VHF. The bridge checks the
centre frequency after conversion and frequency correction. With `all` or a
group it skips the gap between the two tuners. Naming a profile in the gap
(such as `6m` without a converter) gives a diagnostic. This check does not
guarantee reception across the entire waterfall at a band edge.

An Airspy Mini needs `rate: 6M` (or `3M`) on its station. sdrbox can't tell it
from an R2, and a Mini given an R2's rate keeps its old one without a word: every
frequency on the page is then wrong.

CI checks every band of every radio type above against the pinned OpenWebRX+
(`scripts/ci/owrx-profiles.py`): field names, sample rates, tuning steps, start
modes and device types.

The field names and type names come from the OpenWebRX+ source
(`owrx/source/*.py` and `owrx/config/` in
[luarvique/openwebrx](https://github.com/luarvique/openwebrx)): the mandatory
profile keys are `name`, `center_freq`, `samp_rate`, `start_freq`,
`start_mod` and `tuning_step`, and settings files carry `"version": 8`.

## Sharing a device

Only one program can hold a device. Stop the openwebrx station (or press
"Free" on the dashboard) before using the device in SDR++, SatDump or GNU
Radio; sdrbox then removes it from OpenWebRX+: live when it has an OpenWebRX+
login, otherwise by restarting the container ([fewer restarts](#fewer-restarts)).
