# Several boxes on one page

The dashboard's **Fleet** page (`/fleet`) shows this box and every other
sdrbox paired with it: the PC, a Pi in the attic, a node at the club. For
each one it shows whether it answers, its health, radios, stations and newest
decodes. Stations can be started and stopped from there on the boxes that
allow it.

![The Fleet page with three boxes next to the main one](img/dashboard-fleet.png)

Every box keeps working on its own. The main box only asks the others how
they are, so nothing stops when it is off, and any box can be a main box for
others.

To look at the page without a second computer, run
`sdrbox --simulate demo serve`: it adds three made-up boxes until the
stations file names real ones.

## Pair a box

Both boxes need this version of sdrbox and the packaged service, which serves
the dashboard over HTTPS. On the box to be watched, for example the Pi:

```bash
sudo sdrbox fleet share              # may be looked at
sudo sdrbox fleet share --control    # its stations may also be started and stopped
sudo sdrbox fleet share --record     # may be looked at, and records for TDOA runs
```

It prints a pairing code. On the main box:

```bash
sudo sdrbox fleet join               # asks for the code
sudo sdrbox fleet join --name attic  # another name than its host name
```

The box is on the Fleet page a few seconds later; no restart is needed.
`sdrbox fleet status` asks every paired box from the command line and ends
with exit code 1 when one does not answer or has a failed health check.

