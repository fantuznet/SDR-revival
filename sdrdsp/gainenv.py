"""Per-stage gains from sdrbox: $SDRDSP_GAIN_ELEMENTS.

sdrbox's gain tuner (sdrbox/gainmodel.py, docs/gain.md) knows each radio's
real stages (HackRF AMP/LNA/VGA, Airspy LNA/MIX/VGA, bladeRF lna/rxvga1/
rxvga2, RTL TUNER). It starts sdrdsp jobs with

    SDRDSP_GAIN_ELEMENTS="LNA=32,VGA=24,AMP=0"

and every place sdrdsp opens a radio through SoapySDR sets those elements
after the overall gain, so they win. Unset or empty: nothing changes.
"""

from __future__ import annotations

import os

ENV = "SDRDSP_GAIN_ELEMENTS"


def parse(text: str | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in (text or "").split(","):
        name, sep, value = part.strip().partition("=")
        if not sep or not name.strip():
            continue
        try:
            out[name.strip()] = float(value)
        except ValueError:
            continue
    return out


def from_env(env=None) -> dict[str, float]:
    return parse((os.environ if env is None else env).get(ENV))


def apply(set_named, elements: dict[str, float] | None = None, known=None) -> dict[str, float]:
    """Call set_named(name, dB) for each element the radio has.

    known: the radio's element names (listGains), or a function returning
    them, called only when there is something to set; names are matched
    without case. Returns what was set.
    """
    elements = from_env() if elements is None else elements
    if not elements:
        return {}
    if callable(known):
        known = known()
    names = {n.lower(): n for n in known} if known else None
    done = {}
    for name, value in elements.items():
        real = names.get(name.lower()) if names is not None else name
        if real is None:
            continue
        set_named(real, float(value))
        done[real] = float(value)
    return done
