# Country data

| File | What | Source and licence |
| --- | --- | --- |
| `data/<cc>.toml` | Amateur bands, power, visitors, unattended stations, calling and emergency frequencies | Facts from the regulators' and the national societies' texts, in our own words. Each file lists its sources with their dates |
| `itu.toml` | Amateur bands of the three ITU regions, with their calling and emergency frequencies | Facts from the ITU's handbook, the Radio Regulations and the IARU's band plans |
| `borders.json` | Country outlines | See below |

`borders.json` is made by `tools/make_borders.py` and holds data under two licences:

- `fine`: © [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/),
  from [timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder)
  as packed in timezonefinder 6.2.0. Simplified to about 40 m. This part stays
  under the ODbL: if you change it and pass it on, share it under the same
  licence.
- `coarse`: [country-coder](https://github.com/rapideditor/country-coder) 6.0.0,
  ISC licence, © 2019-2026 its contributors. Some kilometres off in places.
- `areas`: parts of countries with a callsign prefix of their own, from
  country-coder and boxes drawn by hand.

How the files are used, and how to add a country: [docs/countries.md](../../docs/countries.md).
