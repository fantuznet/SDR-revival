# Regions: what to receive in which country

The software is meant to work anywhere. A region bundles what changes from
one country to the next for a receiver: the band plan, extra OpenWebRX+
profiles, suggested stations, links to the regulator and short notes on what
may be received and passed on. Several regions can be active at once, because
a receiver near a border hears both sides of it.

```yaml
# stations.yaml
regions: [CH, FR]
licence: {country: CH, callsign: HB9XYZ}    # optional, shown with the TX notes
```

```bash
sdrbox regions                    # known regions, * = active
sdrbox regions CH FR              # notes, links, profiles and suggested stations
sdrbox check                      # validates the regions and the licence too
sdrbox setup --callsign HB9XYZ    # writes both lines for you
sdrbox setup                      # suggests regions for the saved position
```

`GET /api/regions` returns the same for the dashboard and scripts.

## What a region changes

| Part | Effect |
| --- | --- |
| `profiles` | Added to the OpenWebRX+ catalogue, so stations can use them (`profiles: [radiosonde]`). A profile with the name of a built-in one changes only the fields it gives. Your own `openwebrx: profiles:` still win |
| `without` | Built-in profiles that make no sense there, for example PMR446 in America |
| `aprs` | The APRS frequency by country code, `default` for the others |
| `features` | Quick starts of the dashboard with another frequency or name |
| `presets` | Suggested receive stations, shown by `sdrbox regions` |
| `notes`, `links` | What receiving is allowed, and where the rules are |
| `tx` | A note only. Transmit limits are never changed by a region |

## Suggested by setup

When the position of the box is saved (on the dashboard, or as `location:` in
the stations file), `sdrbox setup` suggests regions for it: the country the
position is in, and up to three countries whose border is within 50 km. It
shows them with the reason and asks:

```text
Regions to receive in, from the saved position (docs/regions.md):
  CH    Switzerland, where the position is
  FR    France, 2 km away
  DE    Germany, 2 km away
Receive in CH, FR, DE? [Y/n]
```

- With `--yes` it takes them and prints the same lines.
- A `regions:` list in the file is yours. Setup asks whether to add what is
  missing, and the default is no, also with `--yes`.
- A call with a place in it, `--callsign F/HB9XYZ`, puts that country first. If
  the saved position is in another country, setup says so and does not use it.
- Without a position, `--callsign` or `--country` decide alone.
- A country without a file of its own gets the plan of its ITU Region: a box in
  Toronto gets `ITU2` and `US`. In Europe and Africa that plan is built in, so
  there only the neighbours are suggested.

The outlines of the countries are in the box (`sdrdsp country`, see
[countries.md](countries.md)), so the position is not sent anywhere. The regions
are for receiving. They never change what may be transmitted.

## The band plan: ITU Regions 1, 2 and 3

The built-in profiles are the band plan of Region 1: Europe, Africa, the
Middle East and northern Asia. The first entry of `regions:` decides which plan
the receive side uses. Without `regions:`, the country of `licence:` decides.
In Region 1 nothing changes. Elsewhere `ITU2` or `ITU3` is put under the
regions you named:

| | Region 1 (built in) | `ITU2`, the Americas | `ITU3`, Asia and the Pacific |
| --- | --- | --- | --- |
| 160 m | 1.81-2.0 MHz | 1.8-2.0 | 1.8-2.0 |
| 80 m | 3.5-3.8 MHz | 3.5-4.0 | 3.5-3.9 |
| 40 m | 7.0-7.2 MHz | 7.0-7.3 | 7.0-7.2 |
| 6 m | 50-52 MHz | 50-54 | 50-54 |
| 2 m | 144-146 MHz | 144-148 | 144-148 |
| 70 cm | 430-440 MHz | 420-450 | 430-440 |
| Only there | 4 m, PMR446, 868 MHz | 1.25 m, 33 cm, 902-928 MHz | 915-928 MHz |
| APRS | 144.800 MHz | 144.390, other in AR, BR, UY | 144.800, other in AU, CN, HK, ID, JP, MY, NZ, SG, TH, TW |
| Medium wave steps | 9 kHz | 10 kHz | 9 kHz |
| Airband steps | 8.33 kHz | 25 kHz | 25 kHz |

The plan also reaches the quick starts (APRS, 915 MHz sensors, the calling
channels on 2 m and 70 cm, ACARS), the noise check of the antenna survey, the
band picker of the live spectrum and the band names on the Ham info panel. The
APRS frequency follows the country, so `licence: {country: JP}` alone gives
144.660 MHz.

These edges are for listening. National limits are often narrower: what you
may transmit on comes from the country data in
`sdrdsp/countries/data/`, not from here.

A country without a region file works too. `licence: {country: CA}` is
enough at home. A visitor there names the region: `regions: [ITU2]`.

## Transmitting: licence and place

Receiving regions overlap; a licence does not. Activating FR adds French
receive profiles; it does not let the box transmit under French rules. What
may be sent depends on the licence and on the country the station stands in:
abroad, only what the home licence and the visited country both allow. See
[countries.md](countries.md).

Visitors put the prefix of the country in front of their call. This is what
the built-in files say, from the CEPT recommendations T/R 61-01 (full
licences) and ECC/REC (05)06 (novice licences) and the national rules:

