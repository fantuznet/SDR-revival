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
sudo sdrbox fleet share --messages   # may be looked at, and hands out its message log
```

On a Windows PC leave `sudo` out, here and below. It prints a pairing code. On the main box:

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
| `messages` | `true`: keep a copy of [its message log](#one-message-log) here. Left out: no |
| `radios` | `false`: only watched. Left out, or paired with `join --radios`: the main box also uses its radios over SoapyRemote, which needs [its own permission](security.md#soapyremote-exact-peers-only) |

To change or end it:

| Wish | Command |
| --- | --- |
| Allow start and stop, or looking only again | `sudo sdrbox fleet share --control` or `--view` on that box. Pairing again is not needed |
| Use it as a [TDOA node](wireguard.md#3-sdrbox-on-the-node) | `sudo sdrbox fleet share --record` on that box, with `--control` when it should keep that. `--record-only` allows the recordings and nothing else |
| Hand out the [message log](#one-message-log) too | `sudo sdrbox fleet share --messages` on that box, with `--control` or `--record` when it should keep those |
| Stop watching a box | `sudo sdrbox fleet leave attic` on the main box |
| Shut out every box that watches this one | `sudo sdrbox fleet share --off` |
| The same, but go on with a new code | `sudo sdrbox fleet share --new`. Every box paired before must join again with it. `--control` and `--messages` without `--new` keep the code |

The options say everything the key may do: `share --record` after
`share --control` takes starting and stopping away again. Without one of them
`share` prints the code again and changes nothing.

One radio does one job at a time. A **Start** on another box therefore ends
the job that holds the radio there, for example a network watch, and **Stop**
does not bring it back. The page names what ended, so that you can start it
again. A station that shows **ready** has started and opens its radio when
somebody uses it, as `hackrf-web` does.

## Share the radios out over several computers

Install SDR box on every computer that has a radio, let each one do its own decoding, and pair
them. That needs hardly any network, and a computer that is off takes only its own radios with it.
The main box can be any of them.

| Radio | Where it fits best |
| --- | --- |
| Airspy R2 at 10 MS/s | a PC, straight in a port of its own ([two on one PC](hardware.md#two-airspys-on-one-computer)) |
| HackRF, bladeRF, [SDRplay RSP](sdrplay.md) | a PC |
| [Airspy HF+](airspy-hf.md), RTL-SDR | any computer, also a Raspberry Pi. An HF+ belongs far from switching power supplies and monitors, so a small computer near its antenna is a good place |

What works across computers, and what does not:

- The **Fleet** page, its map and the message log show the stations of all of them, whatever the
  radio.
- Each computer plans its own radios. The [network watch](network-watch.md) divides the bands
  between the radios of one computer, not between computers: give each its own bands.
- A computer can [lend its radios](raspberry-pi.md#using-the-pis-radios-from-the-main-box) to
  another over the network. The samples then cross the cable: about 3 MB/s for an HF+, 10 MB/s for
  an RTL-SDR and 40 MB/s for an Airspy R2 at 10 MS/s, a third of a gigabit link.

An HF+ lent over the network was tried with a stand-in driver on one computer only.

## Who trusts whom

A dashboard login opens everything on a box, so handing the main box the
login of every node would make one stolen PC the key to all of them. A
pairing gives it much less:

- **The node decides.** Its *fleet key* opens two things: a report (radios,
  stations, health, the last decodes, load and temperature, and where the
  senders are that it heard in the last hour) and, with
  `--control`, start and stop of the stations already set up there. A station
  with a slash or more than 80 characters in its name is started on the node's own dashboard
  only (`sdrbox check` there [says so](../sdrbox/README.md#names)). A start
  that would cut something short on the node [asks first](radio-plan.md#a-question-before-a-start)
  on the main box. With
  `--record` or `--record-only` it also has the radio of the node's
  `tdoa_node:` section record a few seconds and fetches that file. With
  `--messages` it reads everything the node received and still stores, so also
  the text of pagers and ACARS. It never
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
  stopping stations on a node goes through the main box and its login, and so
  does reading the messages that are kept there.

The code contains the fleet key: treat it like a password, and make a new one
with `--new` if it ended up in the wrong place. Pairing by hand works too, for
a node behind a reverse proxy with a certificate of its own: leave
`dashboard_pin` out and set `dashboard_ca` to its CA file, or neither when the
system trusts it.

## Find boxes on this network

A box can say that it is there when another one looks for boxes. It stays silent until
somebody allows it:

```bash
sudo sdrbox fleet announce on    # on the box that may be found; off again with `off`
sdrbox fleet nearby              # on any other box: who is there?
```

**Look on this network** in the panel **Add a box** does the same as `nearby`. A box answers with its
name, port, version and the fingerprint of its certificate, never with a key or a pairing code.
Everybody on that network can ask, so leave it off on a guest network or at the club if nobody
needs to know that a receiver is there. Being found is not being trusted: pairing still
takes the code of `sudo sdrbox fleet share`.

A paired box that does not answer at its address any more is looked for in the same way, once a
minute. If it is found by its fingerprint, the main box asks it at the new address and says so on its card.

The question goes by multicast DNS (mDNS, port 5353, service `_sdrbox._tcp`), so programs like
`avahi-browse` see the boxes too. It stays within one network: not through a router, a guest WiFi
that keeps its devices apart, or [WireGuard](wireguard.md). There, use names or addresses.

## Boxes at other sites

The main box connects to the node, so the node needs an address that the main
box can reach. Do not forward port 8080 on a router. Use a VPN:
[WireGuard](wireguard.md#1-wireguard-the-pc-as-hub) with the PC as hub works
for nodes behind any router. Then put the VPN address first in the code:

```bash
sudo sdrbox fleet share --host 10.8.0.2
```

### Without a VPN: a box that calls

A box behind a router, for example on a mobile connection, can call the main box instead. Then only the
main box needs an address that can be reached, and one port:

```bash
sudo sdrbox fleet invite cabin --host box.example.org   # on the main box: prints a code
sudo sdrbox fleet call                                  # on the other box: paste it
```

The main box listens on TCP port 8443 (`--port` changes it) while somebody is invited. If it is behind a
router, forward that port to it, and never the one of the dashboard. On this port it takes reports
of invited boxes and nothing else: no dashboard, no login. Whoever else knocks gets the same
answer, "nothing here". The other box knows the main box by the fingerprint in the code
and sends nothing to another machine.

- **Only for looking.** The Fleet page, its health check and its alerts show the box, with
  its radios, stations, plans and newest decodes. Nothing can be started there, and its message
  log and its places on the map stay there. For that, use a VPN.
- It calls every 30 seconds with about 10 kB. After 100 seconds without a call it counts as down.
- `sudo sdrbox fleet invite cabin --off` shuts it out, and the port closes with the last
  invitation. `sudo sdrbox fleet call --off` on the other box ends the calls there.

This ran between programs on one computer so far, not across a real router.

### What it costs the network

A paired node costs the network about 10 kB per question, one question
every 10 seconds. While a map with the other boxes is open it also sends its
places: about 200 bytes for each aircraft, ship or station, at most 65 kB. A
[message log](#one-message-log) adds between 200 bytes and 1 kB for each decode.

## Other boxes on the map

The [Map](traffic-map.md) also shows what the paired boxes heard in the last
hour: aircraft, ships, APRS stations, sensors with a GPS and balloons, with
"attic: adsb" among the receivers in the details. A sender that several boxes hear
is one marker, at its newest place. **Heard by the other boxes (Fleet)** under
**On the map** switches it off.

Each box hands over the newest place of a sender, not its track, and only while
somebody has the map open. The main box keeps these places in memory: they are
not in a look back in time, on the
[touch screen's map](kiosk.md) or in the [3D reception map](reception-3d.md), which
shows what the antennas of one box hear.

## Planned on all boxes

The panel **Planned on all boxes** has a line for every radio of the fleet with the
[runs](radio-plan.md) of the next 24 hours: schedules, satellite passes, bookings and what is left
out because something else has the radio. So a pass that the attic already records need not be
recorded twice. Below the lines stands the same as a list.

Each box plans for its own radios only, and says at most its next 40 runs. A booking is shown as
"a booking": the words that somebody wrote with it stay on that box. A box with an older sdrbox does
not say what it plans, and the panel names it.

## One message log

The main box can keep a copy of what its paired boxes decode, beside its own
messages. It is off for every box until both sides want it:

1. On the other box: `sudo sdrbox fleet share --messages`. No new pairing.
2. On the main box: **Keep its messages** on the box's card of the Fleet page.
   The button needs `serve --allow-edit`. Without it, write `messages: true` into the
   box's line under `remotes:`. The service notices within seconds.

The **Message log** on the Decoders page then has a choice of box: all, this one
or another. The name of the box stands before the station, and the CSV has it in
a column of its own. On the command line: `sdrbox messages search --box attic` or
`--all-boxes`.

Each message keeps the time at which the other box received it. The main box asks
for new ones after each report, so they arrive within some 10 seconds. After an
absence, and the first time, it begins a week back (or at `retention_days`, when
that is less) and works forward, up to 500 messages every 10 seconds. The card says
how many are still to come. A box that restarts, starts a new database or gets an
old backup back loses no message here and brings none twice.

### What another box's messages count for

They are only in the message log, its search and its export. Everything that
describes what *this* box receives leaves them out:

| Part | Another box's messages |
| --- | --- |
| Message log, search, CSV, `sdrbox messages` | yes, with the name of the box. The API gives them only when `box=` asks for them |
| [3D reception map](reception-3d.md), antenna survey | no: they show this box's antennas |
| [Networks across radios](network-watch.md#what-another-box-heard) | only when asked for, for looking: the choice of box in the panel, `sdrbox netwatch show --box attic`, `box=` in the API. Never for the plan of this box's radios |
| [Tracks](tracks.md), fox hunt, sensors, pagers, callsigns, GPS watch, TETRA and DMR panels, touch screen | no |
| Decodes per hour, counts per station and kind, metrics | no. `sdrbox messages stats` lists the other boxes apart |
| [Map](traffic-map.md) | not from the log. It has [places of its own](#other-boxes-on-the-map) for the last hour |
| [Rules and alerts](maintenance.md#rules-react-to-what-the-box-hears), live feed | no: a week of old messages after an absence would set them all off. Give the other box its own rules |
| What this box hands out to others | no: a box hands out only what it received itself, so nothing goes on to a third one or round in a circle |

### Its limits

- 3000 messages a minute from one box. Up to 1 MB for one answer, and 6 seconds to give it.
- All other boxes together may take 500 MB of the message database (`store: {boxes_max_mb:
  500}`, estimated from the length of the messages with their search index). Above that the oldest messages
  of the box with the most are deleted, so a loud box never pushes out the others or
  this box's own messages. Those have [their own limit](../sdrbox/README.md#how-large-it-may-get).
- They go after `retention_days` like the own ones. **Stop keeping its messages** and
  `fleet leave` only end the copying.
- A box that is paired again under another name counts as another box: its last week
  comes once more, under the new name.
- The details of a message longer than 32 kB stay on the other box. Its time, station and
  sender still come. Up to version 0.24.0 the limit was 8 kB, and a main box of that age
  leaves out a longer message of a newer box altogether. So update the main box first.
- Recordings replayed on the other box are not handed out.
- A message that is not readable, or dated more than 5 minutes in the future, is
  left out and counted on the card. When the clocks of both boxes are more than a
  minute apart, its messages wait until they agree.
- When an answer makes no sense or does not come, the main box asks again after 30 seconds, then
  less and less often, up to every 15 minutes. After three times it is a warning in the
  health check.
- A box with an older sdrbox says **cannot hand out its message log** on its card and works
  as before. One that is not shared with `--messages` says **message log not shared**.

An older sdrbox that opens the database again after a downgrade does not see the
messages of other boxes and does not delete them. But it does not know the two
settings: take `messages:` out of the stations file before you go back, or it stops with
"unknown key(s) messages". A box that was shared with `--messages` has to be shared and
paired again.

## Which version a box runs

Each box's version is on its card. One with an older sdrbox than the main box is
marked **Older than this box**; `sdrbox fleet status` says so too. It is no fault
for the health check. The boxes only compare with each other, so a fleet whose
boxes are all equally old says nothing, unless the main box may
[ask once a day for a new version](privacy.md#a-new-version). Then every box with an older
one says "0.30.0 is out". Update each box on its own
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
- Copies of message logs have [limits of their own](#its-limits).
- A Windows PC tells neither its temperature nor its load.
- Tried on a real network with two boxes, a Windows PC that watches a Debian PC: pairing, what
  the card shows, and the message log. A week with 17,000 messages came over in ten minutes, and
  new ones were there after 5 to 11 seconds. Not yet tried with real Pis or over WireGuard
  ([#349](https://github.com/fantuznet/SDR-revival/issues/349)).
