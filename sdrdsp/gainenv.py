"""Per-stage gains from sdrbox: $SDRDSP_GAIN_ELEMENTS.

sdrbox's gain tuner (sdrbox/gainmodel.py, docs/gain.md) knows each radio's
real stages (HackRF AMP/LNA/VGA, Airspy LNA/MIX/VGA, bladeRF lna/rxvga1/
rxvga2, RTL TUNER). It starts sdrdsp jobs with

    SDRDSP_GAIN_ELEMENTS="LNA=32,VGA=24,AMP=0"

and every place sdrdsp opens a radio through SoapySDR sets those elements
after the overall gain, so they win. Unset or empty: nothing changes.

An Airspy has no overall gain in dB. SoapyAirspy spreads a number over LNA,
mixer and VGA in that order, so 15 leaves the VGA at 0 (-12 dB) and weak
signals below the ADC's steps. `set_overall` reads 0 to 21 as a step of
libairspy's linearity preset instead, as airspy_adsb and sdrbox do.

A HackRF's amplifier follows the overall gain: SoapyHackRF switches it on above
51 dB. Measured on a real HackRF One: AMP=0 by name, set before the samples
start, does not switch it off again, and it stays on for the next programs too.
`set_overall` therefore gives an overall gain that agrees with a named AMP first.
It also shares a HackRF's gain out itself: LNA first, then VGA, and the amplifier
only when it is named. SoapyHackRF gives the VGA a third of the number, and the
noise of the radio then stays below the steps of its 8-bit converter (issue 645).
"""

from __future__ import annotations

import os

ENV = "SDRDSP_GAIN_ELEMENTS"

# libairspy airspy.c, airspy_linearity_*_gains: index = 21 - step (step 21 is
# the most gain). The same table as sdrbox/gainmodel.py.
AIRSPY_LINEARITY = {
    "LNA": (14, 14, 14, 13, 12, 10, 9, 9, 8, 9, 8, 6, 5, 3, 1, 0, 0, 0, 0, 0, 0, 0),
    "MIX": (12, 12, 11, 9, 8, 7, 6, 6, 5, 0, 0, 1, 0, 0, 2, 2, 1, 1, 1, 1, 0, 0),
    "VGA": (13, 12, 11, 11, 11, 11, 11, 10, 10, 10, 10, 10, 10, 10, 10, 10, 9, 8, 7, 6, 5, 4),
}
AIRSPY_TOP = 21
# The Airspy's AGC covers LNA and mixer only: the VGA keeps what the last
# program set, 0 after power-up. This is the VGA of linearity step 15.
AIRSPY_AGC_VGA = 11
# SoapyHackRF's overall gain: up to 51 dB without the amplifier, above it with.
HACKRF_TOP_AMP_OFF = 48
HACKRF_LEAST_AMP_ON = 52
HACKRF_TOP = 102  # LNA 40 and VGA 62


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


def airspy_stages(step: float) -> dict[str, int]:
    """The LNA, mixer and VGA registers of a linearity step (0 to 21)."""
    index = AIRSPY_TOP - min(AIRSPY_TOP, max(0, round(step)))
    return {name: table[index] for name, table in AIRSPY_LINEARITY.items()}


def hackrf_stages(gain: float) -> dict[str, int]:
    """A HackRF's stages for an overall gain: as much LNA as fits (8 dB steps), the rest
    VGA (2 dB steps), the amplifier off. The same as sdrbox/gainmodel.py."""
    left = min(HACKRF_TOP, max(0, int(gain)))
    lna = min(40, left // 8 * 8)
    return {"AMP": 0, "LNA": lna, "VGA": (left - lna) // 2 * 2}


def hackrf_total(gain: float, elements: dict[str, float]) -> float:
    """The overall gain to set before the stages, so that the amplifier is as they say."""
    amp = next((v for k, v in elements.items() if k.lower() == "amp"), None)
    if amp is None:
        return gain
    return max(gain, HACKRF_LEAST_AMP_ON) if amp > 0 else min(gain, HACKRF_TOP_AMP_OFF)


def set_overall(kind: str, gain: float, set_total, set_named, known=None) -> dict[str, float]:
    """Set a radio's overall gain, then sdrbox's per-stage gains, which win.

    set_total(dB) and set_named(name, dB) are the radio's own calls. Returns
    the stages that were set by name.
    """
    if kind == "airspy" and gain <= AIRSPY_TOP:
        return apply(set_named, {**airspy_stages(gain), **from_env()}, known)
    if kind == "airspyhf":  # its two stages, without SoapySDR's spreading of negative numbers
        lna = 6 if gain > 0 else 0
        rf = min(0, max(-48, 6 * round((gain - lna) / 6)))
        return apply(set_named, {"LNA": lna, "RF": rf, **from_env()}, known)
    if kind == "sdrplay":  # both stages are reductions: SoapySDR's spreading works backwards
        reduction = min(59, max(20, 59 - round(gain)))
        return apply(set_named, {"IFGR": reduction, **from_env()}, known)
    if kind == "hackrf":
        named = {name.upper(): db for name, db in from_env().items()}
        stages = {**hackrf_stages(gain), **named}
        set_total(float(hackrf_total(0, stages)))
        return apply(set_named, stages, known)
    set_total(float(gain))
    return apply(set_named, known=known)


def text(stages: dict[str, float]) -> str | None:
    """The stages in the form of $SDRDSP_GAIN_ELEMENTS, to store with a measurement."""
    return ",".join(f"{name}={value:g}" for name, value in stages.items()) or None


def after_agc(kind: str, set_named) -> None:
    """Set what a radio's AGC leaves alone. Call it after switching the AGC on."""
    if kind == "airspy":
        set_named("VGA", float(AIRSPY_AGC_VGA))
