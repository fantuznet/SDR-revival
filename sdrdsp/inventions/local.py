"""The inventions in another country: other frequencies, or a reason why not.

The tables in live.py and guide.py are those of Europe. Here they change with
the country (sdrdsp/localbands.py has the bands and their sources). `country` is
an ISO code, ITU1 to ITU3, or None, which leaves everything as it is.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from .. import localbands as lb

if TYPE_CHECKING:
    from .live import Live

Freqs = list[tuple[float, str]]
First = Callable[["str | None"], "tuple[float, str] | None"]


_NAMES = {
    "US": "the USA", "GB": "the United Kingdom", "CN": "China", "PH": "the Philippines",
    "ITU2": "the Americas", "ITU3": "ITU Region 3",
}  # fmt: skip


def place(country: str | None) -> str:
    """A country in a sentence: "Japan", "the USA"."""
    from ..countries.where import _borders

    code = country or "ITU1"
    return _NAMES.get(code) or _borders()["names"].get(code) or code


def _m(hz: float) -> str:
    return f"{hz / 1e6:.6g}"


def _aprs(country: str | None) -> tuple[float, str] | None:
    hz = lb.aprs_hz(country)
    return None if hz == lb.APRS_HZ[1] else (hz, f"APRS in {place(country)}")


def _handhelds(country: str | None) -> tuple[float, str] | None:
    """A channel of the licence-free handhelds, where PMR446 does not exist."""
    if country not in lb.HANDHELDS:
        return None
    other = lb.HANDHELDS[country]
    return other.channel, f"a channel of {other.name}"


def _america(hz: float, what: str) -> First:
    return lambda country: (hz, what) if lb.region(country) == 2 else None


def _vlf(country: str | None) -> tuple[float, str] | None:
    # Both lists of SID observers have these: Stanford SOLAR Center and AAVSO.
    return {
        2: (24.0e3, "NAA (Cutler, Maine) 24.0 kHz"),
        3: (19.8e3, "NWC (North West Cape, Australia) 19.8 kHz"),
    }.get(lb.region(country))


def _census(country: str | None) -> tuple[float, str] | None:
    # 433.92 MHz is an amateur band in Japan; elsewhere sensors are found there too.
    s = lb.SENSORS["JP"] if country == "JP" else None
    return (s.freq, f"{s.text}: Japan's band for sensors and meters") if s else None


def _broadcast(country: str | None) -> tuple[float, str] | None:
    if country == "JP":
        return 80.0e6, "any FM broadcast station (76-99 MHz in Japan): give its frequency"
    if lb.region(country) == 2:
        return 98.1e6, "any FM broadcast station (88-108 MHz, odd tenths): give its frequency"
    return None


# The FM band ends at 99 MHz there (broadcastbands.py): none of Europe's slices fit.
_JAPAN_FM: Freqs = [
    (82e6, "the lower part of the FM band, which is 76-99 MHz there"),
    (77.2e6, "76-78.4 MHz: the bottom of the band"),
    (97.8e6, "96.6-99 MHz: the top of the band"),
]

# Where an invention listens when nobody says: (Hz, what is there), None as in Europe.
_FIRST: dict[str, First] = {
    "band-music": lambda country: (
        (80e6, "a 2.5 MHz slice of the FM band there") if country == "JP" else None
    ),
    "fm-stations": lambda country: _JAPAN_FM[0] if country == "JP" else None,
    "aprs": _aprs,
    "ism-census": _census,
    "trunk-id": _handhelds,
    "tetra": _america(
        460e6, "450-470 MHz: company networks (most of 420-450 MHz is an amateur band)"
    ),
    "dmr": _america(443e6, "440-450 MHz: amateur 70 cm repeaters"),
    "sid": _vlf,
    "talk-o-meter": _broadcast,
}

# Carriers that keep perfect time, for `clocks`: the 10 MHz of the GPSDO works
# everywhere, these are heard on the air. From sdrbox's region files; JJY from NICT.
_TIME = {
    "DCF77": (77.5e3, "DCF77 (Mainflingen, Germany) 77.5 kHz"),
    "MSF": (60e3, "MSF (Anthorn, United Kingdom) 60 kHz"),
    "ALS162": (162e3, "ALS162 (Allouis, France) 162 kHz"),
    "WWV": (10e6, "WWV (Fort Collins, Colorado) on the air, also 5, 15 and 20 MHz"),
    "WWVB": (60e3, "WWVB (Fort Collins, Colorado) 60 kHz"),
    "CHU": (7.85e6, "CHU (Ottawa, Canada) 7.850 MHz"),
    "JJY": (40e3, "JJY (Mount Otakadoya) 40 kHz, and 60 kHz from Mount Hagane"),
}
_TIME_AT = {
    **dict.fromkeys(("AT", "CH", "DE", "IT"), ("DCF77",)),
    **dict.fromkeys(("FR", "ES"), ("ALS162",)),
    "GB": ("MSF",),
    "US": ("WWV", "WWVB", "CHU"),
    "CA": ("CHU", "WWV", "WWVB"),
    "JP": ("JJY",),
}


def absent(name: str, country: str | None) -> str | None:
    """Why the invention makes no sense in a country, None when it does."""
    if name == "pmr446" and lb.pmr446(country) is False:
        other = lb.HANDHELDS.get(country or "")
        if other is None:
            return f"PMR446 is a European service, there is none in {place(country)}"
        lo, hi = _m(other.low - 50e3), _m(other.high + 50e3)
        return (
            f"PMR446 is a European service, there is none in {place(country)}. The licence-free "
            f"handhelds there are {other.text}: "
            f"sdrdsp invent live spectrum-watch <radio> --span {lo}M:{hi}M shows them"
        )
    if name == "meteors" and lb.region(country) != 1:
        return (
            "the GRAVES radar is in France, and meteor echoes reach about 2000 km. Give --freq "
            "of a strong transmitter 500 to 2000 km away, 1 kHz below its carrier"
        )
    if name == "echo-tof" and (lb.region(country) == 2 or country == "JP"):
        return (
            f"it listens to a DAB+ block, and there is no DAB in {place(country)}. Give "
            "--freq of another signal at least 1.5 MHz wide, or join two cables"
        )
    return None


def doubt(name: str, country: str | None) -> str | None:
    """What nobody here could find out, for a note at the start."""
    if name == "pmr446" and lb.pmr446(country) is None:
        return f"no source here says whether PMR446 exists in {place(country)}"
    return None


def adapt(name: str, lv: Live, country: str | None) -> Live:
    """The live settings of an invention where the receiver is."""
    first = _FIRST.get(name)
    if first is None or (found := first(country)) is None:
        return lv
    # The hint of the text ones names the decoder, not the frequency.
    return replace(lv, freq=found[0], hint=found[1] if lv.kind == "iq" else lv.hint)


def freqs(name: str, table: Freqs, country: str | None) -> Freqs:
    """The frequencies to try there, the first one first."""
    if country is None:
        return table
    if absent(name, country):
        return []
    if name == "clocks":
        return table + [_TIME[t] for t in _TIME_AT.get(country, ())]
    if name == "fm-stations" and country == "JP":
        return list(_JAPAN_FM)
    out = list(table)
    if name == "ism-census" and lb.region(country) != 1:
        # 868 MHz is Europe's; the band there instead, if a source has it.
        out = [(f, what) for f, what in table if f != 868.3e6]
        if country != "JP" and (s := lb.sensors(country)):
            out.insert(1, (s.freq, f"{s.text}: sensors and meters"))
    first = _FIRST[name](country) if name in _FIRST else None
    if first is None:
        return out
    return [first, *(x for x in out if x[0] != first[0])]


def command(how: str, freq: float | None, usual: float | None) -> str:
    """A recording command for the frequency used there."""
    from .guide import _mhz

    if not how or not freq or not usual or freq == usual:
        return how
    return how.replace(f" {_mhz(usual)} ", f" {_mhz(freq)} ")


def tip(text: str, country: str | None) -> str:
    """The example band of a tip is Europe's 863-870 MHz."""
    s = lb.sensors(country)
    return text.replace("863M:870M", f"{_m(s.low)}M:{_m(s.high)}M") if s else text
