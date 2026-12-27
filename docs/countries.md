# Rules by country: bands, power and visitors

Amateur radio rules change at the border. sdrdsp has them for 14 countries
as data, knows from the box's position which country it is in, and lets it
transmit only what is allowed there. The **Ham radio** page shows them under
**Rules where you stand**, with the
[calling and emergency frequencies](#calling-and-emergency-frequencies).

| Country | Licences | Visitors |
| --- | --- | --- |
| Australia (AU) | `AU-ADVANCED`, `AU-STANDARD`, `AU-FOUNDATION` | VK/, full licence only |
| Austria (AT) | `AT-1`, `AT-3`, `AT-4` | OE/ |
| Belgium (BE) | `BE-A`, `BE-B`, `BE-C` | ON/ |
| Canada (CA) | `CA-ADVANCED`, `CA-HONOURS`, `CA-BASIC` | VE1/ to VE9/, VO1/, VO2/, VY0/ to VY2/ by province, full licence only |
| France (FR) | `FR-HAREC`, `FR-3` | F/, TK/ in Corsica |
| Germany (DE) | `DE-A`, `DE-E`, `DE-N` | DL/, novices DO/ |
| Great Britain (GB) | `GB-FULL`, `GB-INTERMEDIATE`, `GB-FOUNDATION` | M/, MM/, MW/, MI/, MD/, MJ/, MU/ |
| Italy (IT) | `IT-A` | I/ |
| Liechtenstein (LI) | `LI-GENERAL`, `LI-LIMITED` | HB0/, novices HB0Y/ on 2 m and 70 cm |
| Luxembourg (LU) | `LU-HAREC`, `LU-NOVICE`, `LU-BASE` | LX/, novices LX6/ |
| Netherlands (NL) | `NL-F`, `NL-N` | PA/, novices PD/ |
| Spain (ES) | `ES-HAREC` | EA/, EA6/, EA8/, EA9/ |
| Switzerland (CH) | `CH-HB9`, `CH-HB3` | HB9/, novices HB3/ |
| United States (US) | `US-EXTRA`, `US-ADVANCED`, `US-GENERAL`, `US-TECHNICIAN`, `US-NOVICE` | W0/ to W9/ by state, KH6/, KL7/, KP4/, KP2/ |

It is a summary to find the rules, not legal advice. The law and the
regulator's pages are what count.

```bash
python3 -m sdrdsp country                 # here, and what changes across the next border
python3 -m sdrdsp country FR              # everything known about France, with its sources
python3 -m sdrdsp country --lat 45.81 --lon 9.09     # the rules in Como
python3 -m sdrdsp country --locator JN45nt           # the same, by locator
python3 -m sdrdsp country --units miles              # the way to the border in miles
python3 -m sdrdsp country --licence CH-HB3 --json
```

The panel and the command name the locator of the position too:
"Switzerland, JN36be". Distances are in km or miles, as
[the dashboard](dashboard.md#kilometres-or-miles) shows them.

## Power: PEP, ERP and EIRP

Regulators count power in three ways:

- **PEP** is what the transmitter gives. The antenna does not matter.
- **ERP** is what leaves the antenna, compared with a dipole.
- **EIRP** is the same compared with an antenna that sends evenly in all
  directions. 1 W ERP is 1.64 W EIRP.

Where one country says ERP and the other EIRP, the panel shows the
regulator's own value first and the converted one after it:
`1 W ERP (1.64 W EIRP)` next to `1 W EIRP`. "Less power there" is worked out
the same way. PEP is never converted, because that needs the gain of your
antenna.

## At home and abroad

The position comes from the dashboard (**Location**) or from `location:` in
the stations file, read again before every transmission. One that is there and
cannot be read stops transmitting; it is never taken for "not set". The same
goes for an empty `location.yaml`, which a power failure can leave behind: save
the position again, or delete the file.

- **At home** the licence's own bands apply. Without a position the box takes
  itself to be at home and says so.
- **In another country** the box sends only what the licence allows at home
  **and** the visited country allows. That is stricter than CEPT T/R 61-01,
  which goes by the visited country alone, and it can only take away. The
  callsign gets the country's prefix by itself: `F/HB9XYZ`, `I/HB9XYZ`. In
  Canada it is that of the province: `VE3/HB9XYZ` in Toronto. Near the border
  of two provinces `abroad_as` (below) picks the side, such as `VE2` in Ottawa.
- **Where the country does not accept the licence** nothing is sent. France,
  Italy, Spain, Great Britain, Canada and Australia take no foreign novice
  licence, so an HB3 station is silent there.
- **In a country without rules here, and at sea,** nothing is sent either. You
  can [add a country](#adding-a-country).
- **At the border itself** both countries count, because no outline is exact:
  within 100 m in Western and Central Europe, within 5 km elsewhere.

In the continental United States the digit of the call district belongs in the
call. A district is a group of whole states, California alone is district 6, and
the box knows the outlines of the states: in San Francisco the call becomes
`W6/HB9XYZ` by itself, in New York `W2/HB9XYZ`. Alaska is `KL7/`, Hawaii `KH6/`,
Puerto Rico `KP4/` and the US Virgin Islands `KP2/`. Guam, American Samoa and
the other Pacific islands have prefixes of their own (`KH0/` to `KH9/`) and lie
in another ITU region: there are no rules for them here, so nothing is sent.

Within 5 km of a border between two districts the outlines are not exact enough,
and both digits are right. The box takes the one of the state it finds itself in
and says that the other fits too. To use the other one, name it in the stations
file, or with `--abroad-as` on the command line:

```yaml
licence: {country: CH, callsign: HB9XYZ, abroad_as: W7}
```

The same line settles which side you are on within about 5 km of England's
border with Scotland or Wales (`abroad_as: MM`), and adds the optional district
in Spain (`EA5`). A prefix of another country that is left in there is ignored.
A district of the USA that is not the one of the saved position is refused, with
the right one in the message: either the line or the position is left over from
an earlier stay, and the box cannot tell which. A wrong prefix typed in front of
the call is always refused.

An APRS packet has no room for a prefix in its address, so the text ends with
the full call instead.

A visitor's licence covers short stays, in most countries up to three months,
and not an unattended station: the Transmit page refuses an unattended beacon
abroad, and a running one ends when the box moves across a border.

## When the GPS says something else

The limits follow the saved position, and a box that travels keeps the old one
until somebody changes it. So the last GPS fix of the [GPS panel](gps.md) is
compared with it. When the fix lies in another country, nothing is sent: not
from the Transmit page, not by a beacon, not by `sdrdsp tx-test`, a gadget or a
transmit flowgraph. The message names both places and the time of the fix, and
there are two ways out:

- **The GPS is right:** save its position. The rules of that country count from
  then on, and the call gets its prefix.
- **The GPS is wrong:** dismiss it, on the [Transmit page](transmit.md#when-the-gps-puts-the-box-elsewhere)
  or with `sudo sdrbox tx dismiss-gps`. That is your word that the box is where
  its saved position says.

What counts:

| The last fix | Then |
| --- | --- |
| None, or a simulated one | Nothing changes: the saved position alone counts |
| In the country of the saved position | Nothing changes |
| In another country, at sea, or in a country without rules here | Nothing is sent |
| In the same country, where your call needs another prefix (`W6/` and `W2/`, `M/` and `MM/`) | Nothing is sent, for visitors: at home the call stays the same |
| Near a border | It agrees when the saved country is within 300 m of it, or within the spread of the fix where that is more (up to 5 km). Off a coast 5 km |
| No position is saved | It is compared with the country of the licence, because the box then takes itself to be at home |
| Older than 7 days | The pages say so, and transmitting goes on. On Linux the time since the computer started counts as well as its clock: a Raspberry Pi has no battery, so after weeks without power its first fix carries an old date until a time source sets the clock. That fix still counts for 7 days. The GPS takes a fix twice a day by itself where a radio hears it, so an older one says little about today |
| There, but it cannot be read | Nothing is sent |

The box does not judge whether a fix is plausible. A jammed or spoofed receiver
and a box that went by plane look the same to it, so it refuses and you decide.

A dismissal keeps who said it (the address of the browser, or the user on the
command line) and when. It holds for that one fix and that saved position:

- a later fix within 2 km of the dismissed one and in the same country stays
  dismissed for 24 hours, then the box asks again;
- a fix anywhere else counts at once, and ends the dismissal for good;
- another saved position ends it too.

A new fix that says otherwise also stops what is on the air, and so does another
saved position, whichever it is: the call and the limits were made for the place
that was saved at the start. `sdrdsp tx-test`, the gadgets and the transmit
flowgraphs look once a second, the Transmit page and its beacons when the fix
comes in.

The fix is kept in `gps-fix.json` and the dismissal in `gps-dismissed.json`,
next to the saved position in `/var/lib/sdrbox`. All of this was tested with
made-up positions and fixes and with simulated radios.

## What is checked and what is not

| Checked before each transmission | Shown only |
| --- | --- |
| The signal and the radio's own carrier are inside one open range, also when the [radio's clock is off](transmit.md#how-close-to-the-edge-of-a-band) | Power: the radios have no calibrated output. Where wide signals may use less (23 cm in Belgium, Spain and from 2028 France), the lower figure is shown for them |
| The kind of signal, where a country opens a range to some kinds only (US, French class 3): Morse, digital, voice | Conditions in the notes, such as a report to the regulator first |
| Its width, where the country sets one per range | Band plans of the IARU and of clubs |

Shortwave voice in the USA is held to 6 kHz and data to 2.8 kHz: FM of the
usual width, and packet radio in FM, are not allowed below 29 MHz there. Data
may be 20 kHz wide on 6 m and 2 m, and 100 kHz on 1.25 m and 70 cm.

A range that is open in parts of a country only (431 to 432 MHz in Great
Britain, 420 to 430 MHz in the USA) is left out of the limits, because the box
cannot tell whether it stands in the right part.

## Limits that change on a date

Some limits begin or end on a known day. In France 1258 to 1300 MHz gets the
low limits of ECC Decision (25)01 on 27 June 2028. The file then holds both
states, and the box changes by itself: it looks at the clock at each check, not
when it starts. `sdrdsp country` and the panel list what is coming.

A wrong clock must not open anything, and a Raspberry Pi without a battery
starts in 1970 or on the day it was last switched off. So the date counts only
when it can be right:

- not before the day the newest of the built-in files was read, and not more
  than 15 years after it;
- on Linux, only when a time source (NTP, chrony, a GPS receiver behind one of
  them) has set the clock since the start. Other systems count as set.

Otherwise the box takes the narrower of the states before and after the change
and says so. The same holds around the day itself, as long as it is another
date somewhere on Earth. This touches only ranges with a date in the file; for
all others the clock does not matter. A clock that a time source has set wrong
cannot be noticed.

## Calling and emergency frequencies

`sdrdsp country` and the panel list them for the country the box is in, and
what the compared country has besides. There are three kinds:

| Kind | What it is | Transmitting |
| --- | --- | --- |
| `calling` | Amateur calling frequencies and centres of activity, from 160 m to 23 cm | By hand: yes. A beacon: refused |
| `emergency` | Amateur frequencies that the IARU or a national society names for emergency traffic | By hand: with a warning on the Transmit page. A beacon: refused |
| `distress` | Other services: aircraft, ships, rescue radio, CB channel 9 | Never. They lie outside the amateur bands, so every transmission is refused |

[A beacon keeps off them](transmit.md#calling-and-emergency-frequencies) in the
country the box is in, near a border also in those of the other side. In the
panel a click on a frequency opens the RF map there. It tunes no radio.

- **Each country has those of its ITU region** and its own. A country without
  a file has those of the region alone.
- **An emergency frequency is not reserved.** It is a place to listen first and
  to keep free while somebody has emergency traffic there.
- **Do not count on them for help.** If a telephone works, call the emergency
  number: 112 in Europe, 911 in the USA.
- **Listening** to the other services is not allowed everywhere. The list says
  so only where the [receive notes](regions.md) of the country do (CH, GB, US).
- APRS channels, repeaters, and centres for pictures and moonbounce are not in
  the list. FT8 frequencies are there for Region 3 only, whose band plan is the
  only one of the three that names them.

## Which licence

The transmit band file names it, see [transmit.md](transmit.md#limits). For a
licence other than the Swiss HB9 write `/etc/sdrdsp/tx-bands.toml`; one line is
enough for 2 m, 70 cm and 23 cm as far as the licence has them:

```toml
licence = "FR-HAREC"
```

`licence: country` in the stations file must name the same country, and the
callsign must fit where it shows its class: HB3XYZ does not transmit with the
limits of CH-HB9, nor DO1XYZ with those of DE-A.

The band advice (`sdrdsp prop windows`, `sdrdsp spacewx`, the Ham info panel)
does not read the transmit band file. It takes the class from `licence: class:`
in the stations file, or from the callsign
([propagation.md](propagation.md#which-bands-it-looks-at)). That entry changes
nothing about transmitting.

## Adding a country

Write `/etc/sdrdsp/countries/<code>.toml` (`$SDRDSP_COUNTRIES_DIR` for another
folder). `sdrdsp country DK` then shows it, or says what is wrong with it.

```toml
code = "DK"
name = "Denmark"
itu_region = 1
regulator = "the name of the regulator"
checked = 2026-12-26            # the day you read the sources

[[source]]                      # at least one
title = "Frequency table for amateurs"
url = "https://www.example.org/table"

[[licence]]
id = "A"                        # the licence is then called DK-A
name = "Full licence"
cept = "full"                   # full, novice or none
# match = 'OZ'                  # how its calls begin, where that shows the class

[[visitor]]                     # foreign amateurs with a full CEPT licence
cept = "full"
as = "A"                        # get the rights of this class
prefix = "OZ"
# may_digit = true              # a district digit may follow; needs_digit: must,
                                # and the box cannot tell whether it is the right one
# areas = {ES-IB = "EA6"}       # parts with a prefix of their own, see below

[[band]]                        # ascending; an overlap only on different days
name = "2 m"
low = "144M"
high = "146M"
status = "primary"
power = {A = "100 W PEP"}       # PEP, ERP or EIRP, one entry per class
# modes = ["cw", "data"]        # when not everything is allowed: cw, data, voice
# width = "2.7k"                # when signals may not be wider
# widths = {data = "20k"}       # the same for one kind of signal only
# wide = {over = "150k", power = "0.02 W EIRP"}  # wider signals: less power
# until = 2027-06-30            # the last day this row holds, and in the row
# from = 2027-07-01             # that follows it the first one
```

Calling and emergency frequencies are optional. Those of the ITU region are
there without them:

```toml
[[source]]
id = "plan"                     # a name for [[channel]] to point to
title = "Band plan of the national society"
url = "https://www.example.org/bandplan"

[[channel]]
freq = ["145.5M", "433.5M"]     # one text or a list
name = "FM calling"
mode = "fm"                     # cw, ssb, am, fm, dv (digital voice), data or any
kind = "calling"                # calling, emergency or distress
source = "plan"                 # needed: no frequency without a source
```

- `calling` and `emergency` must lie in a `[[band]]` of the file, `distress`
  outside the amateur bands. A frequency can be there once for each kind.
- The mode sets how much room the channel takes on each side: 250 Hz for `cw`,
  2.7 kHz for `ssb`, 3 kHz for `am` and `data`, 6.25 kHz for `fm` and `dv`, 5 kHz
  for `any`. A beacon must stay outside.
- `listening = "..."` at the top of the file is one sentence on which of the
  `distress` ones may be listened to.

A file with a mistake is refused as a whole, and `sdrdsp country NL` says what
is wrong with it.

Such a file speaks for one country, is held to the amateur bands of the ITU
region that country lies in, and can never replace a country that comes with
sdrdsp. A file you wrote for a country that comes along now is left aside: the
built-in one counts, and its licences may have other names. The numbers above
are made up. Please send it as a pull request with
its sources, so that others get it too. The files that come along are in
[`sdrdsp/countries/data`](../sdrdsp/countries/data).

`areas` names parts of the country by a code of ISO 3166-2. The box has the
outlines of these parts only: the states of the USA, the provinces of Canada,
England, Scotland, Wales and Northern Ireland, Corsica (`FR-20R`), the Balearic
Islands (`ES-IB`), the Azores (`PT-20`) and Madeira (`PT-30`). Without `areas` a
visitor gets the same prefix everywhere, so a file for Portugal should name its
two.

## Where the data come from

- **Bands, power, visitors:** the regulators' own texts, listed with their dates
  in each file and shown by `sdrdsp country <code>`. They were read on
  26 December 2026, as extracted text. The files say in their head what was
  left out and why, and where a text could not be read the narrower limit
  stands. [What is still open](#what-is-still-open) lists the weak points.
- **Calling and emergency frequencies:** the band plans of the three IARU
  regions, the IARU Region 1 list of emergency frequencies by country, the
  national societies' band plans, and for the other services the Radio
  Regulations and the regulators' pages. Read on 26 December 2026, as extracted
  text; each frequency names its source. Band plans change, so check yours
  before you rely on one. Left out because no official source could be read: the
  mountain rescue channel in France, amateur emergency frequencies in Italy, and
  CB channel 9 outside Great Britain and the USA.
- **Borders:** [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors (ODbL) for Western and Central Europe, the Azores and Madeira, and
  [country-coder](https://github.com/rapideditor/country-coder) (ISC) for the
  rest of the world. States of the USA: US Census Bureau (public domain), as
  packed in [us-atlas](https://github.com/topojson/us-atlas) (ISC). See
  [`sdrdsp/countries/README.md`](../sdrdsp/countries/README.md). The lookup
  runs in the box; the position is sent nowhere.
- **Provinces of Canada:** [Natural Earth](https://www.naturalearthdata.com/),
  public domain.

## Islands

An island counts as a part of its country only where the text behind the
country file covers it:

| Islands | Rules | From |
| --- | --- | --- |
| Balearic and Canary Islands, Ceuta and Melilla | Spain | Orden IET/1311/2013 and the prefixes EA6, EA8, EA9 |
| Corsica | France | ARCEP decision 2019-1412 and the prefix TK |
| Channel Islands, Isle of Man | Great Britain | the licence itself, condition 4 of OFW611 |
| Alaska and Hawaii, Puerto Rico, US Virgin Islands | United States | 47 CFR 97.301 and T/R 61-01, table 3 |
| Azores, Madeira | Portugal, no rules here: nothing is sent | |
| Svalbard and Jan Mayen, Faroe Islands, Åland, Greek islands | no rules here: nothing is sent | |
| Caribbean Netherlands, overseas parts of France, Guam and the other Pacific islands of the USA, Norfolk, Christmas and Cocos Islands | not covered by the files of their countries: nothing is sent | |

The other islands off the coast of a country in the list, such as Sicily,
Sardinia, Lampedusa, the Hebrides, Shetland or Helgoland, are parts of it like
the mainland. A test looks up 250 towns, most of them on islands. One or two
points on each of the 4,300 pieces of land of Natural Earth's map were looked up
once as well: the Azores, Madeira, the Caribbean Netherlands and Svalbard were
wrong, and are put right.
The British bases in Cyprus and the north of that island have no country in the
map. The message says so ("at sea, or on land without a country in the box's
map"), and nothing is sent there either.

## What is still open

As of 26 December 2026. Corrections with a source are welcome.

- **Spain:** the Spanish notes of the 2026 frequency table (UN-122 for 23 cm,
  UN-132 for 70 MHz) could not be read. The ranges come from the amateur
  regulation and secondary texts, and the narrower figure stands.
- **Belgium:** told the CEPT that it plans the 23 cm limits of ECC Decision
  (25)01 for the end of 2026. No Belgian text with a day was found, so the file
  has those lower limits already.
- **Italy** plans the same limits for 2027. Switzerland, Germany, Austria, the
  Netherlands, Luxembourg and Liechtenstein are studying them.
- **Liechtenstein:** the frequency plan that was read is in force up to
  31 December 2026, and nothing above 2450 MHz is in the file.
- **Netherlands:** the table was put together from the Staatscourant, because
  the consolidated text could not be opened. Two issues that may touch it
  (2021 no. 49493, 2026 no. 24110) could not be read.
- **Luxembourg:** the ranges come from the regulator's guide of 2024. A HAREC
  holder may use 1000 W from the second year on, the file says 100 W.
- **Canada and Australia:** a carrier may have less power than single sideband,
  and the lower figure stands in the table. In Australia 160 m and everything
  from 24 GHz up is left out, because the status could not be read.
- **Germany:** 70 MHz is closed since the end of 2025. An opening is prepared
  and has no date.
- **Italy:** 70 MHz is an experiment with a permission to ask for, not an open
  band. **Great Britain:** 5 MHz is open in single segments, not as a whole.
- **Not covered:** Japan and all other countries, Réunion, Mayotte and the
  other overseas parts of France, the Caribbean Netherlands, the external
  territories of Australia. The box refuses to transmit there.
- **Outlines** outside Western and Central Europe are some kilometres off.
