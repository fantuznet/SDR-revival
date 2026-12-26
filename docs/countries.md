# Rules by country: bands, power and visitors

Amateur radio rules change at the border. sdrdsp has them for eight countries
as data, knows from the box's position which country it is in, and lets it
transmit only what is allowed there. The **Ham radio** page shows them under
**Rules where you stand**, with the
[calling and emergency frequencies](#calling-and-emergency-frequencies).

| Country | Licences | Visitors |
| --- | --- | --- |
| Austria (AT) | `AT-1`, `AT-3`, `AT-4` | OE/ |
| France (FR) | `FR-HAREC`, `FR-3` | F/, TK/ in Corsica |
| Germany (DE) | `DE-A`, `DE-E`, `DE-N` | DL/, novices DO/ |
| Great Britain (GB) | `GB-FULL`, `GB-INTERMEDIATE`, `GB-FOUNDATION` | M/, MM/, MW/, MI/, MD/, MJ/, MU/ |
| Italy (IT) | `IT-A` | I/ |
| Spain (ES) | `ES-HAREC` | EA/, EA6/, EA8/, EA9/ |
| Switzerland (CH) | `CH-HB9`, `CH-HB3` | HB9/, novices HB3/ |
| United States (US) | `US-EXTRA`, `US-ADVANCED`, `US-GENERAL`, `US-TECHNICIAN`, `US-NOVICE` | W and the digit of the district, KH6/, KL7/, KP4/, KP2/ |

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
# may_digit = true              # a district digit may follow; needs_digit: must

[[band]]                        # ascending, without overlap
name = "2 m"
low = "144M"
high = "146M"
status = "primary"
power = {F = "400 W PEP"}       # PEP, ERP or EIRP, one entry per class
# modes = ["cw", "data"]        # when not everything is allowed: cw, data, voice
# width = "2.7k"                # when signals may not be wider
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
sdrdsp. Please send it as a pull request with
its sources, so that others get it too. The files that come along are in
[`sdrdsp/countries/data`](../sdrdsp/countries/data).

## Where the data come from

- **Bands, power, visitors:** the regulators' own texts, listed with their dates
  in each file and shown by `sdrdsp country <code>`. They were read on
  26 December 2026, as extracted text. The Spanish file is the weakest: the
  national frequency table could not be read itself, so its ranges come from
  the amateur regulation and secondary texts.
- **Calling and emergency frequencies:** the band plans of the three IARU
  regions, the IARU Region 1 list of emergency frequencies by country, the
  national societies' band plans, and for the other services the Radio
  Regulations and the regulators' pages. Read on 26 December 2026, as extracted
  text; each frequency names its source. Band plans change, so check yours
  before you rely on one. Left out because no official source could be read: the
  mountain rescue channel in France, amateur emergency frequencies in Italy, and
  CB channel 9 outside Great Britain and the USA.
- **Borders:** [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors (ODbL) for Western and Central Europe, and
  [country-coder](https://github.com/rapideditor/country-coder) (ISC) for the
  rest of the world, see
  [`sdrdsp/countries/README.md`](../sdrdsp/countries/README.md). The lookup
  runs in the box; the position is sent nowhere.
