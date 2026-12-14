# The dashboard

`sdrbox serve` runs the stations and serves one page at `http://<box>:8080`:
the receivers, the stations, health, decodes, the message log, schedules and
the OpenWebRX+ bridge.

![dashboard](img/sdrbox-dashboard.png)

Try it in a browser without installing anything: the
[dashboard replay](https://fantuznet.github.io/sdr-revival/dashboard/) on
the demo website is this page fed a recording of
`sdrbox serve --simulate demo` ([how it is built](demo-site.md)).

## Live updates

The page keeps one connection open to `/api/events` (server-sent events) and
redraws when something changes: a station starts or stops, a job restarts, a
decode arrives. The header shows **live**. When a proxy or browser cannot keep
the stream open, the page falls back to asking every 2 seconds and the
header shows **polling**.

## WSPR and APRS panel

The **WSPR and APRS** panel reads the decoders' logs: WSPR spots per band
(farthest path, best km per watt, day/night/greyline paths) and the latest
spots from wsprd or WSJT-X, and the APRS stations Dire Wolf heard, with
distance, direct or digipeated, weather, and a polar plot around the
antenna. Point it at the logs and your position at start-up (kept in the
service's settings, never in the repository):

```sh
sdrbox serve --wspr-log /var/lib/sdrbox/wspr/ALL_WSPR.TXT --wspr-locator AA00aa \
  --aprs-log /var/lib/sdrbox/aprs/packets.log --radio-home 46.5:7.0
```

The same data is at `GET /api/radiolog`. Decoding uses the sdrdsp package;
details in [inventions.md](inventions.md#wspr).

## Job logs

Every station that runs a program has a **Log** button. It shows the last
lines the program printed (its command line and state on top), updated with
the page. The same lines come from
`GET /api/stations/<name>/log?lines=200`.

## Editing stations

With editing on, the Stations panel gets **Add station** and an **Edit**
button per row: device, job, frequency, sample rate, gain, decoder,
OpenWebRX+ profiles, start at boot, and any other keys as `key: value` lines.

- Each change is checked like `sdrbox check`, and against the schedules (a
  station a schedule uses cannot be deleted). A refused change writes nothing
  and the dialog shows why.
- The old file is copied to the backup folder first
  (`/var/lib/sdrbox/backups/stations.yaml.<time>.bak`). Comments in the file
  are not kept by a dashboard edit; the backup has them.
- Only the changed station restarts; the others keep running.
- `args:` (extra command-line arguments) cannot be set from the page; edit
  the file for those. Existing `args` are kept.

Editing is off by default. To turn it on for the packaged service:

```bash
sudo sdrbox token                                   # a login first (below)
echo 'SDRBOX_ARGS=--allow-edit' | sudo tee /etc/default/sdrbox
sudo chgrp plugdev /etc/sdrbox/stations.yaml && sudo chmod g+w /etc/sdrbox/stations.yaml
sudo systemctl restart sdrbox
```

The service runs as user `sdr` in group plugdev, so the file must be
writable by that group. sdrbox warns at start when editing is on without a
token.

## Login token

Without a token the dashboard is open to anyone who can reach port 8080 (keep
it on your LAN). With a token, the page asks for it once per browser and
keeps a login cookie for 30 days.

```bash
sudo sdrbox token               # writes /etc/sdrbox/token (root:plugdev, 0640), prints it
sudo systemctl restart sdrbox
```

sdrbox reads `/etc/sdrbox/token` at start (`--token-file` to use another);
an absent or empty file means no login. Scripts send the token as a header:

```bash
curl -H "Authorization: Bearer $(sudo cat /etc/sdrbox/token)" http://box:8080/api/status
```

**Log out** in the header ends the browser's login. A new token (run
`sudo sdrbox token` again and restart) logs every browser out. Every request
that changes something also needs the header `X-Sdrbox: 1`, so other web
pages open in a LAN browser cannot drive the dashboard.

## API

| Request | What it does |
| --- | --- |
| `GET /api/status` | devices, stations, health, extension data, `editable` |
| `GET /api/events` | server-sent events: `status` with `{status, feed}` when either changes |
| `GET /api/feed?station=&limit=` | newest decodes first |
| `GET /api/stations/{name}/log?lines=` | the job's last output lines |
| `POST /api/stations/{name}/start` / `stop` | start or stop a station |
| `POST /api/devices/{name}/free` | stop everything on a device (for SDR++ or GNU Radio) |
| `POST /api/refresh` | rescan USB |
| `GET` / `POST /api/health` | health results / run the checks now |
| `GET /api/config` | the stations as written in the file, devices, whether editing is possible and why not |
| `PUT /api/stations/{name}` | add or change a station: `{"station": {...}, "rename_from": "old"}` |
| `DELETE /api/stations/{name}` | delete a station |
| `GET /api/auth`, `POST /api/login`, `POST /api/logout` | login state, log in with `{"token": ...}`, log out |
| `GET /api/calibration` | clock history and drift per radio, antenna ranking ([calibration](calibration.md)) |
| `GET /api/tdoa?last=` | TDOA nodes, references, hunt state and the latest fixes ([TDOA](tdoa.md#hunt-mode-and-the-live-map)) |
| `POST /api/tdoa/hunt?on=true` / `false`, `POST /api/tdoa/run` | start or stop hunt mode, one fix now |
| `GET /api/tdoa/nodes` | each TDOA node: how it records, reachable, round trip, clock offset, radio state |
| `GET /api/tdoa-node`, `POST /api/tdoa-node/record`, `GET`/`DELETE /api/tdoa-node/record/{id}` | on a remote TDOA node: record at an agreed time, fetch the file ([WireGuard](wireguard.md)) |

Messages, schedules and the OpenWebRX+ bridge add their own routes; see
[sdrbox/README.md](../sdrbox/README.md#api). Interactive docs at `/docs`.

## Diagnostics: `sdrbox doctor`

```bash
sudo sdrbox doctor              # sdrbox-doctor-<host>-<time>.md in the current folder
sdrbox doctor --stdout | less
```

One Markdown report, read-only (it starts, stops, flashes and transmits
nothing): OS and kernel, memory and disks, `lsusb` and `lsusb -t`, the usbfs
limit, `SoapySDRUtil --info` and `--find`, `rtl_test -t`, `airspy_info`,
`hackrf_info`, `bladeRF-cli`, kernel modules that grab SDRs, USB lines of the
kernel log, sdrbox and package versions, service state and log, containers,
time sync, the health log and the stations file (checked). Missing tools are
listed in the summary at the top. Tokens and passwords are redacted. Run it
with sudo for the kernel log.
