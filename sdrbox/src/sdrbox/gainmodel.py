"""The real gain stages of each radio, as the drivers expose them.

A single "gain" number hides what each radio really has. This module knows
the stages, their ranges and steps (taken from the driver sources: libairspy,
SoapyAirspy, SoapyRTLSDR, SoapyHackRF, libbladeRF), and turns one *setting*
into what every program needs:

    rtlsdr   TUNER 0-49.6 dB in 29 steps (R820T/R828D table), or the
             radio's own AGC
    airspy   LNA, MIX, VGA 0-15 each; or a linearity / sensitivity preset
             0-21 (libairspy's tables), which is what airspy_adsb,
             AIS-catcher and acarsdec take
    hackrf   AMP 0/14 (SoapySDR setting; about 11 dB real gain), LNA 0-40 dB (8 dB steps), VGA 0-62 dB (2 dB steps)
    bladerf  lna 0/3/6 dB (bypass/mid/max), rxvga1 5-30 dB, rxvga2 0-30 dB
             (3 dB steps); bladeRF 1 (x40/x115)

A setting is a small dict, stored as JSON:

    {"stages": {"TUNER": 33.8}}                         RTL-SDR
    {"preset": "linearity", "step": 14}                 Airspy preset
    {"stages": {"LNA": 10, "MIX": 6, "VGA": 9}}         Airspy by hand
    {"stages": {"AMP": 0, "LNA": 32, "VGA": 24}}        HackRF
    {"stages": {"lna": 6, "rxvga1": 30, "rxvga2": 9}}   bladeRF

`station_knobs` maps it onto the station keys the command builders already
read (gain, vga_gain, amp, lna/vga1/vga2), and `soapy_elements` onto the
per-element gains sdrdsp sets through SoapySDR ($SDRDSP_GAIN_ELEMENTS).

The *ladder* is the ordered list of settings the auto-tuner walks, from
least to most gain, raising the front-end stages first (they set the noise
figure) and the baseband stages last.

Pure Python: sdrbox imports it without numpy or GNU Radio.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

# R820T / R828D tuner gains in dB (librtlsdr r82xx_gains / 10), as rtl_test lists them.
RTL_GAINS = (
    0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4,
    28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6,
)  # fmt: skip

# libairspy airspy.c: index = 21 - step (step 21 is the most gain).
_AIRSPY = {
    "linearity": {
        "VGA": (13, 12, 11, 11, 11, 11, 11, 10, 10, 10, 10, 10, 10, 10, 10, 10, 9, 8, 7, 6, 5, 4),
        "MIX": (12, 12, 11, 9, 8, 7, 6, 6, 5, 0, 0, 1, 0, 0, 2, 2, 1, 1, 1, 1, 0, 0),
        "LNA": (14, 14, 14, 13, 12, 10, 9, 9, 8, 9, 8, 6, 5, 3, 1, 0, 0, 0, 0, 0, 0, 0),
    },
    "sensitivity": {
        "VGA": (13, 12, 11, 10, 9, 8, 7, 6, 5, 5, 5, 5, 5, 4, 4, 4, 4, 4, 4, 4, 4, 4),
        "MIX": (12, 12, 12, 12, 11, 10, 10, 9, 9, 8, 7, 4, 4, 4, 3, 2, 2, 1, 0, 0, 0, 0),
        "LNA": (14, 14, 14, 14, 14, 14, 14, 14, 14, 13, 12, 12, 9, 9, 8, 7, 6, 5, 3, 2, 1, 0),
    },
}
AIRSPY_PRESETS = tuple(_AIRSPY)
AIRSPY_STEPS = 22  # 0..21


@dataclass(frozen=True)
class Stage:
    name: str  # SoapySDR element name
    lo: float
    hi: float
    step: float
    label: str
    values: tuple[float, ...] = ()  # a fixed table instead of lo..hi/step

    def snap(self, value: float) -> float:
        if self.values:
            return min(self.values, key=lambda v: abs(v - value))
        v = min(self.hi, max(self.lo, float(value)))
        n = round((v - self.lo) / self.step)
        return round(self.lo + n * self.step, 3)

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "min": self.lo,
            "max": self.hi,
            "step": self.step,
            "label": self.label,
        }
        if self.values:
            d["values"] = list(self.values)
        return d


RX_STAGES: dict[str, tuple[Stage, ...]] = {
    "rtlsdr": (Stage("TUNER", 0, 49.6, 0.1, "tuner (R820T)", RTL_GAINS),),
    "airspy": (
        Stage("LNA", 0, 15, 1, "LNA (RF)"),
        Stage("MIX", 0, 15, 1, "mixer"),
        Stage("VGA", 0, 15, 1, "VGA (IF)"),
    ),
    "hackrf": (
        Stage("AMP", 0, 14, 14, "RF amp (front, easy to overload)"),
        Stage("LNA", 0, 40, 8, "LNA (IF)"),
        Stage("VGA", 0, 62, 2, "VGA (baseband)"),
    ),
    "bladerf": (
        Stage("lna", 0, 6, 3, "LNA (0 bypass, 3 mid, 6 max)"),
        Stage("rxvga1", 5, 30, 1, "RX VGA1 (RF)"),
        Stage("rxvga2", 0, 30, 3, "RX VGA2 (baseband)"),
    ),
}

TX_STAGES: dict[str, tuple[Stage, ...]] = {
    "hackrf": (
        Stage("AMP", 0, 14, 14, "TX amp (tx_console allow_amp)"),
        Stage("VGA", 0, 47, 1, "TX VGA"),
    ),
    "bladerf": (
        Stage("txvga1", -35, -4, 1, "TX VGA1"),
        Stage("txvga2", 0, 25, 1, "TX VGA2"),
    ),
}

# What the radio does when nothing is set (the programs' own defaults).
AGC_NOTE = {
    "rtlsdr": "tuner AGC (the programs' 'auto')",
    "airspy": "LNA + mixer AGC (the programs' 'auto')",
    "hackrf": "no AGC: programs start at LNA 40, VGA 28 (readsb: LNA 32, VGA 48)",
    "bladerf": "fixed defaults: lna max, vga1 10, vga2 6",
}

DRIVERS = tuple(RX_STAGES)

# A HackRF's overall gain when nothing is set: LNA 40, VGA 28. On a real one it heard 4 dB
# (100 MHz) to 10 dB (433, 868 MHz) weaker signals than LNA 32, VGA 16 (issue 645). On the
# FM band VGA 16 costs 1 dB and leaves 12 dB more room. The same as sdrdsp/devices.py.
HACKRF_START, HACKRF_START_FM = 68, 56
HACKRF_FM_HZ = (76e6, 108e6)  # Japan's too


def hackrf_start(low: float | None = None, high: float | None = None) -> int:
    """The overall gain a HackRF starts with when it looks at low to high."""
    if low is None or high is None:
        return HACKRF_START
    fm = low < HACKRF_FM_HZ[1] and high > HACKRF_FM_HZ[0]
    return HACKRF_START_FM if fm else HACKRF_START


def hackrf_stages(gain: float) -> dict[str, int]:
    """An overall gain as sdrdsp/gainenv.py shares it out: LNA first, then VGA, the
    amplifier off."""
    left = min(102, max(0, int(gain)))
    lna = min(40, left // 8 * 8)
    return {"AMP": 0, "LNA": lna, "VGA": (left - lna) // 2 * 2}


class GainError(ValueError):
    pass


def stages(driver: str, tx: bool = False) -> tuple[Stage, ...]:
    table = TX_STAGES if tx else RX_STAGES
    if driver not in table:
        raise GainError(f"no {'TX' if tx else 'RX'} gain stages known for {driver!r}")
    return table[driver]


def airspy_stages(preset: str, step: int) -> dict[str, int]:
    if preset not in _AIRSPY:
        raise GainError(f"Airspy preset is linearity or sensitivity, not {preset!r}")
    step = int(min(21, max(0, step)))
    idx = AIRSPY_STEPS - 1 - step
    return {name: _AIRSPY[preset][name][idx] for name in ("LNA", "MIX", "VGA")}


def nearest_linearity(st: dict[str, float]) -> int:
    """The linearity step closest to hand-set Airspy stages (for tools that take only presets)."""

    def dist(step: int) -> float:
        ref = airspy_stages("linearity", step)
        return sum((ref[k] - float(st.get(k, 0))) ** 2 for k in ref)

    return min(range(AIRSPY_STEPS), key=dist)


def normalize(driver: str, setting: Any) -> dict[str, Any]:
    """A clean setting: stages snapped to the radio's steps, unknown keys dropped.

    Accepts a plain number too (the old single `gain:`): RTL tuner dB,
    Airspy linearity step, HackRF LNA dB, bladeRF overall dB spread like
    SoapyBladeRF does.
    """
    if driver not in RX_STAGES:
        raise GainError(f"no gain stages known for {driver!r}")
    if isinstance(setting, bool):
        raise GainError("a gain setting is a number or a mapping")
    if isinstance(setting, int | float):
        return normalize(driver, _from_number(driver, float(setting)))
    if not isinstance(setting, dict):
        raise GainError(f"a gain setting is a number or a mapping, got {setting!r}")
    if driver == "airspy" and "preset" in setting:
        preset = str(setting["preset"])
        if preset not in _AIRSPY:
            raise GainError(f"Airspy preset is linearity or sensitivity, not {preset!r}")
        try:
            step = int(setting.get("step", 10))
        except (TypeError, ValueError):
            raise GainError(
                f"Airspy preset step must be 0-21, got {setting.get('step')!r}"
            ) from None
        if not 0 <= step <= 21:
            raise GainError(f"Airspy preset step must be 0-21, got {step}")
        return {"preset": preset, "step": step}
    raw = setting.get("stages", setting)
    if not isinstance(raw, dict):
        raise GainError("stages must be a mapping like {LNA: 32, VGA: 20}")
    known = {s.name.lower(): s for s in RX_STAGES[driver]}
    out: dict[str, float] = {}
    for k, v in raw.items():
        stage = known.get(str(k).lower())
        if stage is None:
            names = ", ".join(s.name for s in RX_STAGES[driver])
            raise GainError(f"{driver} has no gain stage {k!r} (stages: {names})")
        try:
            value = float(v)
        except (TypeError, ValueError):
            raise GainError(f"stage {k}: {v!r} is not a number") from None
        if not math.isfinite(value) or not stage.lo - 1e-9 <= value <= stage.hi + 1e-9:
            raise GainError(f"{driver} {stage.name} is {stage.lo:g} to {stage.hi:g} dB, not {v}")
        out[stage.name] = stage.snap(value)
    if not out:
        raise GainError("a gain setting needs at least one stage")
    # Stages left out keep the defaults the programs use, written out so the
    # setting means the same thing everywhere.
    for s, d in _DEFAULTS[driver].items():
        out.setdefault(s, d)
    return {"stages": {s.name: out[s.name] for s in RX_STAGES[driver] if s.name in out}}


_DEFAULTS: dict[str, dict[str, float]] = {
    "rtlsdr": {},
    "airspy": {"LNA": 10, "MIX": 6, "VGA": 9},
    "hackrf": {"AMP": 0, "LNA": 32, "VGA": 40},
    "bladerf": {"lna": 6, "rxvga1": 10, "rxvga2": 6},
}


def _from_number(driver: str, g: float) -> dict[str, Any]:
    if driver == "rtlsdr":
        return {"stages": {"TUNER": g}}
    if driver == "airspy":
        return {"preset": "linearity", "step": round(min(21, max(0, g)))}
    if driver == "hackrf":
        return {"stages": {"LNA": min(40, max(0, g))}}
    # bladeRF: LNA first, then VGA1, then VGA2 (the order libbladeRF fills them)
    left = g + 6  # overall gain in Soapy counts from -6 (lna 0 + vga1 5 + vga2 0 - offset)
    lna = 6 if left >= 6 else (3 if left >= 3 else 0)
    left -= lna
    vga1 = min(30, max(5, 5 + left))
    left -= vga1 - 5
    return {"stages": {"lna": lna, "rxvga1": vga1, "rxvga2": min(30, max(0, left))}}


def resolved_stages(driver: str, setting: dict[str, Any]) -> dict[str, float]:
    """Stage values the radio ends up with."""
    s = normalize(driver, setting)
    if "preset" in s:
        return {k: float(v) for k, v in airspy_stages(s["preset"], s["step"]).items()}
    return dict(s["stages"])


def total_db(driver: str, setting: dict[str, Any]) -> float:
    """Sum of the stages: dB for RTL, HackRF and bladeRF; Airspy stages are
    register indices of roughly 1-1.5 dB, so it is a relative figure there."""
    stages = resolved_stages(driver, setting)
    if driver == "hackrf" and stages["AMP"]:
        # SoapyHackRF exposes the switch as 0 or 14. The effective gain
        # varies with frequency. Use the manufacturer's nominal estimate.
        stages["AMP"] = 11
    return round(sum(stages.values()), 1)


def label(driver: str, setting: dict[str, Any]) -> str:
    s = normalize(driver, setting)
    if "preset" in s:
        return f"{s['preset']} {s['step']}"
    st = s["stages"]
    if driver == "rtlsdr":
        return f"{st['TUNER']:g} dB"
    return " ".join(f"{k} {v:g}" for k, v in st.items())


def same(driver: str, a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    try:
        return normalize(driver, a) == normalize(driver, b)
    except GainError:
        return False


def soapy_elements(driver: str, setting: dict[str, Any]) -> dict[str, float]:
    """Per-element gains for SoapySDR (sdrdsp)."""
    return resolved_stages(driver, setting)


STAGES_TEXT = re.compile(r"[A-Za-z0-9]{1,16}=-?\d{1,3}(?:\.\d{1,2})?")


def stored_stages(value: Any) -> str | None:
    """The stages a measurement names ("LNA=9,MIX=6,VGA=11"), or None."""
    if not isinstance(value, str) or len(value) > 120:
        return None
    return value if all(map(STAGES_TEXT.fullmatch, value.split(","))) else None


def elements_env(elements: dict[str, float]) -> str:
    """$SDRDSP_GAIN_ELEMENTS value: 'LNA=32,VGA=24,AMP=0'."""
    return ",".join(f"{k}={v:g}" for k, v in elements.items())


def station_knobs(driver: str, setting: dict[str, Any]) -> tuple[float | None, dict[str, Any]]:
    """(gain, extra keys) for the command builders (sdrbox/commands.py).

    The programs that open the radio themselves take these: rtl_* / readsb /
    AIS-catcher / acarsdec on an RTL (tuner dB), airspy_adsb / AIS-catcher /
    acarsdec on an Airspy (linearity step), readsb / AIS-catcher on a HackRF
    (gain = LNA, vga_gain, amp), bladeRF_adsb (lna min|mid|max, vga1, vga2).
    """
    s = normalize(driver, setting)
    if driver == "rtlsdr":
        return s["stages"]["TUNER"], {}
    if driver == "airspy":
        if "preset" in s:
            extra = {"airspy_preset": s["preset"]} if s["preset"] != "linearity" else {}
            return float(s["step"]), extra
        return float(nearest_linearity(s["stages"])), {}
    st = s["stages"]
    if driver == "hackrf":
        return st["LNA"], {"vga_gain": int(st["VGA"]), "amp": bool(st["AMP"])}
    lna = {0: "min", 3: "mid", 6: "max"}[int(st["lna"])]
    return None, {"lna": lna, "vga1": int(st["rxvga1"]), "vga2": int(st["rxvga2"])}


# -- the auto-tuner's ladder --------------------------------------------------


def ladder(driver: str, *, airspy_preset: str = "linearity", rx_amp: bool = False) -> list[dict]:
    """Settings from least to most gain, front-end stages raised first."""
    if driver == "rtlsdr":
        return [{"stages": {"TUNER": g}} for g in RTL_GAINS]
    if driver == "airspy":
        return [{"preset": airspy_preset, "step": n} for n in range(AIRSPY_STEPS)]
    if driver == "hackrf":
        # The LNA first: at the same total it is never the worse share (issue 645).
        steps = [(lna, 16) for lna in range(0, 41, 8)]
        steps += [(40, v) for v in range(20, 61, 4)] + [(40, 62)]
        out = [{"stages": {"AMP": 0, "LNA": a, "VGA": b}} for a, b in steps]
        if rx_amp:  # the amp sits in front: big noise figure gain, big overload risk
            out += [
                {"stages": {"AMP": 14, "LNA": a, "VGA": b}}
                for a, b in ((24, 20), (32, 20), (32, 28), (40, 32))
            ]
        return out
    if driver == "bladerf":
        steps = [(0, 5, 0), (3, 5, 0)] + [(6, v1, 0) for v1 in range(5, 31, 5)]
        steps += [(6, 30, v2) for v2 in range(3, 31, 3)]
        return [{"stages": {"lna": a, "rxvga1": b, "rxvga2": c}} for a, b, c in steps]
    raise GainError(f"no gain ladder for {driver!r}")


def ladder_index(driver: str, rungs: list[dict], setting: dict | None) -> int | None:
    if setting is None:
        return None
    for i, r in enumerate(rungs):
        if same(driver, r, setting):
            return i
    return None


# -- bands: where a stored setting applies ------------------------------------

FM_HZ = (87.5e6, 108e6)
# Narrow bands first: the first match wins.
BANDS: tuple[tuple[str, float, float], ...] = (
    ("ism433", 433.05e6, 434.79e6),
    ("pmr446", 446.0e6, 446.2e6),
    ("dapnet", 439.9e6, 440.0e6),
    ("noaa-wx", 162.4e6, 162.55e6),
    ("ais", 161.9e6, 162.1e6),
    ("hydrogen", 1420.0e6, 1421.0e6),
    ("adsb", 1085e6, 1095e6),
    ("lf", 0, 0.3e6),
    ("mw", 0.3e6, 1.8e6),
    ("160m", 1.8e6, 2.0e6),
    ("80m", 3.5e6, 4.0e6),
    ("60m", 5.3e6, 5.45e6),
    ("40m", 7.0e6, 7.3e6),
    ("30m", 10.1e6, 10.15e6),
    ("20m", 14.0e6, 14.35e6),
    ("17m", 18.068e6, 18.168e6),
    ("15m", 21.0e6, 21.45e6),
    ("12m", 24.89e6, 24.99e6),
    ("cb", 26.96e6, 27.41e6),
    ("10m", 28.0e6, 29.7e6),
    ("hf", 1.8e6, 30e6),
    ("6m", 50e6, 54e6),
    ("4m", 70e6, 70.5e6),
    ("fm", *FM_HZ),  # other edges in some countries: band_of(freq, regions.fm_band(config))
    ("navaid", 108e6, 118e6),
    ("airband", 118e6, 137e6),
    ("wxsat", 137e6, 138e6),
    ("2m", 144e6, 148e6),
    ("marine", 156e6, 163e6),
    ("dab", 174e6, 240e6),
    ("1.25m", 222e6, 225e6),
    ("70cm", 420e6, 450e6),
    ("ism868", 863e6, 870e6),
    ("ism915", 902e6, 928e6),
    ("23cm", 1240e6, 1300e6),
    ("l-band", 1525e6, 1559e6),
    ("gnss-l1", 1559e6, 1610e6),
    ("ism2400", 2400e6, 2500e6),
    ("5.8g", 5650e6, 5925e6),
)
BAND_NAMES = tuple(b[0] for b in BANDS)


def _bands(fm: tuple[float, float]) -> Iterator[tuple[str, float, float]]:
    return ((name, *(fm if name == "fm" else (lo, hi))) for name, lo, hi in BANDS)


def band_of(freq: float | None, fm: tuple[float, float] = FM_HZ) -> str:
    """Named band of a frequency, else the nearest MHz, like '~150M'.

    Gain is stored per band: noise, signal levels and overload risk change
    with the band, not from one channel to the next inside it. `fm` is where
    broadcast FM is in the station's country.
    """
    if freq is None:
        return "any"
    f = float(freq)
    for name, lo, hi in _bands(fm):
        if lo <= f < hi:
            return name
    if f <= 0:
        return "any"
    # All positive frequencies below 30 MHz already have a named band.
    # Keep the existing 1 MHz keys, including round-to-even at half MHz.
    return f"~{round(f / 1e6):g}M"


def band_range(band: str, fm: tuple[float, float] = FM_HZ) -> tuple[float, float] | None:
    for name, lo, hi in _bands(fm):
        if name == band:
            return lo, hi
    return None


def path_tag(offset: int = 0, settings: dict | None = None) -> str:
    """What sits in front of the radio changes the noise: upconverter, direct
    sampling, transverter. A stored setting only applies to the same path."""
    tags = []
    if offset:
        tags.append(f"up{offset / 1e6:g}M")
    s = {str(k).lower(): str(v).lower() for k, v in (settings or {}).items()}
    if s.get("direct_samp") in ("1", "2"):
        tags.append("direct")
    if s.get("xb200") not in (None, "", "disabled", "bypass"):
        tags.append("xb200")
    # The bias tee powers an LNA in front of the radio: another path. Each
    # driver spells it its own way (sdrbox/biastee.py).
    if any(s.get(k) in ("true", "1", "on") for k in ("biastee", "bias_tx", "biastee_rx")):
        tags.append("biastee")
    return "+".join(tags)
