# Rules by country: bands, power and visitors

Amateur radio rules change at the border. sdrdsp has them for 14 countries
as data, knows from the box's position which country it is in, and lets it
transmit only what is allowed there. The **Ham radio** page shows them under
**Rules where you stand**.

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
| United States (US) | `US-EXTRA`, `US-ADVANCED`, `US-GENERAL`, `US-TECHNICIAN`, `US-NOVICE` | W and the digit of the district, KH6/, KL7/, KP4/, KP2/ |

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

In the continental United States the district belongs in the call. The box
cannot tell it from the position: say which one in the stations file, or with
`--abroad-as` on the command line, and change it when you move on:

```yaml
licence: {country: CH, callsign: HB9XYZ, abroad_as: W6}
```

The same line settles which side you are on within about 5 km of England's
border with Scotland or Wales (`abroad_as: MM`), and adds the optional district
in Spain (`EA5`). Any other prefix is refused or ignored.

An APRS packet has no room for a prefix in its address, so the text ends with
the full call instead.

A visitor's licence covers short stays, in most countries up to three months,
and not an unattended station: the Transmit page refuses an unattended beacon
abroad, and a running one ends when the box moves across a border. A GPS position in another country than the saved one raises a warning
on the panel; the limits follow the saved one.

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
# may_digit = true              # a district digit may follow; needs_digit: must

[[band]]                        # ascending; an overlap only on different days
name = "2 m"
low = "144M"
high = "146M"
status = "primary"
power = {A = "100 W PEP"}       # PEP, ERP or EIRP, one entry per class
# modes = ["cw", "data"]        # when not everything is allowed: cw, data, voice
# width = "2.7k"                # when signals may not be wider
# until = 2027-06-30            # the last day this row holds, and in the row
# from = 2027-07-01             # that follows it the first one
```

Such a file speaks for one country, is held to the amateur bands of the ITU
region that country lies in, and can never replace a country that comes with
sdrdsp. A file you wrote for a country that comes along now is left aside: the
built-in one counts, and its licences may have other names. The numbers above
are made up. Please send it as a pull request with
its sources, so that others get it too. The files that come along are in
[`sdrdsp/countries/data`](../sdrdsp/countries/data).

## Where the data come from

- **Bands, power, visitors:** the regulators' own texts, listed with their dates
  in each file and shown by `sdrdsp country <code>`. They were read on
  26 December 2026, as extracted text. The files say in their head what was
  left out and why, and where a text could not be read the narrower limit
  stands. [What is still open](#what-is-still-open) lists the weak points.
- **Borders:** [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors (ODbL) for Western and Central Europe, and
  [country-coder](https://github.com/rapideditor/country-coder) (ISC) for the
  rest of the world, see
  [`sdrdsp/countries/README.md`](../sdrdsp/countries/README.md). The lookup
  runs in the box; the position is sent nowhere.
- **Provinces of Canada:** [Natural Earth](https://www.naturalearthdata.com/),
  public domain.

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
