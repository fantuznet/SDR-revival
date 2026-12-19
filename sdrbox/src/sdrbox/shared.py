"""Compile a station's inline channels into one bounded, receive-only capture."""

from __future__ import annotations

import json
import re

from . import biastee
from .units import parse_hz

MAX_CHANNELS = 8
MAX_APRS = 2
MAX_RATE = 10_000_000
MAX_WORK = 40_000_000  # channel filters x incoming samples/s, even with acceleration
MAX_PLAN = 8192
_CHANNEL_KEYS = {"name", "freq", "mode", "events", "threshold"}


def _hz(value) -> int:
    if isinstance(value, int | float | str) and len(str(value)) <= 32:
        return parse_hz(value)
    raise ValueError("shared capture needs a frequency and rate in Hz")


def channels(raw: dict) -> list[dict]:
    """Reject a bad group before preempting any other station on the receiver."""
    group = raw["channels"]
    if not isinstance(group, list) or not 2 <= len(group) <= MAX_CHANNELS:
        raise ValueError(f"shared capture needs 2 to {MAX_CHANNELS} channels")
    if {"receivers", "out", "events", "center", "settings"} & raw.keys() or raw.get("args"):
        raise ValueError("channels cannot override receivers, outputs, settings or command options")
    if "seconds" in raw and (type(raw["seconds"]) is not int or not 1 <= raw["seconds"] <= 86400):
        raise ValueError("shared capture seconds must be a whole number from 1 to 86400")
    if raw.get("source") is not None and not raw["source"][5:].strip():
        raise ValueError("shared replay requires a SigMF path after file:")
    center, rate = _hz(raw.get("freq")), _hz(raw.get("rate"))
    if not 0 < center <= 10e9 or not 48_000 <= rate <= MAX_RATE or len(group) * rate > MAX_WORK:
        raise ValueError(
            "check center frequency and rate (10 MS/s maximum, 40 MS/s across channels)"
        )
    names = set()
    result = []
    for ch in group:
        if not isinstance(ch, dict) or ch.keys() - _CHANNEL_KEYS:
            raise ValueError("channel fields are name, freq, mode, events and threshold")
        name = ch.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}", name):
            raise ValueError("channel names are 1 to 32 letters or digits with . _ -")
        if name.casefold() in names:
            raise ValueError(f"duplicate channel name {name!r}")
        names.add(name.casefold())
        freq, mode, kind = _hz(ch.get("freq")), ch.get("mode", "nbfm"), ch.get("events", "signal")
        if mode not in ("nbfm", "am") or kind not in ("signal", "morse", "aprs"):
            raise ValueError(f"{name}: use nbfm or am and signal, morse or aprs events")
        if freq <= 0 or abs(freq - center) + (6500 if mode == "nbfm" else 4500) > rate / 2:
            raise ValueError(f"{name}: channel is outside the shared passband")
        if kind == "aprs" and (mode != "nbfm" or "threshold" in ch):
            raise ValueError(f"{name}: aprs needs nbfm without a threshold")
        level = ch.get("threshold", -40)
        if isinstance(level, bool) or not isinstance(level, int | float) or not -160 <= level <= 0:
            raise ValueError(f"{name}: threshold must be -160 to 0 dBFS")
        result.append(dict(name=name, freq=freq, mode=mode, events=kind, threshold=level))
    if sum(c["events"] == "aprs" for c in result) > MAX_APRS:
        raise ValueError(f"at most {MAX_APRS} APRS channels per capture")
    return result


def plan(st, dev, spec, target: str) -> str:
    """The controller chooses the source once. A channel cannot name another device."""
    receiver = dict(
        device=target,
        center=st.freq,
        rate=st.rate,
        channel=channels({**st.extra, "freq": st.freq, "rate": st.rate}),
    )
    if not target.startswith("file:"):
        if (
            not dev.selectable_by_serial
            or not spec.matches(dev)
            or len(target.encode()) > biastee.MAX_SELECTOR_BYTES
        ):
            raise ValueError("shared capture requires an unambiguous radio serial")
        receiver.update(
            gain=st.gain,
            settings=biastee.radio_settings(st, spec, dev.driver),
            upconverter=st.offset,
            ppm=spec.ppm,
        )
    payload = json.dumps(receiver, separators=(",", ":"), allow_nan=False)
    if len(payload) > MAX_PLAN:
        raise ValueError("shared capture settings exceed 8 KiB")
    return payload
