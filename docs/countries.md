# Rules by country: bands, power and visitors

Amateur radio rules change at the border. sdrdsp has them for eight countries
as data, knows from the box's position which country it is in, and lets it
transmit only what is allowed there. The **Ham radio** page shows them under
**Rules where you stand**.

| Country | Licences | Visitors |
| --- | --- | --- |
| Austria (AT) | `AT-1`, `AT-3`, `AT-4` | OE/ |
| France (FR) | `FR-HAREC`, `FR-3` | F/, TK/ in Corsica |
| Germany (DE) | `DE-A`, `DE-E`, `DE-N` | DL/, novices DO/ |
| Great Britain (GB) | `GB-FULL`, `GB-INTERMEDIATE`, `GB-FOUNDATION` | M/, MM/, MW/, MI/, MD/, MJ/, MU/ |
| Italy (IT) | `IT-A` | I/ |
| Spain (ES) | `ES-HAREC` | EA/, EA6/, EA8/, EA9/ |
| Switzerland (CH) | `CH-HB9`, `CH-HB3` | HB9/, novices HB3/ |
| United States (US) | `US-EXTRA`, `US-ADVANCED`, `US-GENERAL`, `US-TECHNICIAN`, `US-NOVICE` | W0/ to W9/ by state, KH6/, KL7/, KP4/, KP2/ |

It is a summary to find the rules, not legal advice. The law and the
regulator's pages are what count.

```bash
python3 -m sdrdsp country                 # here, and what changes across the next border
python3 -m sdrdsp country FR              # everything known about France, with its sources
python3 -m sdrdsp country --lat 45.81 --lon 9.09     # the rules in Como
python3 -m sdrdsp country --licence CH-HB3 --json
```

## At home and abroad

The position comes from the dashboard (**Location**) or from `location:` in
the stations file, read again before every transmission. One that is there and
cannot be read stops transmitting; it is never taken for "not set".

- **At home** the licence's own bands apply. Without a position the box takes
  itself to be at home and says so.
- **In another country** the box sends only what the licence allows at home
  **and** the visited country allows. That is stricter than CEPT T/R 61-01,
  which goes by the visited country alone, and it can only take away. The
  callsign gets the country's prefix by itself: `F/HB9XYZ`, `I/HB9XYZ`.
- **Where the country does not accept the licence** nothing is sent. France,
  Italy, Spain and Great Britain take no foreign novice licence, so an HB3
  station is silent there.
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
| Older than 7 days | The pages say so, and transmitting goes on. The GPS takes a fix twice a day by itself where a radio hears it, so an older one says little about today |
| There, but it cannot be read | Nothing is sent |

The box does not judge whether a fix is plausible. A jammed or spoofed receiver
and a box that went by plane look the same to it, so it refuses and you decide.

A dismissal keeps who said it (the address of the browser, or the user on the
command line) and when. It holds for that one fix and that saved position:

- a later fix within 2 km of the dismissed one and in the same country stays
  dismissed for 24 hours, then the box asks again;
- a fix anywhere else counts at once, and ends the dismissal for good;
- another saved position ends it too.

A new fix also stops what is on the air. `sdrdsp tx-test` and the gadgets look
once a second, the Transmit page and its beacons when the fix comes in. A
transmit flowgraph that you run from GNU Radio Companion looks only when it
starts.

The fix is kept in `gps-fix.json` and the dismissal in `gps-dismissed.json`,
next to the saved position in `/var/lib/sdrbox`. All of this was tested with
made-up positions and fixes and with simulated radios.

## What is checked and what is not

| Checked before each transmission | Shown only |
| --- | --- |
| The signal and the radio's own carrier are inside one open range | Power: the radios have no calibrated output |
| The kind of signal, where a country opens a range to some kinds only (US, French class 3): Morse, digital, voice | Conditions in the notes, such as a report to the regulator first |
| Its width, where the country sets one per range | Band plans of the IARU and of clubs |

Shortwave voice in the USA is held to 6 kHz: FM of the usual width is not
allowed below 29 MHz there.

A range that is open in parts of a country only (431 to 432 MHz in Great
Britain, 420 to 430 MHz in the USA) is left out of the limits, because the box
cannot tell whether it stands in the right part.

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

## Adding a country

Write `/etc/sdrdsp/countries/<code>.toml` (`$SDRDSP_COUNTRIES_DIR` for another
folder). `sdrdsp country NL` then shows it, or says what is wrong with it.

```toml
code = "NL"
name = "Netherlands"
itu_region = 1
regulator = "RDI"
checked = 2026-12-26            # the day you read the sources

[[source]]                      # at least one
title = "Frequency table for amateurs"
url = "https://www.example.org/table"

[[licence]]
id = "F"                        # the licence is then called NL-F
name = "Full licence"
cept = "full"                   # full, novice or none
# match = 'P[A-I]'              # how its calls begin, where that shows the class

[[visitor]]                     # foreign amateurs with a full CEPT licence
cept = "full"
as = "F"                        # get the rights of this class
prefix = "PA"
# may_digit = true              # a district digit may follow; needs_digit: must,
                                # and the box cannot tell whether it is the right one

[[band]]                        # ascending, without overlap
name = "2 m"
low = "144M"
high = "146M"
status = "primary"
power = {F = "400 W PEP"}       # PEP, ERP or EIRP, one entry per class
# modes = ["cw", "data"]        # when not everything is allowed: cw, data, voice
# width = "2.7k"                # when signals may not be wider
```

Such a file speaks for one country, is held to the amateur bands of the ITU
region that country lies in, and can never replace a country that comes with
sdrdsp. Please send it as a pull request with
its sources, so that others get it too. The files that come along are in
[`sdrdsp/countries/data`](../sdrdsp/countries/data).

## Where the data come from

- **Bands, power, visitors:** the regulators' own texts, listed with their dates
  in each file and shown by `sdrdsp country <code>`. They were read on
  26 December 2026, as extracted text. The Spanish file is the weakest: the
  national frequency table could not be read itself, so its ranges come from
  the amateur regulation and secondary texts.
- **Borders:** [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors (ODbL) for Western and Central Europe, and
  [country-coder](https://github.com/rapideditor/country-coder) (ISC) for the
  rest of the world. States of the USA: US Census Bureau (public domain), as
  packed in [us-atlas](https://github.com/topojson/us-atlas) (ISC). See
  [`sdrdsp/countries/README.md`](../sdrdsp/countries/README.md). The lookup
  runs in the box; the position is sent nowhere.
