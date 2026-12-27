"""DMR network monitor: which repeaters are on the air, whose, how busy, encrypted or not.

trunk-id names the system on one channel from its physics. This goes one
layer further for DMR only. In a wideband block it finds every DMR channel
and reports its colour code, Tier III network and site, the neighbour sites
a control channel announces, the channels it hands out, equipment maker and
vendor trunking system, what each of the two time slots carried and whether
calls were flagged as encrypted. On a Tier III network it also says when a
channel was handed out and when a slot was in use, in seconds from the start of
the block: that is how the dashboard finds out which number is which channel.

It never decodes voice or messages, never reports who is talking (radio and
talkgroup numbers are dropped), and contains no decryption. The decoder is
sdrdsp.dmr (`sdrdsp dmr networks` gives the same answer with more detail).
Many repeaters transmit only while somebody talks, so one quiet block says
little: let it run, and the dashboard collects what was heard.
"""

from __future__ import annotations

from pathlib import Path

META = {
    "name": "dmr",
    "title": "DMR network monitor",
    "hardware": "Any receiver; a 70 cm antenna; 2-20 MS/s over a DMR band",
    "input": "SigMF recording over part of a DMR band (2 to 4 seconds)",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 3,
    "summary": "Every DMR channel in the band: colour code, network and site, slot use and "
    "encryption flags, never content",
    "references": [
        (
            "ETSI TS 102 361 (DMR air interface)",
            "https://www.etsi.org/deliver/etsi_ts/102300_102399/10236101/",
        ),
        ("DSDcc (reference decoder used in CI)", "https://github.com/f4exb/dsdcc"),
    ],
}

KEPT = (
    "frequency_hz",
    "level_db",
    "type",
    "colour_code",
    "system",
    "control_channel",
    "trunking",
    "makers",
    "encryption",
)


def _layout(ch: dict) -> dict:
    """What a control channel announced. Left out where there is nothing."""
    plan = [{k: c[k] for k in ("channel", "frequency_hz")} for c in ch["channel_plan"]]
    granted = [{k: g[k] for k in ("channel", "times")} for g in ch["granted"]]
    found = {
        "neighbours": ch["neighbours"],
        "channel_plan": plan,
        "granted": granted,
        "own_control_channels": ch["own_control_channels"],
        "grant_times": ch["grant_times"],
    }
    return {key: value for key, value in found.items() if value}


def _compact(survey: dict) -> dict:
    """What a live block keeps: one line per channel, no raw counts of control blocks."""
    return {
        "channels": [
            {
                **{key: ch[key] for key in KEPT},
                **({} if ch["readable_share"] is None else {"read_share": ch["readable_share"]}),
                **_layout(ch),
                "slots": [
                    {
                        "slot": s["slot"],
                        "voice_bursts": s["bursts"].get("voice", 0),
                        "data_bursts": s["bursts"].get("data", 0),
                        "encryption": s["encryption"],
                        **({"in_use": s["in_use"]} if s.get("in_use") else {}),
                    }
                    for s in ch["slots"]
                ],
            }
            for ch in survey["channels"]
        ],
        "networks": [
            {k: v for k, v in net.items() if k not in ("neighbours", "granted")}
            for net in survey["networks"]
        ],
        "dmr_channels": survey["dmr_channels"],
        "signals": survey["signals"],
        "capped": survey["capped"],
    }


def demo(seed: int = 1) -> dict:
    from ..dmr.demo import networks_demo

    res = networks_demo(seed)
    return {"ok": res["ok"], "checks": res["checks"], **_compact(res)}


def run(path: str, opts: dict) -> dict:
    from ..dmr import networks

    try:
        most = int(opts.get("max", networks.DEFAULT_CHANNELS))
    except (TypeError, ValueError):
        raise ValueError("max must be a whole number of channels (1-64)") from None
    # The reader refuses links. The folder may be one (a linked /tmp or data disk).
    p = Path(path)
    res = networks.survey(p.parent.resolve() / p.name, most)
    return {"frequency_hz": res["centre_hz"], **_compact(res)}
