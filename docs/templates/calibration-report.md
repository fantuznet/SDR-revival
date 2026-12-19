# Calibration report template

One report per calibration session, filed as a GitHub issue with the
**Calibration report** form (it asks for the same sections). Most of it
comes from `sdrbox calibrate report`; the notes are by hand. How each
number is measured: [calibration](../calibration.md).

## Session

- Date, start and end time:
- Box (host name), system (Debian 13 or Ubuntu 26.04), sdrbox version:
- Room temperature, and how long the radios had been powered:
- Reference: DAB+ channel (`--dab 12C`), GPSDO carrier frequency, or both:
- GPSDO locked (its lock LED or status) and its output level at each radio:

## Radios and clocks

Paste the "Radios and clocks" table of `sdrbox calibrate report`.

| Radio | Clock | Stations file ppm | Latest measured | Drift per day |
| --- | --- | --- | --- | --- |
| | | | | |

- Radios set to `clock: external` that did not read within 0.2 ppm:
- DAB+ timing and carrier disagreeing on a radio (converter in the path?):
- `ppm:` values changed in the stations file:

## Drift

`sdrbox calibrate log` after an hour of measurements from power-up, or the
dashboard's Calibration panel on **Spectrum & RF** (screenshot).

## Gains and noise floor

Paste `sdrbox calibrate noise` tables (one per radio and antenna), and the
"Suggested gains" table of the report. Note any band where every gain clips
(a strong local transmitter: filter needed).

## Antennas

Paste `sdrbox calibrate antennas`. Note where each antenna was (roof,
attic, window), its feed line, and any filter or LNA in front.

## Anything odd

Dropped samples, a radio that needed a power-cycle, readings that jump.
