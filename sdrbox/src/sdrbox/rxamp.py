"""The HackRF's receive amplifier: which running stations have it on.

It sits between the antenna and every filter, and -5 dBm at the socket is the most it
takes. A transmission of the box can be stronger than that at the next antenna, on any
frequency, so the TX guard asks here which stations to pause (docs/transmit.md).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from . import openwebrx
from .config import ConfigError, Station

# SoapyHackRF spreads an overall gain over the stages and switches the amplifier on
# above this many dB (setGain in its Settings.cpp: half of the LNA and of the VGA).
OVERALL_WITHOUT = 51.0
WHY = "its receive amplifier is on: a strong signal on any frequency can break it"


def has_amp(gain: Any) -> bool:
    """Does this gain switch the amplifier on? A number, "AMP=14,LNA=16", or stages."""
    if isinstance(gain, dict):
        parts = {str(k).strip().upper(): v for k, v in gain.items()}
    else:
        try:
            return float(gain) > OVERALL_WITHOUT
        except (TypeError, ValueError):
            pairs = (part.partition("=") for part in str(gain or "").split(","))
            parts = {name.strip().upper(): value for name, _, value in pairs}
    try:
        return float(parts.get("AMP") or 0) > 0
    except (TypeError, ValueError):
        return False


def switched_on(st: Station, store: dict, profiles: Iterable[Any] = ()) -> bool:
    """Does a station on a HackRF receive with the amplifier on?

    store: what the gain store holds. profiles: the station's OpenWebRX+ bands, any of
    which a listener can open."""
    if st.run == "free":
        return False  # nobody knows, and there is nothing to pause
    stages = st.extra.get("gain_stages")
    if st.run == "openwebrx":
        bands = (store.get("openwebrx") or {}).get(openwebrx.device_id(st.device)) or {}
        written = [values[-1] for values in (bands.get("ours") or {}).values() if values]
        gains = [stages, st.gain, *written, *(bands.get("hand") or {}).values()]
        gains += [p.extra.get("rf_gain") for p in profiles]
        return any(map(has_amp, gains))
    # The launcher's word for a station it set the gain of (gain.py).
    applied = None if st.manual_only else (store.get("applied") or {}).get(st.name)
    if applied and applied.get("setting"):
        return has_amp(applied["setting"].get("stages"))
    if isinstance(stages, dict):
        return has_amp(stages)
    if st.extra.get("amp"):
        return True
    return st.run == "sdrdsp" and has_amp(st.gain)


def _bands(config: Any, st: Station) -> list[Any]:
    if st.run != "openwebrx":
        return []
    try:
        bridge = openwebrx.section_for(config)
    except ConfigError:
        return []
    named = openwebrx.expand(st.profiles, bridge.profiles)
    return [p for pid, _ in named if (p := bridge.profile(pid)) is not None]


def listening(manager: Any, stations: Iterable[Station]) -> dict[str, str]:
    """The stations among these that receive on a HackRF with its amplifier on -> why."""
    store = getattr(manager, "gain_store", None)
    data = store.read() if store is not None else {}
    out = {}
    for st in stations:
        spec = manager.config.devices.get(st.device)
        resolved = manager.resolved.get(st.device)
        device = resolved.device if resolved else None
        if (device.driver if device else spec and spec.match.get("driver")) != "hackrf":
            continue
        if switched_on(st, data, _bands(manager.config, st)):
            out[st.name] = WHY
    return out