`join` adds one line to `remotes:` in `/etc/sdrbox/stations.yaml`, the same
list that [lends a Pi's radios](raspberry-pi.md#using-the-pis-radios-from-the-main-box)
to the main box, and keeps the rest of the file as it is:

```yaml
remotes:
  attic: {host: attic-pi.local, dashboard_pin: 0460…1172, key_file: /etc/sdrbox/fleet/attic.key, radios: false}
```

| Key | Meaning |
| --- | --- |
| `host`, `dashboard` | its address, and the port when it is not 8080 |
| `dashboard_pin` | which machine it is: the SHA-256 of its certificate's public key |
| `key_file` | the fleet key it gave this box |
| `radios` | `false`: only watched. Left out, or paired with `join --radios`: the main box also uses its radios over SoapyRemote, which needs [its own permission](security.md#soapyremote-exact-peers-only) |

To change or end it:

| Wish | Command |
| --- | --- |
| Allow start and stop, or looking only again | `sudo sdrbox fleet share --control` or `--view` on that box. Pairing again is not needed |
| Use it as a [TDOA node](wireguard.md#3-sdrbox-on-the-node) | `sudo sdrbox fleet share --record` on that box, with `--control` when it should keep that. `--record-only` allows the recordings and nothing else |
| Stop watching a box | `sudo sdrbox fleet leave attic` on the main box |
| Shut out every box that watches this one | `sudo sdrbox fleet share --off` |
| The same, but go on with a new code | `sudo sdrbox fleet share --new` |

The options say everything the key may do: `share --record` after
`share --control` takes starting and stopping away again. Without one of them
`share` prints the code again and changes nothing.

## Who trusts whom

A dashboard login opens everything on a box, so handing the main box the
login of every node would make one stolen PC the key to all of them. A
pairing gives it much less:

- **The node decides.** Its *fleet key* opens two things: a report (radios,
  stations, health, the last decodes, load and temperature, and where the
  senders are that it heard in the last hour) and, with
  `--control`, start and stop of the stations already set up there. A station
  with a slash in its name is started on the node's own dashboard only. With
  `--record` or `--record-only` it also has the radio of the node's
  `tdoa_node:` section record a few seconds and fetches that file. It never
  opens settings, other files or recordings, the log-in, or anything that
  transmits.
  The permission is stored on the node only (`/etc/sdrbox/fleet.key`), so the
  main box cannot widen it.
- **The main box knows the node by its key pair.** The code carries the
  fingerprint of the node's certificate key. Every connection is checked
  against it before the fleet key is sent; another machine at that address
  gets nothing. The node renews its certificate each year with the same key,
  and its address may change: the pairing stays.
- **A report is only data.** The main box takes the fields it knows, cuts
  them to size and shows them as text. It never loads a page or a script from
  another box: **Open** is a plain link to that box's own dashboard, with its
  own login. Cockpit, which showed several machines inside one page, now
  [advises against it](https://docs.cockpit-project.org/cockpit-guide/362/guide/multi-host.html)
  because the browser cannot keep their code apart.
- **Who is logged in on the main box can use the pairings.** Starting and
  stopping stations on a node goes through the main box and its login.

The code contains the fleet key: treat it like a password, and make a new one
with `--new` if it ended up in the wrong place. Pairing by hand works too, for
a node behind a reverse proxy with a certificate of its own: leave
`dashboard_pin` out and set `dashboard_ca` to its CA file, or neither when the
system trusts it.

## Boxes at other sites

The main box connects to the node, so the node needs an address that the main
box can reach. Do not forward port 8080 on a router. Use a VPN:
[WireGuard](wireguard.md#1-wireguard-the-pc-as-hub) with the PC as hub works
for nodes behind any router. Then put the VPN address first in the code:

```bash
sudo sdrbox fleet share --host 10.8.0.2
```

A paired node costs the network about 10 kB per question, one question
every 10 seconds. While a map with the other boxes is open it also sends its
places: about 200 bytes for each aircraft, ship or station, at most 65 kB.

## Other boxes on the map

The [Map](traffic-map.md) also shows what the paired boxes heard in the last
hour: aircraft, ships, APRS stations, sensors with a GPS and balloons, with
"attic: adsb" among the receivers in the details. A sender that several boxes hear
is one marker, at its newest place. **Heard by the other boxes (Fleet)** under
**On the map** switches it off.

Each box hands over the newest place of a sender, not its track, and only while
somebody has the map open. The main box keeps these places in memory: they are
not in its message store, in a look back in time, on the
[touch screen's map](kiosk.md) or in the [3D reception map](reception-3d.md), which
shows what the antennas of one box hear.

## Which version a box runs

Each box's version is on its card. One with an older sdrbox than the main box is
marked **Older than this box**; `sdrbox fleet status` says so too. The boxes
only compare with each other: nothing asks the internet for a new release, and
it is no fault for the health check. Update each box on its own
([packages](install.md#update-to-the-next-stable-release),
[Raspberry Pi](raspberry-pi.md#updates)).

## What the states mean

| State | Meaning | What to do |
| --- | --- | --- |
| **up** | answered within the last seconds | |
| **late** | missed an answer less than a minute ago | wait |
| **down** | no answer for a minute | power, network, `systemctl status sdrbox` there. What it said last stays on the page, dimmed |
| **key refused** | the node made a new key or is not shared any more | `fleet share` there, `fleet join` here |
| **another machine** | the machine at that address has another key pair | if you set the node up again, pair it again. If not, find out what answers there |
| **needs an update** | its sdrbox is too old for the Fleet page | update it |
| **TDOA recordings only** | shared with `--record-only`: it answers, but has no report | |
| **not paired** | in `remotes:` without a fleet key | pair it, or leave it if only its radios matter |
| **pairing incomplete** | its key file is missing or unreadable | `fleet join` again |

A node's clock is compared with this box's at every answer. More than 2
seconds apart is a warning, and its decodes are then sorted by this box's
clock.

## Health, alerts and metrics

Each paired box is a row in the main box's health check, `box:attic`, with
the worst finding of that box. So the [alerts](maintenance.md#alerts) of the
main box also report a node that went down, which the node itself cannot do.
A box never passes on what it knows of others, so two boxes may watch each
other.

[Prometheus](monitoring.md#prometheus-and-grafana) gets
`sdrbox_fleet_box_up`, `sdrbox_fleet_stations_running` and
`sdrbox_fleet_health_problems` with a `box` label.

## Limits

- 32 boxes, 32 radios and 64 stations per box, and the last 20 decodes of
  each.
- For the map, the newest places of each box: at most 300, and 100 of a kind.
- Settings, stations files and updates stay on each box: use **Open**.
- Decodes from other boxes are listed and mapped, not stored here
  ([#351](https://github.com/fantuznet/SDR-revival/issues/351)).
- Tested with several sdrbox processes and simulated radios, over real HTTPS
  connections. Not yet tried with real Pis on a real network
  ([#349](https://github.com/fantuznet/SDR-revival/issues/349)).
