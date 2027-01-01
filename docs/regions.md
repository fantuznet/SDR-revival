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

## Whose frequencies count

Most of what follows depends on one country. The dashboard, `sdrbox` and
`sdrdsp` by hand find it in the same way, and the first that says something
counts:

1. **The first entry of `regions:`.** That is your word. `regions: [CH]` keeps
   the Swiss plan on a box in Tokyo. A whole region such as `ITU2` leaves the
   country open: then the position, or else the licence, says it, if that country
   lies in the region.
2. **The saved position:** the country it is in, and at sea the nearest one, up
   to 300 km away. The outlines are in the box (`sdrdsp country`), so nothing is
   sent anywhere.
3. **The country of `licence:`.**

Without any of them it is the plan of Region 1. A Swiss box in Tokyo with its
position saved and no `regions:` listens on the Japanese frequencies, though
its licence is Swiss. It is one country for the whole box, also for radios on
edge nodes.

`sdrbox regions` says which country it is and why. So does the Ham info panel,
under the position. If sdrdsp cannot say which country the position is in, the
licence decides, and both places say what went wrong.

**When a change counts.** Moving a running box changes no frequency and
restarts nothing. After you save another position, the quick starts, the bands
of OpenWebRX+, the TX guard and the finder of FM stations stay with the country
the box had when sdrbox started, and the dashboard says so. Restart the suite
(**Restart SDR box suite** on the Ham info panel) and the new country counts.
What may be transmitted follows the new position at once, as always
([countries.md](countries.md)).

`regions:` and `licence:` are read again when sdrbox starts, and when the
dashboard saves something into the stations file. In the second case the bands of
OpenWebRX+ change at once, which can restart it. Other stations go on as they are.

A band that a station names stays, also where the country does not have it.
With `profiles: [pmr446]` in Tokyo OpenWebRX+ still gets that profile, and
sdrbox warns. Groups such as `pmr` and `all` have only what is there.

