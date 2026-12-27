"""Weather balloons: position, height, wind and temperature from their own signal.

Weather services launch a radiosonde under a balloon, most of them twice a day
about an hour before 00 and 12 UTC. It rises for two hours to about 30 km,
bursts and comes down on a parachute, and tells its position once a second for
anyone to receive. This finds every balloon in a band slice at once: Vaisala
RS41, Graw DFM-06 to DFM-17 and Meteomodem M10 and M20. The balloon drifts with
the air, so its speed over the ground is the wind at that height. The
dashboard's map shows it and where it will land, and people do go and find them.

A military RS41-SGM encrypts its data: it is named, and nothing here tries to
open it. The decoder is sdrdsp.sonde.
"""

from __future__ import annotations

from pathlib import Path

META = {
    "name": "radiosonde",
    "title": "Weather balloons (radiosondes)",
    "hardware": "Any receiver; an antenna for 400-406 MHz with a view of the sky; 2-10 MS/s",
    "input": "SigMF recording over part of 400-406 MHz (a minute or more gives the temperature)",
    "inventiveness": 3,
    "usefulness": 5,
    "difficulty": 2,
    "summary": "Every weather balloon in the band (RS41, DFM, M10, M20): position, height, "
    "climb, wind, temperature and humidity, live on the map",
    "references": [
        ("RS41 frame format (bazjo)", "https://github.com/bazjo/RS41_Decoding"),
        ("rs1729/RS (radiosonde decoders)", "https://github.com/rs1729/RS"),
        ("SondeHub (balloons in the air now)", "https://sondehub.org/"),
    ],
}


def _live(sonde: dict) -> dict:
    """One line for the message store, the feed and the map."""
    return {
        "event": "radiosonde",
        "type": "radiosonde",
        "serial": sonde["serial"],
        "make": sonde["make"],
        "model": sonde["model"],
        "lat": sonde["lat"],
        "lon": sonde["lon"],
        "alt": sonde["alt_m"],
        "heading": round((sonde["wind_from_deg"] + 180) % 360, 1),
        "vel_h": sonde["wind_ms"],
        "vel_v": sonde["climb_ms"],
        "temperature_c": sonde["temperature_c"],
        "humidity_pct": sonde["humidity_pct"],
        "pressure_hpa": sonde["pressure_hpa"],
        "satellites": sonde["satellites"],
        "battery_v": sonde["battery_v"],
        "freq": sonde["frequency_hz"],
        "sent": sonde["time"],
        # Since the watch heard it first: good frames, and those sent while it listened.
        "frames_heard": sonde.get("frames_heard"),
        "frames_possible": sonde.get("frames_possible"),
    }


def decodes(result: dict) -> list[dict]:
    """The balloons of a live block that said who and where they are.

    A DFM takes up to 15 seconds to tell its number.
    """
    return [_live(s) for s in result.get("sondes", []) if s["lat"] is not None and s["serial"]]


def demo(seed: int = 1) -> dict:
    from ..sonde.demo import demo as sonde_demo

    return sonde_demo(seed)


def run(path: str, opts: dict) -> dict:
    from ..sonde import scan

    try:
        most = int(opts.get("max", scan.DEFAULT_SIGNALS))
    except (TypeError, ValueError):
        raise ValueError(f"max must be a whole number of signals (1-{scan.MAX_SIGNALS})") from None
    # The reader refuses links. The folder may be one (a linked /tmp or data disk).
    p = Path(path)
    memory = opts.get("memory")
    watching = isinstance(memory, dict)
    res = scan.survey(p.parent.resolve() / p.name, most, memory if watching else None)
    if watching:  # each block's line is one point of the track
        res["sondes"] = [{k: v for k, v in s.items() if k != "track"} for s in res["sondes"]]
    return {"frequency_hz": res.pop("centre_hz"), "count": len(res["sondes"]), **res}
