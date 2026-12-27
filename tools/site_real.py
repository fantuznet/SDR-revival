"""The real captures of the demo website: site/captures/*.json.

tools/site_capture.py made those files on a box, without its position, times
or identities. Here each one is checked again, and the aircraft coverage is
turned into what the dashboard's 3D reception map asks for, by the same code
that answers it on a box. site/assets/replay.js serves the answers for
`dashboard/spectrum.html?capture=coverage-0`.
"""

from __future__ import annotations

import calendar
import json
import random
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import site_capture

ROOT = Path(__file__).resolve().parents[1]
CAPTURES = ROOT / "site" / "captures"
ANTENNA_M = 10.0  # above the ground; the real height is not in the file
PER_SQUARE = 4  # dots drawn in a square at most: its real count is rounded anyway


def load() -> dict[str, dict]:
    """The captures there are, by name: coverage, gain."""
    return {
        p.stem: site_capture.check(json.loads(p.read_text(encoding="utf-8")))
        for p in sorted(CAPTURES.glob("*.json"))
    }


def reception(doc: dict, index: int) -> dict:
    """The 3D reception map's answers for one radio of the coverage file.

    Within its square the exact place of a reception is not known: each dot
    stands at a random place inside it."""
    from sdrbox.reach3d import Place, who_bit
    from sdrbox.reception import History, Reception

    got, home = doc["captures"][index], tuple(doc["spot"])
    month = time.strptime(got["month"], "%Y-%m")
    now = calendar.timegm(month) + 27 * 86400.0
    radio, rng = got["radio"], random.Random(index)
    la0, lo0, high = doc["grid"]

    def no_terrain(*_args, **_kwargs):
        from sdrbox.invent import PanelError

        raise PanelError("The land is left out of this capture.")

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "reception.db"
        hist = History(path)
        sid = hist.add_setup(0.0, "Real antenna, place moved", home)
        place = Place(home, 0.0, {}, lambda device: ANTENNA_M)
        cells: dict[tuple, list] = {}
        from sdrbox.reach3d import merge

        for n_square, (la, lo, k, step) in enumerate(got["squares"]):
            total = max(1, round(10 ** (step / 2)))
            dots = min(total, PER_SQUARE)
            for dot in range(dots):
                heard = {
                    "lat": (la + rng.random()) * la0,
                    "lon": (lo + rng.random()) * lo0,
                    "alt_m": (k + rng.random()) * high,
                    "level": None,
                }
                # At least two aircraft were in the square (site_capture.MIN_AIRCRAFT).
                cell = place.cell(heard, "adsb", radio, f"{n_square}-{dot % 2}", now, None)
                if cell is None:
                    continue
                key, values = cell
                values[0] = max(1, total // dots)
                values[1] |= who_bit(f"{n_square}+")
                merge(cells, (int(now // 86400), *key), values)
        hist.add({sid: cells})
        hist.close()
        manager = SimpleNamespace(
            settings=SimpleNamespace(demo=False, location=home),
            resolved={radio: None},
        )
        box = Reception(manager, path, panel=no_terrain, clock=lambda: now)
        try:
            answers = {
                "/api/reception": box.answer(30),
                # The squares say where something was heard, not how often it was missed.
                "/api/reception/space": box.space(30) | {"watched": None},
                # One antenna: the chapter says what a second one takes, not the demo's numbers.
                "/api/reception/two": next(p for p in box.parts if p.name == "two").answer(30),
                "/api/reception/site": box.site(),
                "/api/reception/trend": box.trend(),
            }
        finally:
            box.close()
    days = f"{got['days']} day{'s' if got['days'] != 1 else ''}"
    when = time.strftime("%B %Y", month)
    return {
        "about": (
            f"Real aircraft receptions: {radio}, {days} in {when}. The antenna is drawn at a"
            f" random spot in {doc['place']}, not where it stands."
        ),
        "answers": answers,
    }
