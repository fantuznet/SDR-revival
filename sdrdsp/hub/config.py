"""Sharing settings: who you are, what may leave the box. Everything is off by default.

The file lives outside the repository (/etc/sdrbox/sharing.toml, or
$SDRBOX_SHARING, or --config). The example is config/sharing.example.toml.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..boxpaths import native

DEFAULT_PATH = native("/etc/sdrbox/sharing.toml")
CALL = re.compile(r"^[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,4}(-\d{1,2})?$")
SINKS = ("wsprnet", "aprs_is")


@dataclass
class Sharing:
    callsign: str = ""
    locator: str = ""  # 4 or 6 characters; uploads use at most `share_precision`
    share_precision: int = 4
    enabled: dict = field(default_factory=lambda: dict.fromkeys(SINKS, False))
    aprs_passcode: str = ""  # computed from the callsign when empty
    aprs_server: str = "rotate.aprs2.net:14580"
    aprsfi_key: str = ""
    path: str = ""

    def can_share(self, sink: str) -> tuple[bool, str]:
        if not self.enabled.get(sink):
            return (
                False,
                f"{sink} is off in {self.path or 'the sharing config'} (enabled.{sink} = true to allow)",
            )
        if not CALL.match(self.callsign.upper()):
            return False, "set a valid callsign in the sharing config first"
        if sink == "wsprnet" and len(self.locator) < 4:
            return False, "set your locator (4 characters) in the sharing config first"
        return True, ""

    def shared_locator(self) -> str:
        return self.locator[: max(4, min(6, self.share_precision))]


def load(path: str | Path | None = None) -> Sharing:
    p = Path(path or os.environ.get("SDRBOX_SHARING") or DEFAULT_PATH)
    if not p.exists():
        return Sharing(path=str(p))
    data = tomllib.loads(p.read_text())
    station = data.get("station", {})
    enabled = dict.fromkeys(SINKS, False)
    enabled.update({k: bool(v) for k, v in data.get("enabled", {}).items() if k in SINKS})
    return Sharing(
        callsign=str(station.get("callsign", "")).upper(),
        locator=str(station.get("locator", "")),
        share_precision=int(station.get("share_precision", 4)),
        enabled=enabled,
        aprs_passcode=str(data.get("aprs_is", {}).get("passcode", "")),
        aprs_server=str(data.get("aprs_is", {}).get("server", "rotate.aprs2.net:14580")),
        aprsfi_key=str(data.get("aprs_fi", {}).get("api_key", "")),
        path=str(p),
    )
