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
- **Quiet** — a radio listened on that frequency after the station had been silent
  for `quiet_after` seconds, and did not hear it. This is the one that raises an alert.
- **Nobody listening** — no radio has listened there since the station was last
  heard, so silence says nothing. This never alerts.
- **Not heard yet** — a radio listens there, but the station was never heard. This
  does not alert either: check the frequency and the antenna. **Listening** is the
  same for one that was heard, and is not silent for long enough yet.

Quiet stays quiet until the station is **heard again**. It does not go away with
time, and not because the radio left, the network watch was stopped or the box was
restarted: the panel then says "quiet, no radio there now". A channel that a network
only announces, on another frequency, does not count as heard.

A weak station that comes and goes with the weather gives an alert each time. Watch
those that the box hears well, or make `quiet_after` longer.

The **error rate** is the share of the signalling the box could not read (its
check sums failed); the **load** is the share of the time slots that carried a
call or data while a radio listened there.

## Alerts

A quiet station becomes a health problem, so the box's existing alerts go out
(ntfy, webhook or e-mail; see [maintenance.md](maintenance.md) for the `alerts:`
section). When the station is heard again the alert resolves by itself.
Without an `alerts:` section the state is still shown on the panel, just not
sent anywhere.

## From the command line

```sh
sudo sdrbox stationwatch show                  # the watched stations and their state
sudo sdrbox stationwatch add dmr 439.1M --name "Home repeater"
sudo sdrbox stationwatch add tetra 420.1125M
sudo sdrbox stationwatch remove dmr:439100000  # the id: last column of show
```

These change the list of the running dashboard, at once and without a restart. It is
`/var/lib/sdrbox/stationwatch.json`, belongs to the dashboard's user, and `sdrbox backup`
takes it along. Hence the `sudo`: without it the command says that it may not, and
changes nothing. To look only, membership in the group `plugdev` is enough. On Windows
there is no `sudo` and none is needed.

Version 0.25.1 wrote the stations of a command without `sudo` to
`~/.local/share/sdrbox/stationwatch.json`, which no dashboard reads. Add them again with
`sudo`, then delete that file.

`show --json` prints the same for a script. `--file` uses another list: give the same
one to `sdrbox serve --stationwatch-file`.

If the list cannot be read, the panel and the health check say so. The demo
(`--simulate demo`) has three made-up stations of its own and never writes the list.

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
the panel can add to or remove from it if the dashboard was started with
`--allow-edit`. A new box is not: use the command above, or change the service as
described under [Editing stations](dashboard.md#editing-stations).
