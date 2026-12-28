# Terrain context for a bearing

On the [bearing trials](bearing.md), `--skyline FILE` shows the terrain in
each candidate direction. For a beacon whose position you know,
`--reflectors FILE SITE_LAT SITE_LON` lists modeled echoes that approach the
receiver from roughly that direction. Use either or both with `phase`,
`array` or `switch`. The lookup reads local files after the measurement.
It leaves the bearings, their order and any ambiguity unchanged.

## Try a known beacon offline

Use the [propagation model](propagation.md) with its made-up valley.
The receiver at 46.5° N, 7.0° E faces a 145 MHz test beacon at 46.53° N,
7.05° E. Both antennas are 10 m above ground. The direct bearing is about
49° true. These invented power readings deliberately peak at 60°.

```sh
python3 -m sdrdsp prop horizon --demo-terrain --lat 46.5 --lon 7.0 \
  --agl 10 --radius 20k > sky.json
python3 -m sdrdsp prop reflectors 46.5,7.0,10 46.53,7.05,10 \
  --freq 145M --demo-terrain --radius 10k --cells 31 > echoes.json
python3 -m sdrdsp bearing switch --skyline sky.json --reflectors echoes.json 46.5 7.0 \
  --look   0 -60 -65 -60 --look  45 -60 -65 -60 --look  60 -60 -50 -60 \
  --look  90 -60 -65 -60 --look 135 -60 -65 -60 --look 180 -60 -65 -60 \
  --look 225 -60 -65 -60 --look 270 -60 -65 -60 --look 315 -60 -65 -60
```

The `terrain` result shows a skyline about 7° above horizontal at 60°.
The closest entry in `reflections` is near 61°, with about 18 µs of modeled
extra travel time compared with the direct path. The sweep measures power
only. It cannot verify that delay or show that this terrain caused the peak.
Repeat from another site and keep the original readings.

## Use your own terrain

Use the same receiving position, height above ground and terrain tiles as
the trial. With [local tiles](propagation.md#terrain), omit `--demo-terrain`.
For reflections, enter the receiver first and the known beacon second and
use the beacon frequency. The export omits the endpoints and frequency, so
keep those with your notes. Supplying the wrong receiving coordinates can
make the same cells appear in entirely different directions.

| File | What the lookup reports |
| --- | --- |
| `prop horizon` | The nearest 5° sample, wrapping at north. Halfway between samples it takes the clockwise one. Tile coverage is unverified because this export has no coverage flags. |
| `sdrdsp.panel horizon` | The highest elevation sampled in the sector containing the bearing, out to 50 km. Only a single antenna height and complete reported tile coverage without voids are accepted. |
| `prop reflectors` | Of the ten or fewer exported terrain cells, those within 5° of each bearing, nearest in angle first. The 5° window is just a comparison rule. A missing match leaves other reflection paths possible. |

To export the survey sectors for one height, use an even sector width from
2° to 90° that divides 360°. A 10° sector starting at 90° covers headings
from 90° up to but excluding 100°.

```sh
python3 -m sdrdsp.panel horizon --lat 46.5 --lon 7.0 --agl 10 --step 10 > survey-sky.json
```

Each optional export must be a regular JSON file up to 32 KiB. Each lookup
handles up to 128 candidate entries. If the file is unreadable,
incomplete or invalid, or there are no discrete candidates, the corresponding
result reports `available: false` with a warning. A skyline cannot tell you
the height or range of an unknown source. Buildings, vegetation and changes
in propagation can all affect which path you receive.