| Code | Visitors with a CEPT licence | CEPT novice licence | How long |
| --- | --- | --- | --- |
| CH | `HB9/` | `HB3/` | up to three months |
| FR | `F/`, on Corsica `TK/` | not recognised | under three months |
| IT | `I/` | not accepted | temporary stays |
| DE | `DL/` | `DO/` | up to three months |
| AT | `OE/` | `OE/` | three months, 100 W |
| ES | `EA/`, `EA6/`, `EA8/`, `EA9/` | needs a temporary authorisation | temporary stays |
| GB | `M/`, `MM/`, `MW/`, `MI/`, `MD/`, `MJ/`, `MU/` | not accepted | under three months |
| LI | `HB0/` | `HB0Y/`, 2 m and 70 cm only | up to three months |
| BE | `ON/` | `ON/` | short stays |
| NL | `PA/` | `PD/` | temporary stays |
| LU | `LX/` | `LX6/` | short stays |
| CA | `VE1/` to `VE9/`, `VO1/`, `VO2/`, `VY0/` to `VY2/`, by province | not accepted | not named; for citizens of the country of the licence |
| AU | `VK/` | not accepted | up to 365 days |
| US | `W6/` and the other districts, `KH6/`, `KL7/`, `KP4/`, `KP2/` | accepted, same prefixes | not for US citizens, residents or FCC licence holders |

## Built-in regions

| Code | Country | Extra profiles | Regulator |
| --- | --- | --- | --- |
| AT | Austria | `radiosonde`, `dcf77` | [Fernmeldebüro](https://www.fb.gv.at) |
| CH | Switzerland | `radiosonde` (MeteoSwiss, Payerne), `dcf77` | [OFCOM (BAKOM)](https://www.bakom.admin.ch) |
| DE | Germany | `radiosonde`, `dcf77`, `freenet`, `cb-de` (80 channels) | [Bundesnetzagentur](https://www.bundesnetzagentur.de) |
| ES | Spain | `radiosonde`, `als162` | [SETSI](https://avance.digital.gob.es) |
| FR | France | `radiosonde` (Meteo-France), `als162` (Allouis time signal) | [ANFR](https://www.anfr.fr), [ARCEP](https://www.arcep.fr) |
| GB | United Kingdom | `radiosonde`, `msf` (Anthorn time signal), `60m` with the UK segments, `cb-uk` | [Ofcom](https://www.ofcom.org.uk) |
| IT | Italy | `radiosonde`, `dcf77` | [MIMIT](https://www.mimit.gov.it) |
| US | United States | `radiosonde`, `wxradio` (NOAA Weather Radio), `wwv`, `wwvb`, `chu`, `60m` with the US channels, `murs`, `frs`, `srd315` | [FCC](https://www.fcc.gov) |
| ITU2 | The Americas | the band plan above, with `1.25m`, `33cm`, `ism915` | that of the country |
| ITU3 | Asia and the Pacific | the band plan above, with `ism915` | that of the country |

## What may be received

Receiving rules differ more than most people think. The notes in the region
files summarise the law to point you to it. They are not legal advice: the
regulator's pages and the law are what count.

| Code | In short | Source |
| --- | --- | --- |
| AT | Listening to, recording or passing on messages of others needs everyone's consent. Heard by accident: do not record or tell | TKG 2021, section 161 |
| CH | Only public traffic may be listened to freely: CB, amateur radio and, as an exception, aeronautical radio. Using or passing on other traffic is an offence | OFCOM; Telecommunications Act, article 50 |
| DE | Only messages for you, for radio amateurs, for the general public or for no particular group. Of all others neither content nor reception may be told | TDDDG, section 5 |
| ES | The secrecy of communications is protected | Constitution, article 18.3; Ley 11/2022, article 106 (15) |
| FR | Intercepting, using or disclosing private correspondence is an offence | Code penal, article 226-15 |
| GB | Using a radio to learn the content, sender or addressee of a message not meant for you is an offence, and so is telling others | Wireless Telegraphy Act 2006, section 48 |
| IT | The amateur bands are free to hear. Conversations of others are protected | Codice delle comunicazioni elettroniche, article 134; Codice penale, article 617 |
| US | Much may be heard (amateur, CB, marine, aviation, unencrypted public safety), but passing on or using what was not meant for you is forbidden | 18 USC 2511(2)(g); 47 USC 605 |

Everywhere: leave pagers, company and public-service radio and phones alone
unless you know that the rules allow it, and check before feeding any decoded
content to a public website.

## Licence country

`licence: country` takes any ISO 3166 code (`CH`, `US`, `JP`...). `sdrbox
check` says so when the code is unknown or when the call sign was issued by
another country. YAML reads a bare `NO` as "false"; sdrbox takes it as Norway.

Call signs are looked up in `sdrbox/src/sdrbox/callprefixes.py`, the ITU table
of call sign series with ISO codes. `F/HB9XYZ` is in France with a Swiss
licence, and `sdrbox setup --callsign F/HB9XYZ` writes just that.

## Adding a region

Copy a built-in file from `sdrbox/src/sdrbox/regions/` (installed under
`/usr/lib/python3/dist-packages/sdrbox/regions/`) to
`/etc/sdrbox/regions/<code>.yaml` and edit it. A local file with the code of
a built-in one replaces it. `$SDRBOX_REGIONS_DIR` points elsewhere for
tests.

```yaml
code: BE
name: Belgium
itu_region: 1
iaru_region: 1
links:
  - [BIPT, regulator, "https://www.bipt.be"]
notes:
  - What may be received and passed on, with the article of the law.
tx: How visitors sign, and whether a novice licence is accepted.
profiles:
  radiosonde: {name: "Radiosondes 400-406 MHz", low: 400M, high: 406M, start_freq: 403M,
               start_mod: nfm, tuning_step: 10000, group: utility}
presets:
  - {name: ADS-B aircraft, freq: 1090M, how: "decoder readsb"}
```

Contributions of new regions are welcome as pull requests. Give the source of
every legal statement in a comment.
