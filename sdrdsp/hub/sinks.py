"""Uploads to the community platforms. Off by default, dry run unless told otherwise.

A sink sends only when BOTH the sharing config enables it and the command
line says --send. Otherwise it prints exactly what it would send. The
station locator is cut to `share_precision` characters (4 = about 100 km)
before anything leaves.

wsprnet   your receiver's WSPR spots, in the format wsprd and WSJT-X use
aprs-is   APRS packets heard on RF, as a receive-only igate (qAR)

Other platforms have their own, better uploaders, configured in their
tools (see docs/data-sharing.md): ADS-B (readsb net-connector to
airplanes.live, adsb.lol, ADS-B Exchange), radiosondes (auto_rx to
SondeHub), satellites (SatNOGS client), FT8/WSPR (WSJT-X to PSKReporter).
"""

from __future__ import annotations

import socket
import urllib.parse
from datetime import UTC, datetime

from .. import __version__
from .config import Sharing

WSPRNET = "http://wsprnet.org/post/"
NOGATE = ("TCPIP", "TCPXX", "NOGATE", "RFONLY")


def aprs_passcode(call: str) -> int:
    """The public APRS-IS passcode hash of a callsign (without SSID)."""
    base = call.upper().split("-")[0]
    h = 0x73E2
    for i in range(0, len(base), 2):
        h ^= ord(base[i]) << 8
        if i + 1 < len(base):
            h ^= ord(base[i + 1])
    return h & 0x7FFF


def wsprnet_urls(spots: list[dict], cfg: Sharing, base: str = WSPRNET) -> list[str]:
    out = []
    for s in spots:
        t = datetime.fromtimestamp(s["time"], UTC)
        q = {
            "function": "wspr", "rcall": cfg.callsign, "rgrid": cfg.shared_locator(),
            "rqrg": f"{s['mhz']:.6f}", "date": t.strftime("%y%m%d"), "time": t.strftime("%H%M"),
            "sig": s["snr"], "dt": s.get("dt", 0.0), "drift": s.get("drift", 0),
            "tqrg": f"{s['mhz']:.6f}", "tcall": s["tx_call"], "tgrid": s["tx_loc"],
            "dbm": s["dbm"], "version": f"sdrbox-{__version__}", "mode": 2,
        }  # fmt: skip
        out.append(base + "?" + urllib.parse.urlencode(q))
    return out


def igate_lines(lines: list[str], cfg: Sharing) -> list[str]:
    """RF packets in TNC2 form, rewritten for APRS-IS: path + qAR,MYCALL. Never gate NOGATE/TCPIP."""
    from ..inventions.aprs import LINE

    out = []
    for raw in lines:
        m = LINE.match(raw.strip())
        if not m:
            continue
        path = [p for p in m[3].split(",") if p]
        if any(p.rstrip("*") in NOGATE for p in path) or m[4][:1] == "}":
            continue
        out.append(f"{m[1]}>{m[2]}{''.join(',' + p for p in path)},qAR,{cfg.callsign}:{m[4]}")
    return out


def share(
    name: str, payload: list, cfg: Sharing, send: bool = False, http_get=None, connect=None
) -> dict:
    """Prepare (always) and send (only if allowed and asked). Returns what was or would be sent."""
    ok, why = cfg.can_share(name)
    if name == "wsprnet":
        items = wsprnet_urls(payload, cfg)
    elif name == "aprs_is":
        items = igate_lines(payload, cfg)
    else:
        raise ValueError(f"unknown sink {name!r}")
    result = {"sink": name, "items": len(items), "preview": items[:5], "sent": 0}
    if not send or not ok:
        result["dry_run"] = True
        result["why"] = why or "dry run: add --send to upload"
        return result
    if name == "wsprnet":
        from .sources import get

        fetcher = http_get or get
        for u in items:
            fetcher(u)
            result["sent"] += 1
    else:
        host, _, port = cfg.aprs_server.partition(":")
        passcode = cfg.aprs_passcode or str(aprs_passcode(cfg.callsign))
        conn = (connect or socket.create_connection)((host, int(port or 14580)), 20)
        with conn as s:
            s.sendall(f"user {cfg.callsign} pass {passcode} vers sdrbox {__version__}\r\n".encode())
            for line in items:
                s.sendall((line + "\r\n").encode("latin-1", "replace"))
                result["sent"] += 1
    result["dry_run"] = False
    return result
