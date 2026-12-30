"""Controller side of the optional, one-shot sdrdsp edge-iq station."""

from __future__ import annotations

import re
import sys

from . import biastee
from .units import parse_hz

# sdrdsp is packaged independently. The wire limits are checked at both ends.
CHANNELS = (48_000, 96_000, 192_000, 240_000, 288_000, 576_000)
MAX_BYTES = 256 * 1024 * 1024
MAX_SECONDS = 300


def validate(raw: dict) -> None:
    if raw.get("command") != "edge-iq":
        raise ValueError("use exactly command: edge-iq")
    if raw.get("args") or any(
        raw.get(key) is not None
        for key in ("source", "settings", "gain", "gain_stages", "gain_mode", "rate", "center")
    ):
        raise ValueError("edge-iq uses fixed local capture settings and no extra arguments")
    if not 1_000_000 <= parse_hz(raw.get("freq", 0)) <= 6_000_000_000:
        raise ValueError("edge-iq needs freq from 1 MHz through 6 GHz")
    if (channel := parse_hz(raw.get("channel", 0))) not in CHANNELS:
        raise ValueError("edge-iq needs channel: 48k, 96k, 192k, 240k, 288k or 576k")
    seconds = raw.get("seconds")
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("edge-iq needs seconds: 1 to 300 (whole seconds)")
    if seconds * channel * 4 > MAX_BYTES:
        raise ValueError("edge-iq exceeds 256 MiB, shorten the capture")
    uid = raw.get("reader_uid")
    if type(uid) is not int or not 0 < uid < 2**32 - 1 or uid == 65534:
        raise ValueError("edge-iq needs a dedicated local reader_uid")


def validate_station(st, spec) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", st.name):
        raise ValueError("edge-iq needs a short station name (1-48 letters, digits, . _ -)")
    if (
        spec.match.get("driver") not in ("rtlsdr", "airspy", "airspyhf", "hackrf", "bladerf")
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", spec.match.get("serial", ""))
        or "node" in spec.match
        or "remote" in spec.match
    ):
        raise ValueError("edge-iq requires a local match.driver and match.serial")
    if st.autostart:
        raise ValueError("edge-iq requires autostart: false")
    if biastee.wanted(st, spec):
        raise ValueError("edge-iq requires bias_tee: false on a powered device")
    if st.offset or st.gain is not None or spec.upconverter or spec.options:
        raise ValueError("edge-iq uses native tuning, default gain and no extra device options")


def arguments(st, dev, spec) -> list[str]:
    validate_station(st, spec)
    if not sys.platform.startswith("linux") or sys.byteorder != "little":
        raise ValueError("edge-iq requires little-endian Linux")
    if (
        dev is None
        or not dev.selectable_by_serial
        or dev.remote
        or dev.get("node")
        or not spec.matches(dev)
    ):
        raise ValueError("edge-iq requires a matching local driver and serial")
    return ["--device", f"{dev.driver}:serial={dev.serial}", "--ppm", str(spec.ppm)]


def command(st, s, source: list[str]) -> list[str]:
    return [
        "env",
        f"PYTHONPATH={s.sdrdsp_dir}",
        s.sdrdsp_python,
        "-m",
        "sdrdsp",
        "edge-iq",
        "serve",
        st.name,
        *source,
        "--freq",
        str(st.freq),
        "--channel",
        str(parse_hz(st.extra["channel"])),
        "--reader-uid",
        str(st.extra["reader_uid"]),
        "--seconds",
        str(st.extra["seconds"]),
    ]
