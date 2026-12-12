"""Many receivers, many channels, one process: the start of the unified box.

    receivers.toml                    one GNU Radio flowgraph
    ┌────────────────────┐            ┌──────────────────────────────────────┐
    │ [[receiver]] airspy│──────────► │ Soapy airspy ─┬─ Receiver nbfm ─ udp │
    │   [[...channel]] x3│            │               ├─ Receiver nbfm ─ udp │
    │ [[receiver]] rtl   │            │               └─ Receiver nbfm ─ wav │
    │   [[...channel]] x1│            │ Soapy rtlsdr ─── Receiver am   ─ udp │
    └────────────────────┘            └──────────────────────────────────────┘

Each receiver is one radio tuned to one centre frequency; each channel is
a slice of that radio's bandwidth with its own mode, squelch and output.
Outputs on UDP let any later UI (web page, SDR++ plugin, mixer) pick up the
audio without touching the radios.
"""

import tomllib
from pathlib import Path

from gnuradio import gr

from .chains import Receiver
from .devices import parse_spec
from .sinks import audio_sink
from .sources import open_source
from .units import parse_hz


def load_config(path):
    with Path(path).open("rb") as fh:
        cfg = tomllib.load(fh)
    if not cfg.get("receiver"):
        raise ValueError(f"{path}: no [[receiver]] sections")
    base = Path(path).resolve().parent
    for r in cfg["receiver"]:
        dev = r["device"]
        if dev.startswith("file:") and not Path(dev[5:]).is_absolute():
            r["device"] = "file:" + str(base / dev[5:])
    return cfg


def build(cfg, events=None):
    """Return (top_block, list of channel dicts with their Receiver blocks).

    events: "signal" or "morse" adds JSON events to every channel; a channel
    may choose its own with events = "..." (and threshold = dBFS).
    """
    tb = gr.top_block("sdrdsp multi")
    channels = []
    for r in cfg["receiver"]:
        if r.get("enabled", True) is False:
            continue
        spec = parse_spec(r["device"])
        center = parse_hz(r["center"]) if "center" in r else None
        settings = {k: str(v) for k, v in r.get("settings", {}).items()}
        src = open_source(
            spec,
            freq=center,
            rate=parse_hz(r["rate"]) if "rate" in r else None,
            gain=r.get("gain"),
            settings=settings,
            upconverter=parse_hz(r.get("upconverter", 0)),
            ppm=float(r.get("ppm", 0)),
            throttle=spec.kind == "file",
            repeat=bool(r.get("repeat", False)),
        )
        if not r.get("channel"):
            raise ValueError(f"receiver {r.get('name', r['device'])}: no [[receiver.channel]]")
        for ch in r["channel"]:
            freq = parse_hz(ch["freq"])
            name = ch.get("name", f"{freq / 1e6:.4f}")
            kind = ch.get("events", events)
            probe = None
            if kind:
                from .chains import MODES
                from .eventprobe import EventProbe

                level = ch.get("threshold", ch.get("squelch", -40.0))
                probe = EventProbe(kind, MODES[ch["mode"]][0], float(level), freq, name)
            rx = Receiver(
                src.sample_rate,
                freq - src.center,
                ch["mode"],
                ch.get("squelch"),
                float(ch.get("volume", 1.0)),
                probe,
            )
            out = ch.get("out", "null")
            tb.connect(src.block, rx, audio_sink(out))
            channels.append(
                {
                    "name": name,
                    "mode": ch["mode"],
                    "freq": freq,
                    "out": out,
                    "rx": rx,
                    "receiver": r.get("name", r["device"]),
                }
            )
    return tb, channels