The country of `licence:` also decides whether the dashboard says km or miles.
`units: km` or `units: miles` in the same file changes that, see
[dashboard.md](dashboard.md#kilometres-or-miles).

## What a region changes

| Part | Effect |
| --- | --- |
| `profiles` | Added to the OpenWebRX+ catalogue, so stations can use them (`profiles: [radiosonde]`). A profile with the name of a built-in one changes only the fields it gives. Your own `openwebrx: profiles:` still win |
| `without` | A list of built-in profiles that make no sense there, for example PMR446 in America |
| `aprs` | The APRS frequency by country code, `default` for the others |
| `deemphasis` | The treble of broadcast FM, 50 or 75 µs, by country code in the same way |
| `rbds` | A list of country codes whose FM stations use the American programme types of RDS. OpenWebRX+ [is told so](openwebrx-devices.md#programme-types-in-north-america) |
| `sensors` | The licence-free band for sensors below 1 GHz by country code: `low`, `high` and `freq`, where to listen first. It sets the ISM profile and the two quick starts for sensors |
| `features` | Quick starts of the dashboard with another frequency or name. `null` takes one away, `never:` with a reason keeps it in the menu and says why it cannot work |
| `countries` | For one country of a region, by country code: quick starts as in `features`, and `without:` and `profiles:` as above. [An example](#one-country-of-a-region) |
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
Middle East and northern Asia. The country [whose frequencies
count](#whose-frequencies-count) decides which plan the receive side uses.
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
| Only there | 4 m, 868 MHz | 1.25 m, 33 cm, 902-928 MHz | a sensor band per country, [below](#sensors-in-asia-and-the-pacific) |
| PMR446 | yes, made for Europe | no | yes, but not in Australia, China, Japan and New Zealand |
| FM broadcast | 87.5-108 MHz | 87.5-108, Brazil 76-108 | 87-108, Japan 76-99 |
| APRS | 144.800 MHz | 144.390, other in AR, BR, UY | 144.800, other in AU, CN, HK, ID, JP, MY, NZ, SG, TH, TW |
| Medium wave steps | 9 kHz | 10 kHz | 9 kHz |
| Airband steps | 8.33 kHz | 25 kHz | 25 kHz |

The plan also reaches the quick starts (APRS, sensors below 1 GHz, the calling
channels on 2 m and 70 cm, ACARS, [the experiments](inventions.md#in-another-country)),
the noise check of the antenna survey, the
band picker of the live spectrum, the band names on the Ham info panel, the
finder of FM stations and the [gain](gain.md) kept for each band. The
APRS frequency follows the country, so `licence: {country: JP}` or a position in
Japan gives 144.660 MHz.

These edges are for listening. National limits are often narrower: what you
may transmit on comes from the country data in
`sdrdsp/countries/data/`, not from here.

The FM bands and the countries without PMR446 are also in `sdrdsp`, with their
sources (`sdrdsp/broadcastbands.py`, `sdrdsp/localbands.py`). Tests keep both
sides equal. In Asia and the Pacific PMR446 is taken away only where a source
names other handhelds. It exists in India and Vietnam, and for the other
countries nobody here knows, so they keep it.

A country without a region file works too. A position in Canada is enough, or
`licence: {country: CA}` at home. A visitor without a saved position names the
region: `regions: [ITU2]`.

### One country of a region

`countries:` in a region file changes the plan for one country and leaves its
neighbours alone. This is what `itu3.yaml` says of Japan, shortened:

```yaml
countries:
  JP:
    without: [pmr446]                       # no such band there
    profiles:
      fm: {low: 76M, high: 99M, start_freq: 87.5M}
    invent-band-music: {freq: 80M}          # a quick start
```

It counts when that country's frequencies do. With `regions: [ITU3]` and no
country, only what the whole region shares does.

### Sensors in Asia and the Pacific

Region 1 has its sensors on 863-870 MHz and Region 2 on 902-928 MHz. Region 3
has no common band. These come from the rules of each country:

| Country | Band | Starts at | Source |
| --- | --- | --- | --- |
| Australia | 915-928 MHz | 921.5 | ACMA, LIPD Class Licence 2015, compilation of 2 March 2023 |
| China | 868-868.6 MHz | 868.3 | MIIT notice 2019 No. 52 (meters also on 470-510 MHz) |
| Hong Kong | 920-925 MHz | 922.5 | OFCA, HKCA 1078 issue 2 (HKCA 1049 adds 865-868 MHz) |
| India | 865-868 MHz | 866.5 | G.S.R. 853(E) of 10 December 2021 (865-867 MHz before) |
| Japan | 920.5-923.5 MHz | 922 | ARIB STD-T108 version 1.4 |
| New Zealand | 915-928 MHz | 921.5 | Gazette notice 2022-go3100 |
| Singapore | 920-925 MHz | 922.5 | IMDA TS SRD issue 1 rev 7 (also 866-869 MHz) |
| South Korea | 917-923.5 MHz | 920.25 | Ministry of Science and ICT, notice 2026-9, article 5 |
| Vietnam | 918.4-923 MHz | 920.7 | Circular 08/2021/TT-BTTTT |

Read on 2026-12-26. "Starts at" is the middle of the band, not a channel that
someone published. Australia replaced its class licence on 1 October 2025, and
the text of the new one could not be read.

Any other country of Region 3 gets no quick start and no profile for sensors
below 1 GHz: Thailand, Taiwan, Malaysia, the Philippines and Indonesia have
such bands, but no official text could be read here. The quick start for
433 MHz stays. If you know the source for your country, add it to `sensors:` in
a file of your own, and tell us.

`sdrdsp` has the same table in `sdrdsp/localbands.py`, and a test keeps the two
equal.

### Weather for aircraft on HF

VOLMET stations read the weather of the airports aloud, in upper sideband, at
fixed minutes of every hour. The profile `hf-aero` starts on the one that suits
the region. It needs a receiver that reaches HF. Last checked on 2026-12-26:

| Station | kHz (USB) | Minutes of the hour | Source |
| --- | --- | --- | --- |
| New York (`ITU2`) | 3485 by night, 6604, 10051, 13270 by day | 00 to 20 and 30 to 50 | [FAA AIP, GEN 3.4](https://www.faa.gov/Air_traffic/Publications/atpubs/aip_html/part1_gen_section_3.4.html) |
| Hong Kong (`ITU3`) | 6679, 8828, 13282 | 15 to 20 and 45 to 50 | AIP Hong Kong, GEN 3.5, April 2026 |
| Shannon (built in) | 3413, 5505, 8957, 13264 | not checked here | ICAO, North Atlantic air navigation plan, volume II, October 2025 |

New York's night begins an hour after sunset and ends an hour before sunrise,
and its day begins an hour before sunrise and ends an hour after sunset.

Not listed, although older lists have them:

- **Gander** closed on 12 June 2025
  ([NAV CANADA](https://www.navcanada.ca/en/flight-planning/service-notices/2025-06-12-gander)).
- **Honolulu** is no longer in the FAA's list, nor in ICAO's for Asia and the
  Pacific.
- **Tokyo** (minutes 10 to 15 and 40 to 45) and **Auckland** (20 to 25 and 50
  to 55) are on the air according to ICAO in 2025, but no official text with
  their frequencies could be read. Both are said to share 8828 kHz with Hong
  Kong, so the profile is a good place to look.
- **Australia**: its AIP could not be read.

Nobody here has listened to these stations.

### Broadcast FM treble

Broadcast stations lift the treble before they send it, and the receiver takes
it down again. The time constant is 50 µs in some countries and 75 µs in
others. With the wrong one everything sounds dull or shrill.

| µs | Where | Source |
| --- | --- | --- |
| 50 | Europe | [ITU-R BS.450-4](https://www.itu.int/rec/R-REC-BS.450), 1.2, note 2 |
| 75 | United States | the same note; 47 CFR 73.317 |
| 75 | Canada, Mexico, Uruguay, the Philippines | BETS-6 issue 3; DT-IFT-002; URSEC, Reglamento Técnico FM 7.2; KBP technical standards 5.2.3 |
| 50 | Japan, Brazil | ordinance on FM broadcasting; Anatel, Ato 4174/2021, 1.1.3 |
| 75 | South Korea, the rest of the Americas | no official source read, only [Wikipedia](https://en.wikipedia.org/wiki/FM_broadcasting) |
| 50 | the rest of the world, Greenland and the French territories in the Americas | the same, and an assumption for the last two |

Read on 2026-12-26. If your country is wrong here, say `deemphasis: 50` or `75`
on the station, and tell us with a source.

The value follows the country in `sdrdsp rx` and `multi`, in stations with
`run: sdrdsp` and `mode: wbfm`, and in OpenWebRX+: there sdrbox writes
`wfm_deemphasis_tau` into its own device entries where the country uses 75 µs,
and leaves OpenWebRX+'s own 50 µs alone elsewhere. Without a country it is
50 µs. Until this was added, `sdrdsp rx` used 75 µs everywhere.

A station takes the value when it starts. If you change `regions:` or `licence:`
while a `mode: wbfm` station plays, it keeps the old treble until its next start:
stop and start it, or restart sdrbox. `sdrbox setup` names the stations that this
concerns, and so does the dashboard when it reads the changed file, which it does
when you save a station there. A `multi` station reads the country itself when it
starts, and nothing names it. A station with its own `deemphasis:` keeps that.

Measured on a made-up station that sends with 50 µs, 10 kHz against 400 Hz:
4.5 dB too little treble with 75 µs, 1.2 dB with 50 µs. The 1.2 dB are GNU
Radio's filter, which falls a little early at 48 kHz.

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
| CH | Switzerland | `radiosonde` (MeteoSwiss, Payerne), `dcf77`, `cb-data` ([packet radio on CB](cb-radio.md)) | [OFCOM (BAKOM)](https://www.bakom.admin.ch) |
| DE | Germany | `radiosonde`, `dcf77`, `freenet`, `cb-de` (80 channels) | [Bundesnetzagentur](https://www.bundesnetzagentur.de/DE/Fachthemen/Telekommunikation/Frequenzen/start.html) |
| ES | Spain | `radiosonde`, `als162` | [SETSI](https://avance.digital.gob.es) |
| FR | France | `radiosonde` (Meteo-France), `als162` (Allouis time signal) | [ANFR](https://www.anfr.fr), [ARCEP](https://www.arcep.fr) |
| GB | United Kingdom | `radiosonde`, `msf` (Anthorn time signal), `60m` with the UK segments, `cb-uk` | [Ofcom](https://www.ofcom.org.uk) |
| IT | Italy | `radiosonde`, `dcf77` | [MIMIT](https://www.mimit.gov.it) |
| US | United States | `radiosonde`, `wxradio` (NOAA Weather Radio), `wwv`, `wwvb`, `chu`, `60m` with the US channels, `murs`, `frs`, `srd315` | [FCC](https://www.fcc.gov) |
| ITU2 | The Americas | the band plan above, with `1.25m`, `33cm`, `ism915` | that of the country |
| ITU3 | Asia and the Pacific | the band plan above, with `ism868` or `ism915` where the sensor band is known | that of the country |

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
