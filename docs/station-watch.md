# Station watch

The network watch (see [network-watch.md](network-watch.md)) hears every DMR,
TETRA and TETRAPOL channel the radios cover. The **station watch** is the short
list on top of it: the cells and repeaters you want kept an eye on. For each
one it shows whether it is on the air now, on which level, with how many errors,
how busy it is, and when it was last heard, and it tells you when one goes quiet.

It is on the **Decoders** page, under "Networks across radios". It reads the same
combined view, so it needs the network watch to be running. Receive only: it
never decodes voice or messages and never reads who is talking.

## What a station's state means

- **On air** — heard within the last `quiet_after` seconds (10 minutes by default).
- **Quiet** — a radio has been listening on that frequency since at least
  `quiet_after` seconds after the station was last heard, and has not heard it. A
  station simply not looked at since it was last heard is not counted quiet (no
  radio has had the chance to miss it). This is the one that raises an alert.
- **Nobody listening** — no radio is covering that frequency now, or none has come
  back to it since the station was last heard, so silence says nothing. This never
  alerts.

The **error rate** is the share of the signalling the box could not read (its
check sums failed); the **load** is the share of the time slots that carried a
call or data while a radio listened there.

## Alerts

A quiet station becomes a health problem, so the box's existing alerts go out
(ntfy, webhook or e-mail; see [maintenance.md](maintenance.md) for the `alerts:`
section). When the station comes back on the air the alert resolves by itself.
Without an `alerts:` section the state is still shown on the panel, just not
sent anywhere.

## From the command line

```sh
sdrbox stationwatch show                       # the watched stations and their state
sdrbox stationwatch add dmr 439.1M --name "Home repeater"
sdrbox stationwatch add tetra 420.1125M
sdrbox stationwatch remove dmr:439100000       # the id from stationwatch show
```

`sdrbox stationwatch show --json` prints the same for a script. The list is kept
in `/var/lib/sdrbox/stationwatch.json` and is taken along by `sdrbox backup`.

## In the stations file

The list can also be seeded from the stations file, together with how long a
station may be silent before it counts as quiet:

```yaml
stationwatch:
  quiet_after: 600            # seconds
  stations:
    - {system: dmr, freq: 439.1M, name: Home repeater}
    - {system: tetra, freq: 420.1125M}
```

Stations added from the stations file and from the panel live in the same list;
the panel can add to or remove from it (start `sdrbox serve --allow-edit`).
