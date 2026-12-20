# Regions: listening in more than one country

The box sits a kilometre from the French border, and the software is meant
to work anywhere. A region bundles what changes from one country to the
next for a receiver: extra OpenWebRX+ profiles, suggested stations, links to
the regulator and short notes on what may be received and passed on.
Several regions can be active at once, because a receiver hears both sides
of a border.

```yaml
# stations.yaml
regions: [CH, FR]
licence: {country: CH, callsign: HB9GUS}    # optional, shown with the TX notes
```

```bash
sdrbox regions          # known regions, * = active
sdrbox regions CH FR    # notes, links, profiles and suggested stations
sdrbox check            # validates the regions too
```

`GET /api/regions` returns the same for the dashboard and scripts.

## What a region changes

| Part | Effect |
| --- | --- |
| `profiles` | Added to the OpenWebRX+ catalogue, so stations can use them (`profiles: [radiosonde]`). Your own `openwebrx: profiles:` still win |
| `presets` | Suggested receive stations, shown by `sdrbox regions` |
| `notes`, `links` | What receiving is allowed, and where the rules are |
| `tx` | A note only. Transmit limits are never changed by a region |

## Transmitting stays with the licence

Receiving regions overlap; a licence does not. `sdrdsp tx-test` and the TX
flowgraphs only use `/etc/sdrdsp/tx-bands.toml` (from
`config/tx-bands.example.toml`), written for the country that issued your
licence, and that file can only narrow the built-in allocations of the
licence it names (`licence = "CH-HB9"`, see
[transmit.md](transmit.md#limits)). Activating FR adds French receive
profiles; it does not let the box transmit under French rules. Operating from France on a Swiss licence
falls under CEPT T/R 61-01 (call `F/HB9GUS`) for visits, which is a matter
for you, not for the software.

## Built-in regions

| Code | Country | Extra profiles | Regulator |
| --- | --- | --- | --- |
| CH | Switzerland | `radiosonde` (MeteoSwiss, Payerne), `dcf77` | [OFCOM (BAKOM)](https://www.bakom.admin.ch) |
| FR | France | `radiosonde` (Meteo-France), `als162` (Allouis time signal) | [ANFR](https://www.anfr.fr), [ARCEP](https://www.arcep.fr) |

Both are in ITU and IARU Region 1, so the amateur band plan in sdrbox's
built-in profiles applies to both. The notes in the region files summarise
the rules to point you to them. They are not legal advice: the regulator's
pages and the law are what count.

In short, for both countries: receiving needs no licence, but traffic that
is not meant for the public (pagers, company and public-service radio,
phones) is protected, and decoding, using or passing on its content is
not allowed. Broadcast, amateur radio, weather satellites, radiosondes, time
signals and ADS-B are sent for anyone to receive. Check before feeding any
decoded content to a public website.

## Adding a region

Copy a built-in file from `sdrbox/src/sdrbox/regions/` (installed under
`/usr/lib/python3/dist-packages/sdrbox/regions/`) to
`/etc/sdrbox/regions/<code>.yaml` and edit it. A local file with the code of
a built-in one replaces it. `$SDRBOX_REGIONS_DIR` points elsewhere for
tests.

```yaml
code: DE
name: Germany
itu_region: 1
iaru_region: 1
links:
  - [BNetzA, regulator, "https://www.bundesnetzagentur.de"]
notes:
  - Receiving needs no licence; ...
tx: TX limits follow your licence country (tx-bands.toml).
profiles:
  radiosonde: {name: "Radiosondes (DWD)", low: 400M, high: 406M, start_freq: 403M,
               start_mod: nfm, tuning_step: 10000}
presets:
  - {name: ADS-B aircraft, freq: 1090M, how: "decoder readsb"}
```

Contributions of new regions are welcome as pull requests.
