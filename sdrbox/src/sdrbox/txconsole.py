"""TX page: transmit from the dashboard with the HackRF or the bladeRF.

Licensed amateurs only. sdrbox's stations stay receive-only; this page runs
`sdrdsp tx-test` as a separate, supervised process, one transmission at a
time, and only when every one of these holds:

- `sdrbox serve --allow-tx` (off by default)
- a dashboard token exists (`sudo sdrbox token`): the page and its API need
  the login, the dashboard is otherwise open to the whole LAN
- `licence: {country: CH, callsign: HB9GUS}` in the stations file: every
  transmission identifies with that callsign, which nobody can type over
- on a box with accounts (accounts.py): the person who asks may transmit, which only
  `sudo sdrbox user transmit` can say. The shared token does not transmit there. Who arms
  is who fires, and what is on the air stops when they lose that right
- the last GPS fix does not put the box in another country than its saved
  position (gpsplace.py), or a person has dismissed that fix here:
  POST /api/tx/gps/dismiss {"time": <time of the fix>}

A transmission is two steps. Arm sends the request (radio, frequency, mode,
gain, length); sdrbox checks the power limits below and asks `sdrdsp tx-test
--check` whether the signal and the LO sit inside one band of the TX
allowlist (config/tx-bands.toml or /etc/sdrdsp/tx-bands.toml). Fire, within
`arm_seconds`, needs the callsign typed again. A request armed with a `beacon`
is then repeated instead of sent once (txbeacon.py); it is refused on calling and
emergency frequencies, on which a single transmission only warns. In between, Preview runs
`sdrdsp tx-test --preview`: the same samples into a meter, no radio. The TX
guard then pauses the
receive stations near the frequency and the radio's own station, sdrbox
holds the radio's lease, and sdrdsp transmits. Stop (or `max_seconds`, or
sdrbox stopping) sends Ctrl-C, then kills it. Every step goes to the audit
log, one JSON object per line; if the log cannot be written nothing is sent.

    tx_console:
      max_seconds: 120              # longest transmission (the guard's max_seconds caps it too)
      max_gain: {hackrf: 10, bladerf: -10}   # TX gain ceilings in dB
      allow_amp: false              # HackRF amplifier (about 11 dB)
      arm_seconds: 60               # how long an armed request waits for Fire
      audit_log: /var/lib/sdrbox/tx-audit.jsonl
      modes: [cw, nbfm, aprs, playback]
      beacon: {hours: 2}            # repeat an armed signal; off without this (txbeacon.py)

With simulated radios (`--simulate demo`) Fire runs a stand-in that sends
nothing, so the page can be tried (and tested) anywhere.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import (
    access,
    accounts,
    callprefixes,
    fileio,
    gpsplace,
    location,
    origin,
    oscompat,
    txbeacon,
    units,
)
from .config import ConfigError
from .leases import DeviceBusy, Lease
from .paths import native
from .processio import (
    MAX_LINE_BYTES,
    OutputLineTooLong,
    ProcessOutput,
    bounded_communicate,
    bounded_output_lines,
)
from .txguard import GuardBusy
from .units import format_hz

OWNER = "TX console"
log = logging.getLogger(__name__)
DEFAULT_AUDIT = native("/var/lib/sdrbox/tx-audit.jsonl")
# `sudo sdrbox tx on` creates it: the same as `serve --allow-tx`, without a restart.
TX_SWITCH = native("/etc/sdrbox/tx-enabled")
# Radio options that matter for TX; RX-only ones (biastee, amp, ...) stay out.
TX_OPTIONS = ("xb200",)
TX_BANDS_MAX = 512  # sdrdsp.bands.MAX_BANDS cut at the rows of two countries
BANDS_KEEP = 3600.0  # seconds a good answer counts: some limits change on a date
BANDS_RETRY = 60.0  # seconds before asking sdrdsp for the bands again after a failure
GPS_REFUSED = 3  # exit code of `sdrdsp tx-bands` when the GPS contradicts the position
GPS_TRIES = 10  # when a fix comes in while other sdrdsp queries run, half a second apart
MODES = {
    "cw": "CW beacon",
    "nbfm": "Test tone (NBFM)",
    "aprs": "APRS packet",
    "playback": "Playback of a recording",
}
# Same as sdrdsp/devices.py (tests/test_consistency.py compares them).
TX_GAIN = {"hackrf": (0.0, 47.0), "bladerf": (-35.0, 25.0)}
TX_DEFAULT_GAIN = {"hackrf": 0.0, "bladerf": -20.0}
DEFAULT_MAX_GAIN = {"hackrf": 10.0, "bladerf": -10.0}
TEXT_MAX = 40
BEACON_TEXT = re.compile(r"[A-Za-z0-9 /?.,=-]*")
STOP_GRACE = 3.0  # seconds between Ctrl-C and kill
START_SLACK = 15.0  # radio start-up on top of the planned length
# The guard's session must outlast the watchdog: the planned length plus
# START_SLACK, then STOP_GRACE until the kill, plus a margin for the poll.
GUARD_MARGIN = START_SLACK + STOP_GRACE + 2.0
TX_OUTPUT_LINE_BYTES = MAX_LINE_BYTES
TX_RETAINED_LINE_BYTES = 4 * 1024
TX_AUDIT_OUTPUT_BYTES = 16 * 1024
AUDIT_WINDOW = 256 * 1024
AUDIT_LINE = 64 * 1024
AUDIT_ROWS = 500
AUDIT_READERS = 2
AUDIT_EVENTS = (
    "armed", "refused", "disarmed", "fire", "failed", "stop", "ended",
    "beacon", "beacon-skipped", "beacon-ended", "gps-dismissed",
)  # fmt: skip
TX_OUTPUT_DRAIN_GRACE = 0.5
TX_CONTROL_STDOUT_BYTES = 256 * 1024
TX_CONTROL_STDERR_BYTES = 16 * 1024
TX_CONTROL_ERROR_BYTES = 4 * 1024
TX_BANDS_TIMEOUT = 30.0
TX_CHECK_TIMEOUT = 60.0
LISTEN_TIMEOUT = 20.0  # opening the radio and one second of listening
CHANNEL = {"cw": 1_000, "aprs": 12_500, "nbfm": 12_500}  # Hz a mode needs free
TX_CONTROL_JOBS = 2
PERSON, PERSON_CALL = accounts.NAME, re.compile(r"[A-Z0-9/]{3,20}")
NO_RIGHT_NOW = "who started this may not transmit any more"

# Stand-in for sdrdsp under --simulate: says what it would do, sends nothing.
SIMULATED = r"""
import signal, sys, time
stop = []
signal.signal(signal.SIGINT, lambda *a: stop.append(1))
signal.signal(signal.SIGTERM, lambda *a: stop.append(1))
if hasattr(signal, "SIGBREAK"):  # Windows: Stop arrives as Ctrl-Break
    signal.signal(signal.SIGBREAK, lambda *a: stop.append(1))
secs = float(sys.argv[1])
print("simulated radio: nothing is transmitted", flush=True)
t0 = time.monotonic()
while not stop and time.monotonic() - t0 < secs:
    time.sleep(0.05)
print("stopped" if stop else "done", flush=True)
"""


class ConsoleError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class ChannelBusy(ConsoleError):
    """Somebody uses the channel now."""


class _ControlBusy(RuntimeError):
    """The small TX preflight process budget is already in use."""


@dataclass(frozen=True)
class ConsoleConfig:
    max_seconds: float = 120.0
    max_gain: dict = field(default_factory=lambda: dict(DEFAULT_MAX_GAIN))
    allow_amp: bool = False
    arm_seconds: float = 60.0
    audit_log: Path | None = None  # None: DEFAULT_AUDIT (simulated: in the data directory)
    modes: tuple[str, ...] = tuple(MODES)
    beacon: txbeacon.BeaconConfig | None = None  # None: off


def parse_section(raw: Any) -> ConsoleConfig:
    if raw is None:
        return ConsoleConfig()
    if not isinstance(raw, dict):
        raise ConfigError("tx_console: expected a mapping")
    known = {f.name for f in fields(ConsoleConfig)}
    if unknown := set(raw) - known:
        raise ConfigError(f"tx_console: unknown keys {', '.join(sorted(unknown))}")
    try:
        max_seconds = float(raw.get("max_seconds", 120))
        arm_seconds = float(raw.get("arm_seconds", 60))
        gains = dict(DEFAULT_MAX_GAIN)
        for k, v in (raw.get("max_gain") or {}).items():
            if k not in TX_GAIN:
                raise ConfigError(f"tx_console: max_gain: {k} cannot transmit (hackrf, bladerf)")
            lo, hi = TX_GAIN[k]
            if not lo <= float(v) <= hi:
                raise ConfigError(f"tx_console: max_gain: {k} must be {lo:g}..{hi:g} dB")
            gains[k] = float(v)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ConfigError(f"tx_console: {exc}") from None
    if not 0 < max_seconds <= 900:
        raise ConfigError("tx_console: max_seconds must be 1..900")
    if not 5 <= arm_seconds <= 600:
        raise ConfigError("tx_console: arm_seconds must be 5..600")
    modes = tuple(str(m) for m in (raw.get("modes") or MODES))
    if bad := [m for m in modes if m not in MODES]:
        raise ConfigError(f"tx_console: unknown modes {', '.join(bad)} ({', '.join(MODES)})")
    return ConsoleConfig(
        max_seconds=max_seconds,
        max_gain=gains,
        allow_amp=bool(raw.get("allow_amp", False)),
        arm_seconds=arm_seconds,
        audit_log=native(str(raw["audit_log"])) if raw.get("audit_log") else None,
        modes=modes,
        beacon=txbeacon.parse_section(raw.get("beacon")),
    )


def parse_freq(value: Any) -> float:
    """Like parse_hz, but a plain number below 100 000 is MHz: 432.5 = 432.5 MHz
    (units.parse_freq, shared by every frequency box)."""
    return float(units.parse_freq(value))


def plan_span(plan: dict) -> tuple[int, int] | None:
    """Everything a checked plan puts on air, the LO leak included (sdrdsp
    tx-test --check reports it; older versions: from the LO and the width)."""
    try:
        if "span_low" in plan and "span_high" in plan:
            return int(plan["span_low"]), int(plan["span_high"])
        freq, lo, half = float(plan["freq"]), float(plan["lo"]), float(plan["occupied_bw"]) / 2
        return int(min(freq - half, lo)), int(max(freq + half, lo))
    except (KeyError, TypeError, ValueError):
        return None


def _now_iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


def _audit_summary(data: Any) -> dict | None:
    """Dashboard history is a projection. Never pass through command or free text."""
    if not isinstance(data, dict) or data.get("event") not in AUDIT_EVENTS:
        return None
    stamp = data.get("time")
    if not isinstance(stamp, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+]00:00)", stamp
    ):
        return None
    row = {"time": stamp, "event": data["event"]}
    for key, choices in (("mode", MODES), ("driver", TX_GAIN)):
        value = data.get(key)
        if isinstance(value, str) and value in choices:
            row[key] = value
    for key, low, high in (
        ("freq", 1, 10**12),
        ("gain", -100, 100),
        ("seconds", 0, 86400),
        ("every", 1, 1440),
        ("exit_code", -(2**31), 2**32 - 1),
    ):
        value = data.get(key)
        if type(value) in (int, float) and low <= value <= high:
            row[key] = value
    if isinstance(data.get("amp"), bool):
        row["amp"] = data["amp"]
    if data.get("stopped"):
        row["stopped"] = True
    for key, shape in (("person", PERSON), ("person_callsign", PERSON_CALL)):
        value = data.get(key)
        if isinstance(value, str) and shape.fullmatch(value):
            row[key] = value
    return row


def _bounded_utf8(text: str, maximum: int) -> str:
    """Keep a display string inside an encoded-byte budget."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= maximum:
        return text
    suffix = b"... [truncated]"
    if maximum <= len(suffix):
        return suffix[:maximum].decode("ascii", "ignore")
    return raw[: maximum - len(suffix)].decode("utf-8", "ignore") + suffix.decode()


def _bounded_json_text(text: str, maximum: int) -> str:
    """Truncate text until its JSON string representation fits ``maximum``."""
    if len(json.dumps(text, ensure_ascii=True).encode("utf-8")) <= maximum:
        return text
    suffix = "... [truncated]"
    if len(json.dumps(suffix).encode("utf-8")) > maximum:
        return ""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = text[:middle] + suffix
        if len(json.dumps(candidate, ensure_ascii=True).encode("utf-8")) <= maximum:
            low = middle
        else:
            high = middle - 1
    return text[:low] + suffix


@dataclass(frozen=True)
class Sender:
    """The person who transmits, on a box with accounts."""

    account: str
    name: str
    callsign: str  # their own; the station's is on the air

    def logged(self) -> dict:
        return {"person": self.name, "person_callsign": self.callsign}


@dataclass
class Armed:
    id: str
    request: dict
    plan: dict
    argv: list[str]
    device: str  # configured device name
    device_key: str
    client: str
    expires: float
    preview: dict | None = None  # asked for once, then kept with the request
    beacon: txbeacon.Plan | None = None  # repeat it instead of sending it once
    warning: str | None = None  # it falls on an emergency frequency
    place: tuple[float, float] | None = None  # whose country's rules it was checked with
    gps: tuple | None = None  # gpsplace.stamp() at that time
    by: Sender | None = None  # the person, on a box with accounts


@dataclass
class Transmission:
    armed: Armed
    proc: Any
    started: float
    until: float
    lines: deque = field(default_factory=lambda: deque(maxlen=200))
    # The same limit on the monotonic clock: a wall clock stepped back (NTP,
    # RTC-less boot) must not keep the watchdog from firing.
    deadline: float = float("inf")
    stop_reason: str | None = None
    ended: float | None = None
    exit_code: int | None = None
    audit_error: str | None = None
    output_error: str | None = None
    output_done: threading.Event = field(default_factory=threading.Event, repr=False)

    def view(self, now: float) -> dict:
        r = self.armed.request
        return {
            "id": self.armed.id,
            "device": self.armed.device,
            "by": self.armed.by.name if self.armed.by else None,
            "mode": r["mode"],
            "freq": r["freq"],
            "gain": r["gain"],
            "amp": r["amp"],
            "band": self.armed.plan.get("band"),
            "what": self.armed.plan.get("what"),
            "started": self.started,
            "until": self.until,
            "elapsed": round((self.ended or now) - self.started, 1),
            "on_air": self.ended is None,
            "stop_reason": self.stop_reason,
            "exit_code": self.exit_code,
            "audit_error": self.audit_error,
            "output_error": self.output_error,
            "lines": list(self.lines)[-20:],
        }


LICENCE = re.compile(r"[A-Z]{2}-[A-Z0-9]{1,16}")  # sdrdsp: CH-HB9, FR-HAREC, US-GENERAL
PREFIX = re.compile(r"[A-Z0-9]{1,4}")


def _rules(data: dict) -> dict:
    """What `sdrdsp tx-bands` says about the place, for the page and the reasons."""
    where = data.get("where")
    unattended = data.get("unattended")
    prefix = data.get("prefix")
    return {
        "text": str(data.get("limits") or "")[:200],
        "country": str(where.get("name") or "")[:80] if isinstance(where, dict) else None,
        "also": [str(x)[:2] for x in where.get("also") or []][:8]
        if isinstance(where, dict)
        else [],
        "visiting": data.get("visiting") is True,
        "prefix": prefix if isinstance(prefix, str) and PREFIX.fullmatch(prefix) else None,
        "prefixes": [x for x in data.get("prefixes") or [] if PREFIX.fullmatch(str(x))][:8],
        "needs_district": data.get("needs_district") is True,
        "note": str(data.get("visitor_note") or "")[:1000],
        "unattended": str(unattended.get("rule") or "")[:1000]
        if isinstance(unattended, dict)
        else "",
        "licences": [str(x)[:20] for x in data.get("licences") or []][:200],
    }


def _gps(raw: Any) -> dict | None:
    """What `sdrdsp tx-bands` says about the last GPS fix (sdrdsp/gpsfix.py)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("tx-bands: gps is no object")
    out = {k: raw.get(k) for k in ("lat", "lon", "time", "km", "until")}
    needed = [out["lat"], out["lon"], out["time"]]
    if not all(type(v) in (int, float) for v in needed) or not all(
        v is None or type(v) in (int, float) for v in out.values()
    ):
        raise ValueError("tx-bands: gps without a position and a time")
    for key in ("name", "saved"):
        out[key] = None if raw.get(key) is None else str(raw[key])[:80]
    for key in ("elsewhere", "counts"):
        out[key] = raw.get(key) is not False
    gone = raw.get("dismissed")
    out["dismissed"] = None
    if isinstance(gone, dict):
        out["dismissed"] = {"who": str(gone.get("who") or "")[:80], "time": gone.get("time")}
    out["refused"] = str(raw["refused"])[:500] if raw.get("refused") else None
    return out


def _calls(armed: Any) -> tuple[str, str]:
    """What may be typed to confirm: the own call, or as it goes on the air."""
    own = armed.request["callsign"]
    return own, str(armed.plan.get("on_air") or own)


def _valid_limits(data: dict) -> bool:
    """Check the tx-bands protocol before relying on its licence.

    sdrdsp owns the allocation tables and checks the actual signal and LO.
    A controller can be installed in a different interpreter from sdrdsp.
    """
    ceiling = data.get("ceiling")
    bands = data["bands"]
    if not isinstance(data.get("licence"), str) or not LICENCE.fullmatch(data["licence"]):
        return False
    if (
        not isinstance(ceiling, list)
        or not 1 <= len(ceiling) <= TX_BANDS_MAX
        or not 1 <= len(bands) <= TX_BANDS_MAX
    ):
        return False
    previous = 0
    for pair in ceiling:
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        low, high = pair
        if type(low) is not int or type(high) is not int or not previous < low < high:
            return False
        previous = high
    for band in bands:
        if not isinstance(band, dict):
            return False
        low, high = band.get("low"), band.get("high")
        if type(low) not in (int, float) or type(high) not in (int, float):
            return False
        if not any(a <= low < high <= b for a, b in ceiling):
            return False
    return True


class TxConsole:
    def __init__(
        self,
        manager: Any,
        guard: Any,
        conf: ConsoleConfig,
        *,
        allow_tx: bool,
        token_set: bool,
        switch: Path | None = None,
        popen: Callable[..., Any] = subprocess.Popen,
        control_popen: Callable[..., Any] = subprocess.Popen,
        clock: Callable[[], float] = time.time,
        simulate: bool | None = None,
        off: str = "",
        accounts: Any = None,
    ):
        self.manager = manager
        self.guard = guard
        self.accounts = accounts  # accounts.Accounts, None: nobody logs in by name here
        self.off = off  # why nothing transmits, whatever the switch says
        self.conf = conf
        self.allow_tx = allow_tx
        self.switch = TX_SWITCH if switch is None else switch
        self.token_set = token_set
        self.popen = popen
        self.control_popen = control_popen
        self.clock = clock
        self._simulate = simulate
        self.armed: dict[str, Armed] = {}
        self.current: Transmission | None = None
        self.last: Transmission | None = None
        self.beacon: txbeacon.Beacon | None = None  # the last one stays to be seen
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(lambda: self.beacon.health() if self.beacon else [])
        self._lock = threading.RLock()
        # Serialises launch, stop, watchdog signals and finalisation without
        # holding the state lock while the guard stops or restarts stations.
        # RLock also keeps a synchronous manager listener safe if it inspects
        # or controls the console while guard.end() emits station events.
        self._transition_lock = threading.RLock()
        self._bands: list | None = None
        self._bands_file: str | None = None
        self._bands_shape: dict | None = None
        self._bands_licence: str | None = None
        self._bands_rules: dict | None = None
        self._channels: list[dict] | None = None  # None: sdrdsp did not name them
        self._bands_asked: Any = None  # the position and the GPS files the answer is for
        self._gps: dict | None = None  # what sdrdsp says about the last fix
        self._bands_busy = False  # no answer because other queries were running
        self._bands_error: str | None = None
        self._bands_retry = 0.0
        self._bands_at = 0.0
        self._control_slots = threading.BoundedSemaphore(TX_CONTROL_JOBS)
        self._audit_readers = threading.BoundedSemaphore(AUDIT_READERS)

    # -- what is allowed ----------------------------------------------------
    @property
    def simulated(self) -> bool:
        if self._simulate is not None:
            return self._simulate
        from .inventory import SimulatedBackend

        return bool(self.manager.settings.demo) or isinstance(
            self.manager.backend, SimulatedBackend
        )

    def licence(self) -> dict | None:
        from .regions import licence

        try:
            return licence(self.manager.config)
        except ConfigError:
            return None

    def callsign(self) -> str | None:
        lic = self.licence() or {}
        return str(lic.get("callsign") or "").upper() or None

    def abroad_as(self) -> str | None:
        """`licence: abroad_as: W7`, the prefix to use where more than one fits."""
        prefix = str((self.licence() or {}).get("abroad_as") or "").strip().upper()
        return prefix if PREFIX.fullmatch(prefix) else None

    def switched_on(self) -> str | None:
        """How TX was turned on: the serve flag or the switch file (checked live)."""
        if self.off:
            return None
        if self.allow_tx:
            return "sdrbox serve --allow-tx"
        with contextlib.suppress(OSError):  # a disk that cannot be read says no
            if self.switch.is_file():
                return f"{self.switch} (sudo sdrbox tx on)"
        return None

    def reasons(self) -> list[str]:
        """Why the page cannot transmit; empty when it can."""
        out = []
        if self.off:
            out.append(f"TX is off: {self.off}")
        elif not self.switched_on():
            out.append("TX is off: run `sudo sdrbox tx on` (or start sdrbox serve with --allow-tx)")
        if not self.token_set:
            out.append("no dashboard token: create one with `sudo sdrbox token` first")
        if not self.callsign():
            out.append(
                "no callsign: add licence: {country: <CH, FR, US...>, callsign: <yours>} to the "
                "stations file"
            )
        if self.gps_refused:
            out.append(self.gps_refused)
        elif mismatch := self.licence_mismatch():
            out.append(mismatch)
        if lost := getattr(getattr(self.manager, "gps", None), "place_error", None):
            out.append(f"the last GPS position cannot be kept, so it cannot be compared: {lost}")
        return out

    def sender(self, client: str = "", body: Any = None) -> Sender | None:
        """The person who asks now. Refuses whoever may not transmit; None on a box
        without accounts, where the login by token is enough."""
        if self.accounts is None or not self.accounts.active:
            return None
        asked = origin.current()
        call = self.accounts.callsign(asked.account)
        if call is not None:
            return Sender(asked.account, asked.name, call)
        self._audit_refusal("refused", client, body, "no right to transmit")
        raise ConsoleError(access.NEEDS[access.TRANSMIT], 403)

    def transmits(self, account: str) -> bool:
        return self.accounts is not None and self.accounts.callsign(account) is not None

    def still_may(self, by: Sender | None) -> bool:
        """Whether what this person started may go on, or be fired."""
        if self.accounts is None or not self.accounts.active:
            return by is None  # the accounts went: nobody answers for it now
        return by is not None and self.accounts.callsign(by.account) == by.callsign

    @property
    def gps_refused(self) -> str | None:
        """Why the last GPS fix stops transmitting, from the last tx-bands answer."""
        return (self._gps or {}).get("refused")

    def licence_mismatch(self) -> str | None:
        """The band limits must be those of the country in the stations file.

        Uses the last `sdrdsp tx-bands` answer (arming fetches it first), so
        it never starts a process under a lock.
        """
        country = str((self.licence() or {}).get("country") or "").upper()
        limits = self._bands_licence
        if not country or not limits or self._bands_error:
            if self.simulated:
                return None
            return "cannot verify TX licence limits: check sdrdsp tx-bands and upgrade sdrdsp if needed"
        if limits.split("-")[0] == callprefixes.LICENSED_BY.get(country, country):
            return None
        where = self._bands_file or "the built-in band list"
        known = [x for x in (self._bands_rules or {}).get("licences", ()) if x[:2] == country]
        how = (
            f'set licence = "{country}-<class>" in the band file'
            + (f" ({', '.join(known)})" if known else "")
            if known or not self._bands_rules or not self._bands_rules["licences"]
            else f"sdrdsp has no rules for {country} yet (docs/countries.md says how to add them)"
        )
        return (
            f"TX band limits are those of licence {limits} ({where}) but the stations "
            f"file says licence country {country}: {how}, or correct the stations file"
        )

    def _driver(self, r: Any) -> str:
        return r.spec.match.get("driver") or (r.device.driver if r.device else "")

    def devices(self) -> list[dict]:
        out = []
        for name, r in self.manager.resolved.items():
            driver = self._driver(r)
            if driver not in TX_GAIN:
                continue
            lo, hi = TX_GAIN[driver]
            item = {
                "name": name,
                "driver": driver,
                "present": r.device is not None,
                "gain_min": lo,
                "gain_max": min(hi, self.conf.max_gain.get(driver, hi)),
                "gain_default": TX_DEFAULT_GAIN[driver],
                "amp": driver == "hackrf" and self.conf.allow_amp,
                "options": dict(r.spec.options),
            }
            if r.device is None:
                item["why"] = r.problem or "not connected"
            elif getattr(r.device, "remote", None):
                item["why"] = "a remote radio: transmit only from radios plugged into this box"
            else:
                holder = self.manager.leases.holder(r.device.key)
                jobs = self.manager.supervisor.active_on(r.device.key)
                if jobs:
                    item["station"] = jobs[0].name  # the guard pauses it during TX
                if holder and holder != OWNER and not jobs:
                    item["why"] = f"held by {holder}"
            item["ok"] = "why" not in item
            out.append(item)
        return out

    def recordings(self) -> list[dict]:
        from .workbench import Catalog, capture_dirs

        try:
            caps = Catalog(capture_dirs(self.manager)).scan()
        except Exception:  # an unreadable folder must not take the page down
            return []
        keep = ("id", "name", "sample_rate", "frequency", "seconds", "datatype", "station")
        return [{k: c.get(k) for k in keep} for c in caps if c.get("seconds")]

    # -- sdrdsp -------------------------------------------------------------------
    def _sdrdsp(self) -> tuple[list[str], Path | None]:
        """How every sdrbox feature runs sdrdsp: the checkout on PYTHONPATH (an
        installed sdrdsp package is found without it), GNU Radio's python3."""
        s = self.manager.settings
        prefix = [s.sdrdsp_python, "-m", "sdrdsp"]
        if Path(s.sdrdsp_dir, "sdrdsp").is_dir():
            prefix = ["env", f"PYTHONPATH={s.sdrdsp_dir}", *prefix]
        return prefix, None

    def bands(self, *, refresh: bool = False) -> list[dict]:
        """Cache page polls, but verify current limits before a real arm.

        A new position asks again: the limits are those of the country the
        station stands in. So does a new GPS fix, or a dismissed one.
        """
        refresh = refresh or time.monotonic() - self._bands_at > BANDS_KEEP
        try:
            place = self._place()
        except location.LocationError as exc:
            self._bands = self._bands_file = self._bands_shape = self._bands_licence = None
            self._bands_rules = self._channels = self._gps = None
            self._bands_asked = exc
            self._bands_error = f"cannot tell which country the station is in: {exc}"
            return []
        asked = (place, gpsplace.stamp())
        until = (self._gps or {}).get("until")
        if asked != self._bands_asked or (until is not None and self.clock() > until):
            self._bands_retry, refresh = 0.0, True
        self._bands_asked = asked
        if (self._bands is not None and not refresh) or time.monotonic() < self._bands_retry:
            return self._bands or []
        base, cwd = self._sdrdsp()
        try:
            res = self._control([*base, "tx-bands"], cwd, TX_BANDS_TIMEOUT)
            if res.returncode == GPS_REFUSED:
                data = json.loads(res.stdout)
                gps = _gps(data.get("gps")) if isinstance(data, dict) else None
                if not (gps and gps["refused"]):
                    raise ValueError("tx-bands refused without saying why")
                if self._bands_asked == asked:  # else a newer question has its own answer
                    self._forget_bands(gps)
                    self._bands_retry = time.monotonic() + BANDS_RETRY
                return self._bands or []
            if res.returncode:
                raise RuntimeError(self._control_detail(res))
            data = json.loads(res.stdout)
            if not isinstance(data, dict) or not isinstance(data.get("bands"), list):
                raise ValueError("tx-bands did not return a bands object")
            if not self.simulated and not _valid_limits(data):
                raise ValueError("missing or invalid licence and ceiling in tx-bands")
            if not self.simulated and "gps" not in data and gpsplace.fix_file().exists():
                raise ValueError(
                    "this sdrdsp does not compare the position with the GPS: update it"
                )
            gps = _gps(data.get("gps"))
            if self._bands_asked != asked:
                return self._bands or []
            self._gps = gps
            self._bands, self._bands_file = data["bands"], data.get("file")
            shape = data.get("shape")
            self._bands_shape = shape if isinstance(shape, dict) else None
            lic = data.get("licence")
            self._bands_licence = lic if isinstance(lic, str) else None
            self._bands_rules = _rules(data)
            self._channels = txbeacon.parse_channels(data.get("channels"))
            self._bands_at = time.monotonic()
            self._bands_error = None
            self._bands_busy = False
            self._bands_retry = 0.0
        except (OSError, RuntimeError, ValueError, RecursionError) as exc:
            if self._bands_asked != asked:
                return self._bands or []
            self._forget_bands(None)
            self._bands_busy = isinstance(exc, _ControlBusy)
            # Capacity is transient; an actual command/format failure is held
            # briefly because the dashboard polls this method.
            if not self._bands_busy:
                self._bands_retry = time.monotonic() + BANDS_RETRY
            detail = _bounded_utf8(str(exc) or type(exc).__name__, TX_CONTROL_ERROR_BYTES)
            self._bands_error = f"cannot run sdrdsp ({' '.join(base)} tx-bands): {detail}"
        return self._bands or []

    def _forget_bands(self, gps: dict | None) -> None:
        self._bands = self._bands_file = self._bands_shape = self._bands_licence = None
        self._bands_rules = self._channels = self._bands_error = None
        self._bands_busy = False
        self._gps = gps

    def _place(self) -> tuple[float, float] | None:
        """The station's position as it is saved now, None when none is.
        LocationError when one is there that cannot be read."""
        return location.standing(self.manager.config)

    def _direct(self, argv: list[str]) -> tuple[list[str], dict[str, str]]:
        """A command and its environment, with the position whose country's rules
        hold (sdrdsp.bands). Without one here sdrdsp looks for the saved one
        itself and refuses when it cannot read it."""
        command, env = oscompat.direct(argv)
        env = dict(os.environ if env is None else env)
        try:
            place = self._place()
        except location.LocationError as exc:
            raise OSError(str(exc)) from None  # as if it could not be started
        if place:
            env["SDRBOX_LAT"], env["SDRBOX_LON"] = map(str, place)
        return command, env

    def _control(self, argv: list[str], cwd: Path | None, timeout: float) -> ProcessOutput:
        """Run a short sdrdsp query with bounded pipes and an absolute lifetime."""
        if not self._control_slots.acquire(blocking=False):
            raise _ControlBusy(
                f"{TX_CONTROL_JOBS} TX preflight commands are already running; retry shortly"
            )
        try:
            command, env = self._direct(argv)
            proc = self.control_popen(
                command,
                env=env,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                **oscompat.GROUP,
            )
            result = bounded_communicate(
                proc,
                timeout,
                stdout_limit=TX_CONTROL_STDOUT_BYTES,
                stderr_limit=TX_CONTROL_STDERR_BYTES,
                stop=lambda: oscompat.signal_group(proc.pid, oscompat.SIGKILL),
            )
            if result.error:
                raise RuntimeError(result.error)
            return result
        finally:
            self._control_slots.release()

    @staticmethod
    def _control_detail(result: ProcessOutput) -> str:
        """A safe diagnostic from an already bounded child result."""
        text = (result.stderr or result.stdout).strip()
        line = text.splitlines()[-1] if text else f"exit {result.returncode}"
        return _bounded_utf8(line, TX_CONTROL_ERROR_BYTES)

    def _check(self, argv: list[str], option: str = "--check") -> dict:
        base, cwd = self._sdrdsp()
        try:
            res = self._control([*base, *argv, option], cwd, TX_CHECK_TIMEOUT)
        except _ControlBusy as exc:
            raise ConsoleError(str(exc), 429) from None
        except (OSError, RuntimeError) as exc:
            detail = _bounded_utf8(str(exc) or type(exc).__name__, TX_CONTROL_ERROR_BYTES)
            raise ConsoleError(f"cannot run sdrdsp to check the request: {detail}", 503) from None
        try:
            plan = json.loads(res.stdout.strip().splitlines()[-1])
            if not isinstance(plan, dict):
                raise ValueError("plan is not an object")
        except (ValueError, IndexError):
            detail = self._control_detail(res) if (res.stderr or res.stdout) else "no output"
            raise ConsoleError(f"sdrdsp refused: {detail}", 422) from None
        if not plan.get("ok"):
            raise ConsoleError(f"refused: {plan.get('refused', 'unknown reason')}", 422)
        return plan

    # -- the request -----------------------------------------------------------
    def _validate(self, body: Any) -> tuple[dict, list[str], Any]:
        if not isinstance(body, dict):
            raise ConsoleError("body must be a JSON object", 400)
        self.bands(refresh=not self.simulated)
        if reasons := self.reasons():
            raise ConsoleError("; ".join(reasons), 403)
        if body.get("dummy_load") is not True:
            raise ConsoleError("confirm that a dummy load or a filtered antenna is connected", 422)
        devices = {d["name"]: d for d in self.devices()}
        name = str(body.get("device", ""))
        dev = devices.get(name)
        if dev is None:
            raise ConsoleError(f"{name!r} is not a HackRF or bladeRF of this box", 422)
        if not dev["ok"]:
            raise ConsoleError(f"{name}: {dev['why']}", 409)
        mode = str(body.get("mode", ""))
        if mode not in self.conf.modes:
            raise ConsoleError(f"mode must be one of {', '.join(self.conf.modes)}", 422)
        try:
            freq = int(parse_freq(body.get("freq")))
            gain = float(body.get("gain", dev["gain_default"]))
            packets = int(body.get("packets", 1))
        except (TypeError, ValueError) as exc:
            raise ConsoleError(str(exc), 422) from None
        if not dev["gain_min"] <= gain <= dev["gain_max"]:
            raise ConsoleError(
                f"TX gain for {name} must be {dev['gain_min']:g}..{dev['gain_max']:g} dB "
                "(tx_console: max_gain)",
                422,
            )
        amp = bool(body.get("amp", False))
        if amp and not dev["amp"]:
            raise ConsoleError("the HackRF amplifier is off (tx_console: allow_amp)", 422)
        text = str(body.get("text", "") or "").strip()
        aprs_text = str(body.get("aprs_text", "") or "").strip()
        if len(text) > TEXT_MAX or not BEACON_TEXT.fullmatch(text):
            raise ConsoleError(
                f"beacon text: letters, digits, spaces and / ? . , = -, {TEXT_MAX} at most", 422
            )
        if len(aprs_text) > 200 or not aprs_text.isprintable():
            raise ConsoleError("APRS text: printable, 200 characters at most", 422)
        r = self.manager.resolved[name]
        driver = dev["driver"]
        call = self.callsign()
        max_s = self.max_seconds()
        if max_s <= 0:
            raise ConsoleError(
                f"tx_guard: max_seconds ({self.guard.guard.max_seconds:g} s) leaves no time to "
                f"transmit: it must cover the transmission plus {GUARD_MARGIN:g} s of start-up "
                "and stop",
                409,
            )
        spec = f"{driver}:serial={r.device.serial}" if r.device.serial else driver
        argv = ["tx-test", spec, str(freq), mode, "--callsign", call, "--max-seconds", f"{max_s:g}"]
        if prefix := self.abroad_as():
            argv += ["--abroad-as", prefix]
        if mode in ("cw", "nbfm") and text:
            argv += ["--text", text]
        if mode == "aprs":
            argv += ["--packets", str(packets)]
            if aprs_text:
                argv += ["--aprs-text", aprs_text]
        recording = None
        if mode == "playback":
            from .workbench import Catalog, capture_dirs

            cid = str(body.get("recording", ""))
            recording = Catalog(capture_dirs(self.manager)).get(cid) if cid else None
            if recording is None:
                raise ConsoleError("pick one of your recordings for playback", 422)
            argv += ["--file", recording["path"]]
        if amp:  # part of what sdrdsp checks when arming
            argv.append("--allow-amp")
        request = {
            "device": name,
            "driver": driver,
            "freq": freq,
            "mode": mode,
            "gain": gain,
            "amp": amp,
            "text": text,
            "aprs_text": aprs_text,
            "packets": packets,
            "recording": recording["name"] if recording else None,
            "callsign": call,
        }
        return request, argv, r

    def _run_argv(self, argv: list[str], request: dict, r: Any, seconds: float) -> list[str]:
        if self.simulated:
            return [sys.executable, "-c", SIMULATED, f"{seconds:g}"]
        base, _ = self._sdrdsp()
        out = [*base, *argv, "--dummy-load", "--gain", f"{request['gain']:g}", "--no-guard"]
        for k, v in r.spec.options.items():  # e.g. xb200=auto for the bladeRF on 2 m
            if k in TX_OPTIONS:
                out += ["--setting", f"{k}={v}"]
        return out

    # -- audit ------------------------------------------------------------------
    @property
    def audit_path(self) -> Path:
        if self.conf.audit_log is not None:
            return self.conf.audit_log
        if self.simulated:  # a demo or test run never writes the real station log
            return Path(self.manager.settings.data_dir) / "tx-audit.jsonl"
        return DEFAULT_AUDIT

    def audit(self, event: str, **data) -> None:
        """Append one line; raises ConsoleError when the log cannot be written."""
        entry = {"time": _now_iso(self.clock()), "event": event, **data}
        path = self.audit_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            raise ConsoleError(f"cannot write the TX audit log {path}: {exc}", 503) from None

    def audit_tail(self, limit: int = 50) -> list[dict]:
        """Newest redacted events first. Never hold an RF transition lock for a reader."""
        if not self._audit_readers.acquire(blocking=False):
            raise ConsoleError("Audit readers busy. Try again shortly.", 429)
        try:
            lines = fileio.read_tail_lines(
                self.audit_path, AUDIT_WINDOW, max(1, min(limit, AUDIT_ROWS))
            )
            rows = []
            for line in reversed(lines):
                if len(line) <= AUDIT_LINE:
                    with contextlib.suppress(ValueError, RecursionError):
                        if row := _audit_summary(json.loads(line.decode("utf-8"))):
                            rows.append(row)
            return rows
        except (OSError, fileio.FileBoundaryError) as exc:
            if isinstance(exc, FileNotFoundError) or isinstance(exc.__cause__, FileNotFoundError):
                return []  # The first audit entry creates the log.
            raise ConsoleError("Cannot read a stable TX audit log. Try again.", 503) from None
        finally:
            self._audit_readers.release()

    # -- arm, fire, stop -----------------------------------------------------------
    def _expire(self) -> None:
        now = self.clock()
        for aid in [a for a, x in self.armed.items() if x.expires <= now]:
            del self.armed[aid]

    def arm(self, body: Any, client: str) -> dict:
        by = self.sender(client, body)
        try:
            place, gps = self._place(), gpsplace.stamp()
            request, argv, r = self._validate(body)
            plan = self._check(argv)
            repeat = first = warning = None
            if body.get("beacon") is not None:
                seconds = float(plan.get("seconds") or self.conf.max_seconds)
                try:
                    repeat = txbeacon.parse_plan(body["beacon"], self.conf.beacon, request, seconds)
                    if repeat.unattended:
                        self._unattended_at_home(plan)
                    # What it identifies with is part of what is confirmed.
                    request["on_air"] = plan.get("on_air") or request["callsign"]
                except txbeacon.Refused as exc:
                    raise ConsoleError(str(exc), exc.status) from None
                self._keep_clear(request, plan)
                first = self._beacon(request, repeat).view()
                if repeat.listen and self._ears_free(repeat.listen, request, plan):
                    # Now rather than at the first turn. A busy channel is no reason to refuse.
                    with contextlib.suppress(ChannelBusy):
                        self._listen(repeat.listen, request, failed=422)
            else:
                warning = self._emergency(request, plan)
        except (ConsoleError, location.LocationError) as exc:
            self._audit_refusal("refused", client, body, str(exc))
            if isinstance(exc, ConsoleError):
                raise
            raise ConsoleError(f"cannot tell which country the station is in: {exc}", 403) from None
        armed = Armed(
            id=secrets.token_hex(8),
            request=request,
            plan=plan,
            argv=argv,
            device=request["device"],
            device_key=r.device.key,
            client=client,
            expires=self.clock() + self.conf.arm_seconds,
            beacon=repeat,
            warning=warning,
            place=place,
            gps=gps,
            by=by,
        )
        asked = {"every": repeat.every} if repeat else {"warning": warning} if warning else {}
        asked |= by.logged() if by else {}
        self.audit("armed", client=client, arm_id=armed.id, **request, **asked, plan=plan)
        with self._lock:
            self._expire()
            self.armed = {armed.id: armed}  # one armed request at a time
        pause = self._will_pause(request["freq"], request["device"], plan_span(plan))
        return {
            "arm_id": armed.id,
            "expires_in": self.conf.arm_seconds,
            "confirm": plan.get("on_air") or request["callsign"],
            "plan": plan,
            "request": request,
            "will_pause": pause,
            "beacon": first,
            "warning": warning,
        }

    @staticmethod
    def _unattended_at_home(plan: dict) -> None:
        """Refuse unless the plan itself says that the station is at home."""
        if plan.get("visiting") is not False:
            raise txbeacon.Refused(
                "a visitor's licence does not cover an unattended station: "
                "stay with the beacon, or run it at home",
                403,
            )

    def _on_channel(self, request: dict, plan: dict, *kinds: str) -> str | None:
        width = max(CHANNEL.get(request["mode"], 0), plan.get("occupied_bw") or 0)
        return txbeacon.on_channel(
            self._channels or [], kinds, request["freq"], width, plan.get("lo")
        )

    def _keep_clear(self, request: dict, plan: dict) -> None:
        """A beacon keeps off the calling and emergency frequencies of the place.
        Called right after _validate(), which has asked sdrdsp for them."""
        if self._channels is None:
            raise ConsoleError(
                "sdrdsp does not name the calling and emergency frequencies here, and a beacon "
                "must keep off them: update sdrdsp",
                422,
            )
        if met := self._on_channel(request, plan, "emergency", "calling"):
            raise ConsoleError(f"{met}. A beacon keeps off it: choose another frequency", 422)

    def _emergency(self, request: dict, plan: dict) -> str | None:
        """What to tell a person who sends once on an emergency frequency."""
        if self._channels is None:
            return (
                "sdrdsp does not name the emergency frequencies here: check it yourself, and "
                "update sdrdsp"
            )
        met = self._on_channel(request, plan, "emergency")
        return met and f"{met}. Listen first, and send nothing while emergency traffic is on it"

    def preview(self, body: Any) -> dict:
        """What the armed request would send, measured on its samples. Opens no radio."""
        if not isinstance(body, dict):
            raise ConsoleError("body must be a JSON object", 400)
        with self._lock:
            self._expire()
            armed = self.armed.get(str(body.get("arm_id", "")))
            if armed is None:
                raise ConsoleError("not armed, or the arm expired: arm again", 409)
            if self.current is not None or self.guard.session is not None:
                raise ConsoleError("a transmission is on air: preview when it has ended", 409)
        if armed.preview is None:
            got = self._check(armed.argv, "--preview").get("preview")
            if not isinstance(got, dict):
                raise ConsoleError("this sdrdsp has no preview: update it", 503)
            armed.preview = got
        mean = armed.preview.get("mean_dbfs")
        most = TX_GAIN[armed.request["driver"]][1]
        return {
            "arm_id": armed.id,
            "preview": armed.preview,
            # Against full-scale samples at the radio's highest gain, amplifier left out.
            "below_most_db": round(most - armed.request["gain"] - mean, 1)
            if isinstance(mean, (int, float))
            else None,
        }

    def _will_pause(
        self, freq: int, device: str | None = None, span: tuple[int, int] | None = None
    ) -> dict[str, str]:
        """Running stations the guard will pause, the radio's own one too."""
        from .txguard import RUNNING, at_risk

        jobs = self.manager.supervisor.jobs()
        running = {n for n, j in jobs.items() if j.state in RUNNING}
        out = {
            n: why
            for n, why in at_risk(self.manager, self.guard.guard, freq, span).items()
            if n in running
        }
        r = self.manager.resolved.get(device) if device else None
        if r is not None and r.device is not None:
            for job in self.manager.supervisor.active_on(r.device.key):
                out.setdefault(job.name, "holds the transmitting radio")
        return out

    def _audit_refusal(self, event: str, client: str, body: Any, reason: str) -> None:
        keep = ("device", "freq", "mode", "gain", "amp")
        req = {k: body.get(k) for k in keep} if isinstance(body, dict) else {}
        with contextlib.suppress(TypeError, ValueError):  # else logged as typed
            req["freq"] = int(parse_freq(req["freq"])) if req.get("freq") is not None else None
        with contextlib.suppress(ConsoleError):
            self.audit(event, client=client, reason=reason, **self._asker(), **req)

    @staticmethod
    def _asker() -> dict:
        """For the audit line of a stop, which anybody who is logged in may ask for."""
        asked = origin.current()
        return {"person": asked.name} if asked.account else {}

    def disarm(self, client: str) -> dict:
        with self._lock:
            ids = list(self.armed)
            self.armed.clear()
        if ids:
            with contextlib.suppress(ConsoleError):
                self.audit("disarmed", client=client, arm_id=ids[0], **self._asker())
        return {"disarmed": ids}

    def fire(self, body: Any, client: str) -> dict:
        if not isinstance(body, dict):
            raise ConsoleError("body must be a JSON object", 400)
        by = self.sender(client, body)
        with self._transition_lock:
            armed = self._take_arm(body, client, by)
            if armed.beacon is not None:
                return self._start_beacon(armed, client)
            return self._start(armed, client)

    def _take_arm(self, body: dict, client: str, by: Sender | None = None) -> Armed:
        with self._lock:
            self._expire()
            armed = self.armed.get(str(body.get("arm_id", "")))
            if armed is None:
                self._audit_refusal("refused", client, {}, "not armed, or the arm expired")
                raise ConsoleError("not armed, or the arm expired: arm again", 409)
            if armed.by != by:
                self._audit_refusal("refused", client, armed.request, "armed by somebody else")
                who = armed.by.name if armed.by else "somebody else"
                raise ConsoleError(f"{who} armed this: only they can send it. Arm your own", 403)
            if str(body.get("confirm", "")).strip().upper() not in _calls(armed):
                self._audit_refusal("refused", client, armed.request, "confirmation mismatch")
                raise ConsoleError("type your callsign exactly to confirm", 422)
            if reasons := self.reasons():
                raise ConsoleError("; ".join(reasons), 403)
            if self._moved(armed):
                raise ConsoleError("the station's position has changed: arm again", 409)
            if gpsplace.stamp() != armed.gps:
                raise ConsoleError("a new GPS position has come in: arm again", 409)
            if self.current is not None:
                raise ConsoleError("a transmission is already on air; stop it first", 409)
            if self.guard.session is not None:
                raise ConsoleError("another transmission (sdrdsp tx-test) holds the TX guard", 409)
            del self.armed[armed.id]
            return armed

    def _moved(self, armed: Armed) -> bool:
        """Whether the rules may be other ones than when it was armed."""
        try:
            return self._place() != armed.place
        except Exception:  # whatever it is: the watchdog of a transmission asks this, too
            return True

    # -- the GPS (gpsplace.py) ----------------------------------------------------
    def fix_arrived(self) -> None:
        """A new GPS fix, which what is on the air was checked without: check again,
        and stop when it contradicts the saved position or cannot be compared."""
        if self.current is None and not self.armed and not (self.beacon and self.beacon.on):
            return  # the next poll of the page asks
        try:
            for _ in range(GPS_TRIES):
                self.bands(refresh=True)
                if not self._bands_busy:
                    break
                time.sleep(0.5)
            why = self.gps_refused or self._bands_error
        except Exception as exc:  # whatever it is, what cannot be checked stops
            why = f"cannot compare the new GPS position: {exc}"[:300]
        if why:
            self.stop("gps", why, broken=True)

    def _gps_view(self) -> dict | None:
        """For the page, with the height that belongs to a position it can save."""
        gps = self._gps
        if gps and gps["refused"]:
            fix = gpsplace.fix() or {}
            if fix.get("time") == gps["time"]:
                return {**gps, "alt": fix.get("alt")}
        return gps

    def dismiss_gps(self, body: Any, client: str) -> dict:
        """A person says that the GPS fix is wrong and the saved position right."""
        by = self.sender(client)
        if not self.token_set:
            raise ConsoleError(
                "the dashboard has no login, so anybody could say this: "
                "create a token with `sudo sdrbox token` first",
                403,
            )
        if not isinstance(body, dict) or type(body.get("time")) not in (int, float):
            raise ConsoleError('body must be {"time": <time of the GPS position>}', 400)
        try:
            place = self._place()
        except location.LocationError as exc:
            raise ConsoleError(f"cannot tell which country the station is in: {exc}", 409) from None
        self.bands(refresh=True)
        gps, fix = self._gps, gpsplace.fix()
        if not (gps and gps["refused"] and fix):
            raise ConsoleError("no GPS position stops the transmitting now", 409)
        if not gps["time"] == fix.get("time") == body["time"]:
            raise ConsoleError("a newer GPS position has come in: look at it first", 409)
        # The audit line comes first, as for a transmission.
        self.audit(
            "gps-dismissed",
            client=client,
            gps={k: gps[k] for k in ("lat", "lon", "time", "name")},
            saved=place,
            **(by.logged() if by else {}),
        )
        try:
            gpsplace.dismiss(fix, place, f"{by.name if by else 'dashboard'}, {client}")
        except (OSError, ValueError) as exc:
            raise ConsoleError(
                f"cannot keep that the GPS position was dismissed: {exc}", 503
            ) from None
        self.bands(refresh=True)
        return {"gps": self._gps}

    # -- beacon (txbeacon.py) ------------------------------------------------------
    def _beacon(self, request: dict, plan: txbeacon.Plan) -> txbeacon.Beacon:
        if self.beacon is not None and self.beacon.on:
            raise ConsoleError("a beacon already runs; stop it first", 409)
        try:
            return txbeacon.Beacon(self, request, plan)
        except txbeacon.Refused as exc:
            raise ConsoleError(str(exc), exc.status) from None

    def _start_beacon(self, armed: Armed, client: str) -> dict:
        try:
            beacon = self._beacon(armed.request, armed.beacon)
        except ConsoleError as exc:
            self._audit_refusal("refused", client, armed.request, str(exc))
            raise
        beacon.by = armed.by
        view = beacon.view()
        keep = ("every", "minute", "window", "unattended", "listen")
        # The audit line comes first, as for a single transmission.
        self.audit(
            "beacon",
            client=client,
            arm_id=armed.id,
            beacon=beacon.id,
            until=_now_iso(beacon.until),
            **armed.request,
            **{k: view[k] for k in keep},
            **(armed.by.logged() if armed.by else {}),
        )
        self.beacon = beacon
        self.manager.publish("sdrbox", {"event": "tx", "state": "beacon on", **view})
        beacon.start()
        return {"on_air": False, "beacon": view}

    def _armed_beacon(self, armed: Armed) -> dict | None:
        """What the armed repeat would do if it were confirmed now."""
        if armed.beacon is None:
            return None
        try:
            return txbeacon.Beacon(self, armed.request, armed.beacon).view()
        except txbeacon.Refused as exc:
            return {"why": str(exc)}

    def beacon_fire(self, beacon: txbeacon.Beacon, due: float) -> Transmission | None:
        """One transmission of a beacon, checked like a new request."""
        if not self.still_may(beacon.by):
            raise ConsoleError(NO_RIGHT_NOW, 403)
        body = {**beacon.request, "dummy_load": True}
        try:
            place = self._place()
        except location.LocationError as exc:
            raise ConsoleError(f"cannot tell which country the station is in: {exc}", 403) from None
        request, argv, r = self._validate(body)
        if request["callsign"] != beacon.request["callsign"]:
            raise ConsoleError(
                f"the callsign is now {request['callsign']}, which nobody confirmed", 403
            )
        plan = self._check(argv)
        self._keep_clear(request, plan)
        if beacon.plan.unattended:
            try:
                self._unattended_at_home(plan)
            except txbeacon.Refused as exc:
                raise ConsoleError(str(exc), exc.status) from None
        air = plan.get("on_air") or request["callsign"]
        if air != beacon.request.get("on_air", air):
            raise ConsoleError(f"the call on the air is now {air}, which nobody confirmed", 403)
        first = self._goes_first(request, plan)
        if first:
            raise ConsoleError(f"{first} goes first", 409)
        armed = Armed(
            id=secrets.token_hex(8),
            request=request,
            plan=plan,
            argv=argv,
            device=request["device"],
            device_key=r.device.key,
            client="beacon",
            expires=self.clock(),
            place=place,
            by=beacon.by,
        )
        ears = beacon.plan.listen
        guarded = bool(ears) and not self._ears_free(ears, request, plan)
        if guarded:  # the station on that radio pauses now instead of a second later
            with self._transition_lock:
                if not self._may_send(beacon):
                    return None
                try:
                    self._guard(armed, txbeacon.LATE + START_SLACK)
                except (DeviceBusy, GuardBusy) as exc:
                    raise ConsoleError(str(exc), 409) from None
        try:
            while ears:
                try:
                    self._listen(ears, request)
                    break
                except ChannelBusy:
                    if not beacon.wait(due):
                        raise
            with self._transition_lock:
                if not self._may_send(beacon, listening=guarded):
                    return None
                started, guarded = guarded, False  # from here on _start() ends it
                self._start(armed, "beacon", guarded=started)
                return self.current
        finally:
            if guarded:
                self.guard.end("TX console: nothing was sent", console_arm_id=armed.id)

    def _may_send(self, beacon: txbeacon.Beacon, listening: bool = False) -> bool:
        """Under _transition_lock: False when Stop came meanwhile."""
        if beacon.on and (self.current is not None or (self.guard.session and not listening)):
            raise ConsoleError("another transmission goes first", 409)
        return beacon.on

    def _goes_first(self, request: dict, plan: dict) -> str | None:
        """A receiver that a beacon must not interrupt: a recording or a scheduled run."""
        scheduler = getattr(self.manager, "scheduler", None)
        runs = {run.station for run in getattr(scheduler, "active", {}).values()}
        for name in self._will_pause(request["freq"], request["device"], plan_span(plan)):
            station = self.manager.station(name)
            if name in runs or getattr(station, "run", None) == "recorder":
                return name
        return None

    def listeners(self) -> list[dict]:
        """The radios that can check a channel, the transmitting one included."""
        from .survey import NOISE_GAIN

        out = []
        for name, r in self.manager.resolved.items():
            driver = self._driver(r)
            if driver not in NOISE_GAIN:
                continue
            why = busy = None
            if r.device is None:
                why = r.problem or "not connected"
            elif r.device.remote:
                why = "a radio of another computer"
            elif jobs := self.manager.supervisor.active_on(r.device.key):
                busy = jobs[0].name
            out.append(
                {"name": name, "driver": driver, "ok": why is None, "why": why, "busy": busy}
            )
        return out

    def _ears_free(self, name: str, request: dict, plan: dict) -> bool:
        """Whether that radio can listen as it is. False: once the TX guard has
        paused the station on it, as it does for this transmission anyway."""
        radio = {x["name"]: x for x in self.listeners()}.get(name)
        if radio is None:
            raise ConsoleError(f"{name!r} is not a receiver of this box", 422)
        if not radio["ok"]:
            raise ConsoleError(f"cannot listen first: {name}: {radio['why']}", 409)
        busy = radio["busy"]
        if busy and busy not in self._will_pause(
            request["freq"], request["device"], plan_span(plan)
        ):
            raise ConsoleError(
                f"cannot listen first: {name} is busy with {busy}, which this transmission does "
                "not pause: choose another radio or stop that station",
                409,
            )
        return not busy

    def _listen(self, name: str, request: dict, failed: int = 503) -> None:
        """Raise ChannelBusy while somebody uses the request's channel, and
        ConsoleError when `name` cannot tell (`failed`: the radio said so)."""
        from . import biastee
        from .gain import sdrdsp_target
        from .survey import noise_gain

        r = self.manager.resolved.get(name)
        if r is None or r.device is None:
            raise ConsoleError(f"cannot listen first: {name} is not connected", 409)
        driver = self._driver(r)
        base, cwd = self._sdrdsp()
        target = "simulate" if self.simulated else sdrdsp_target(r.device)
        freq = request["freq"] + int(r.spec.upconverter or 0)
        argv = [*base, "listen", target, str(freq), "--width", str(CHANNEL[request["mode"]])]
        argv += ["--gain", f"{noise_gain(driver, freq, freq):g}"]
        for k, v in biastee.device_settings(r.spec, driver).items():
            argv += ["--setting", f"{k}={v}"]
        lease = None
        try:
            if not self.simulated:
                lease = self.manager.leases.acquire(r.device.key, OWNER)
            res = self._control(argv, cwd, LISTEN_TIMEOUT)
        except (DeviceBusy, _ControlBusy) as exc:
            raise ConsoleError(f"cannot listen first: {exc}", 409) from None
        except (OSError, RuntimeError) as exc:
            detail = _bounded_utf8(str(exc) or type(exc).__name__, TX_CONTROL_ERROR_BYTES)
            raise ConsoleError(f"cannot listen first: {detail}", failed) from None
        finally:
            if lease is not None:
                self.manager.leases.release(r.device.key, OWNER, lease)
        try:
            got = json.loads(res.stdout.strip().splitlines()[-1])
            busy, over = got["busy"], float(got["over_db"])
        except (ValueError, IndexError, KeyError, TypeError):
            raise ConsoleError(
                f"cannot listen first: {name}: {self._control_detail(res)}", failed
            ) from None
        if busy is not False:
            raise ChannelBusy(
                f"the channel is in use ({over:.0f} dB over the noise on {name})", 409
            )

    def beacon_note(self, event: str, beacon: txbeacon.Beacon, **data) -> None:
        """Best effort: a transmission itself is never sent without its audit line."""
        req = {k: beacon.request[k] for k in ("device", "driver", "freq", "mode")}
        with contextlib.suppress(ConsoleError):
            self.audit(event, beacon=beacon.id, **req, **data)
        if event == "beacon-ended":
            self.manager.publish(
                "sdrbox", {"event": "tx", "state": "beacon off", "why": beacon.ended_why}
            )

    def _guard(self, armed: Armed, seconds: float) -> dict:
        """Pause the receivers for an armed request."""
        return self.guard.begin(
            armed.request["freq"],
            armed.device,
            seconds,
            plan_span(armed.plan),
            console_arm_id=armed.id,
        )

    def _start(self, armed: Armed, client: str, guarded: bool = False) -> dict:
        """guarded: _guard() has paused the receivers already."""
        if not self.still_may(armed.by):
            if guarded:
                self.guard.end("TX console: no right to transmit", console_arm_id=armed.id)
            raise ConsoleError(NO_RIGHT_NOW, 403)
        req = armed.request
        who = armed.by.logged() if armed.by else {}
        seconds = float(armed.plan.get("seconds") or self.conf.max_seconds)
        r = self.manager.resolved[armed.device]
        argv = self._run_argv(armed.argv, req, r, seconds)
        # The audit line comes first: if it cannot be written, nothing is sent.
        try:
            self.audit("fire", client=client, arm_id=armed.id, argv=argv, **who, **req)
        except ConsoleError:
            if guarded:
                self.guard.end("TX console: no audit log", console_arm_id=armed.id)
            raise
        guard_view = self.guard.session.view() if guarded and self.guard.session else None
        leased: Lease | None = None
        try:
            if guard_view is None:
                guard_view = self._guard(armed, seconds + START_SLACK + 30)
            if not self.simulated:
                leased = self.manager.leases.acquire(armed.device_key, OWNER)
            command, env = self._direct(argv)
            proc = self.popen(
                command,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                # A text iterator's readline grows without limit when a broken
                # transmitter never writes a newline. Drain bounded bytes in
                # _read(), like the ordinary decoder supervisor does.
                bufsize=0,
                **oscompat.GROUP,  # Ctrl-C from Stop reaches sdrdsp only
            )
        except Exception as exc:
            if leased is not None:
                self.manager.leases.release(armed.device_key, OWNER, leased)
            if guard_view is not None:
                self.guard.end("TX console: the transmitter did not start", console_arm_id=armed.id)
            with contextlib.suppress(ConsoleError):
                self.audit("failed", client=client, arm_id=armed.id, reason=str(exc))
            if isinstance(exc, (DeviceBusy, GuardBusy)):
                raise ConsoleError(str(exc), 409) from None
            raise ConsoleError(f"cannot start sdrdsp: {exc}", 500) from None
        now = self.clock()
        tx = Transmission(armed, proc, now, now + seconds + START_SLACK)
        tx.deadline = time.monotonic() + seconds + START_SLACK
        with self._lock:
            self.current = tx
            # Shutdown can race an in-flight Popen. The watcher must stop
            # this child even if shutdown saw no process yet.
            if self.guard.stopping:
                tx.stop_reason = "sdrbox stopping"
        threading.Thread(target=self._read, args=(tx,), name="tx-out", daemon=True).start()
        threading.Thread(
            target=self._watch, args=(tx, leased), name="tx-watch", daemon=True
        ).start()
        self.manager.publish(
            "sdrbox",
            {
                "event": "tx",
                "state": "on air",
                "device": armed.device,
                "freq": req["freq"],
                "mode": req["mode"],
            },
        )
        return {**tx.view(now), "paused": guard_view.get("paused", {})}

    def _read(self, tx: Transmission) -> None:
        out = getattr(tx.proc, "stdout", None)
        if out is None:
            tx.output_done.set()
            return
        try:
            for line in bounded_output_lines(out, TX_OUTPUT_LINE_BYTES):
                if line := line.rstrip():
                    with self._lock:
                        tx.lines.append(_bounded_utf8(line, TX_RETAINED_LINE_BYTES))
        except OutputLineTooLong as exc:
            detail = str(exc).replace("decoder output", "transmitter output")
            self._output_failure(tx, detail)
        except (OSError, ValueError) as exc:
            self._output_failure(tx, f"cannot read transmitter output: {exc}")
        finally:
            tx.output_done.set()

    def _output_failure(self, tx: Transmission, detail: str) -> None:
        """Fail closed on an output-contract violation and make it observable."""
        detail = _bounded_utf8(detail, TX_RETAINED_LINE_BYTES)
        with self._lock:
            if tx.output_error is None:
                tx.output_error = detail
            if tx.stop_reason is None:
                tx.stop_reason = "transmitter output failure"
            tx.lines.append(
                _bounded_utf8(f"ERROR: {detail}; transmitter stopped", TX_RETAINED_LINE_BYTES)
            )
        # This is deliberately outside the state lock. Stopping RF must never
        # wait for a page, audit write or output reader.
        self._signal(tx, oscompat.SIGKILL)

    def _audit_output(self, tx: Transmission) -> list[str]:
        """A newest-prioritised selection whose JSON representation has a hard cap."""
        with self._lock:
            recent = list(tx.lines)[-5:]
        remaining = TX_AUDIT_OUTPUT_BYTES - 2  # JSON list brackets
        selected: list[str] = []
        for line in reversed(recent):
            if remaining <= 3:
                break
            value = _bounded_json_text(line, remaining)
            encoded = len(json.dumps(value, ensure_ascii=True).encode("utf-8"))
            if selected:
                encoded += 1  # comma
            if encoded > remaining:
                break
            selected.append(value)
            remaining -= encoded
        return list(reversed(selected))

    def _signal(self, tx: Transmission, sig: int) -> None:
        with contextlib.suppress(OSError, ProcessLookupError):
            pid = getattr(tx.proc, "pid", None)
            if isinstance(pid, int):  # its own session: sdrdsp and anything it started
                oscompat.signal_group(pid, sig)
            else:
                tx.proc.send_signal(sig)

    def _watch(self, tx: Transmission, leased: Lease | None, tick: float = 0.2) -> None:
        interrupted_at = None
        while tx.proc.poll() is None:
            now = self.clock()
            try:
                # sdrdsp was handed the position and cannot see that the saved one changed.
                moved = self._moved(tx.armed)
                if tx.stop_reason is None and not self.switched_on():
                    self.stop("switch", "switched off (sudo sdrbox tx off)")
                elif tx.stop_reason is None and not self.still_may(tx.armed.by):
                    self.stop("accounts", NO_RIGHT_NOW)
            except Exception as exc:  # what cannot be checked does not stay on the air
                log.exception("a check of the transmission failed")
                moved = False
                tx.stop_reason = tx.stop_reason or f"a check failed: {exc}"
            with self._transition_lock:
                with self._lock:
                    overdue = now >= tx.until or time.monotonic() >= tx.deadline
                    if tx.stop_reason is None and overdue:
                        tx.stop_reason = "max_seconds"
                    if tx.stop_reason is None and moved:
                        tx.stop_reason = "the saved position has changed"
                    stopping = tx.stop_reason is not None
                if stopping:
                    if interrupted_at is None:
                        interrupted_at = time.monotonic()
                        self._signal(tx, signal.SIGINT)
                    elif time.monotonic() - interrupted_at >= STOP_GRACE:
                        self._signal(tx, oscompat.SIGKILL)
            time.sleep(tick)
        if not tx.output_done.wait(TX_OUTPUT_DRAIN_GRACE):
            # A descendant may have inherited stdout after the transmitter
            # exited. End the whole process group; never wait indefinitely for
            # an audit tail or let that descendant retain the pipe forever.
            self._output_failure(tx, "transmitter output pipe did not close after exit")
            tx.output_done.wait(0.1)
        self._finish(tx, leased)

    def _finish(self, tx: Transmission, leased: Lease | None) -> None:
        ended = self.clock()
        exit_code = tx.proc.poll()
        if tx.output_error and exit_code == 0:
            exit_code = 1
        # Stop and completion share the transition lock. Do not expose
        # current=None until the `ended` audit has either been fsynced or its
        # failure has been made visible in the final state and feed event.
        with self._transition_lock:
            if leased is not None:
                self.manager.leases.release(tx.armed.device_key, OWNER, leased)
            why = f"TX console: {tx.stop_reason or 'transmission ended'}"
            try:
                resumed = self.guard.end(why, console_arm_id=tx.armed.id)
            except Exception as exc:  # the page must be free again whatever happens
                log.exception("the receivers were not started again")
                resumed = {"errors": {"tx_guard": str(exc)}}
            try:
                ended_data = {
                    "arm_id": tx.armed.id,
                    "device": tx.armed.device,
                    "freq": tx.armed.request["freq"],
                    "mode": tx.armed.request["mode"],
                    "seconds": round(ended - tx.started, 1),
                    "exit_code": exit_code,
                    "stopped": tx.stop_reason,
                    "resumed": resumed.get("resumed", []),
                    "output": self._audit_output(tx),
                }
                if resumed.get("errors"):
                    ended_data["resume_errors"] = resumed["errors"]
                if resumed.get("left"):  # somebody else uses their radio by now
                    ended_data["left_stopped"] = resumed["left"]
                if tx.output_error:
                    ended_data["output_error"] = tx.output_error
                self.audit("ended", **ended_data)
            except Exception as exc:
                ended_error = str(exc)
                tx.audit_error = (
                    f"{tx.audit_error}; {ended_error}" if tx.audit_error else ended_error
                )
            with self._lock:
                tx.ended = ended
                tx.exit_code = exit_code
                if self.current is tx:
                    self.current = None
                self.last = tx
        self.manager.publish(
            "sdrbox",
            {
                "event": "tx",
                "state": "off air",
                "exit_code": tx.exit_code,
                "why": tx.stop_reason,
                "audit_error": tx.audit_error,
                "output_error": tx.output_error,
            },
        )

    def stop(self, client: str, reason: str = "stopped by hand", *, broken: bool = False) -> dict:
        """Ends what is on air and the beacon behind it. broken: nobody asked for it."""
        with self._transition_lock:  # beacon_fire() cannot start anything meanwhile
            view = self._stop_tx(client, reason)
            if self.beacon is not None and self.beacon.on:
                self.beacon.end(reason, broken=broken)
                view["beacon"] = False
        return view

    def _stop_tx(self, client: str, reason: str) -> dict:
        with self._transition_lock:
            with self._lock:
                tx = self.current
                self.armed.clear()
                if tx is None:
                    return {"on_air": False}
                stopping = tx.stop_reason is not None
            if not stopping:
                # Stop RF first: a slow or unavailable audit filesystem must
                # never prolong a transmission.  The transition lock keeps
                # _finish() out until the stop audit attempt below completes,
                # so a fast child still cannot publish `ended` ahead of it.
                with self._lock:
                    tx.stop_reason = reason
                self._signal(tx, signal.SIGINT)
                try:
                    self.audit(
                        "stop", client=client, arm_id=tx.armed.id, reason=reason, **self._asker()
                    )
                except ConsoleError as exc:
                    # Stopping is the safety-critical action, so an unavailable
                    # audit disk must not prevent it. Keep that loss visible in
                    # the immediate response and in the final state instead.
                    with self._lock:
                        tx.audit_error = str(exc)
            with self._lock:
                view = tx.view(self.clock())
        return view

    def shutdown(self) -> None:
        tx = self.current
        self.stop("sdrbox", "sdrbox stopping")
        if tx is None:
            return
        deadline = time.monotonic() + STOP_GRACE + 1
        while tx.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if tx.proc.poll() is None:
            self._signal(tx, oscompat.SIGKILL)

    # -- views -------------------------------------------------------------------
    def max_seconds(self) -> float:
        """Longest planned transmission: tx_console's limit, and short enough that
        the guard's session (tx_guard: max_seconds) outlasts the watchdog, so the
        receivers never resume while the transmitter may still be keyed."""
        return min(self.conf.max_seconds, float(self.guard.guard.max_seconds) - GUARD_MARGIN)

    def state(self) -> dict:
        now = self.clock()
        with self._lock:
            self._expire()
            armed = next(iter(self.armed.values()), None)
            cur, last = self.current, self.last
        guard = self.guard.guard
        bands = self.bands()  # before reasons(): they compare the licence limits
        return {
            "enabled": not self.reasons(),
            "reasons": self.reasons(),
            "switched_on_by": self.switched_on(),
            "simulated": self.simulated,
            "callsign": self.callsign(),
            "licence": self.licence(),
            "modes": {m: MODES[m] for m in self.conf.modes},
            "max_seconds": max(0.0, self.max_seconds()),
            "watchdog_slack": START_SLACK,
            "guard": {"guard": guard.guard, "pause": list(guard.pause)},
            "devices": self.devices(),
            "bands": bands,
            "bands_file": self._bands_file,
            "band_shape": self._bands_shape,
            "bands_licence": self._bands_licence,
            "rules": self._bands_rules,
            "bands_error": self._bands_error,
            "gps": self._gps_view(),
            "recordings": self.recordings() if "playback" in self.conf.modes else [],
            "armed": (
                {
                    "arm_id": armed.id,
                    "expires_in": round(max(0.0, armed.expires - now), 1),
                    "by": armed.by.name if armed.by else None,
                    "request": armed.request,
                    "plan": armed.plan,
                    "beacon": self._armed_beacon(armed),
                    "warning": armed.warning,
                    "will_pause": self._will_pause(
                        armed.request["freq"], armed.device, plan_span(armed.plan)
                    ),
                }
                if armed
                else None
            ),
            "on_air": cur.view(now) if cur else None,
            "beacon": self.beacon.view() if self.beacon else None,
            "beacon_rules": {
                **txbeacon.rules(self.conf.beacon),
                "listeners": self.listeners() if self.conf.beacon else [],
            },
            "last": last.view(now) if last else None,
            "external": (
                self.guard.session.view()
                if self.guard.session is not None and cur is None
                else None
            ),
        }

    def summary(self) -> dict:
        with self._lock:
            cur, last = self.current, self.last
        out = {
            "enabled": not self.reasons(),
            "on_air": bool(cur),
            "freq": format_hz(cur.armed.request["freq"]) if cur else None,
        }
        if self.beacon is not None and self.beacon.on:
            out["beacon"] = True
        if last and last.audit_error:
            out["audit_error"] = last.audit_error
        if last and last.output_error:
            out["output_error"] = last.output_error
        return out

    # -- API ---------------------------------------------------------------------
    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException, Request
        from fastapi.responses import FileResponse

        from .web import STATIC

        def call(fn, *args):
            try:
                return fn(*args)
            except ConsoleError as exc:
                raise HTTPException(exc.status, str(exc)) from None

        def client(request: Request) -> str:
            return request.client.host if request.client else "?"

        @app.get("/tx", include_in_schema=False)
        def tx_page():
            return FileResponse(STATIC / "tx.html")

        @app.get("/api/tx/console")
        def console_state():
            may = access.rights(access.asking(), self.transmits(access.asking().id))
            return {
                **self.state(),
                "refused_you": None if access.TRANSMIT in may else access.NEEDS[access.TRANSMIT],
            }

        @app.get("/api/tx/audit")
        def tx_audit(limit: int = 50):
            if not self.token_set:
                raise HTTPException(403, "Dashboard login must be enabled to review TX history.")
            return call(self.audit_tail, limit)

        def tx_arm(request, body=Body(None)):  # noqa: B008
            return call(self.arm, body, client(request))

        def tx_fire(request, body=Body(None)):  # noqa: B008
            return call(self.fire, body, client(request))

        def tx_preview(request, body=Body(None)):  # noqa: B008
            return call(self.preview, body)

        def tx_disarm(request):
            return self.disarm(client(request))

        def tx_gps_dismiss(request, body=Body(None)):  # noqa: B008
            return call(self.dismiss_gps, body, client(request))

        def tx_stop(request):
            return self.stop(client(request))

        # This module postpones annotations (strings); FastAPI must see the
        # classes, so they are set here and the routes added afterwards.
        for path, fn in (
            ("/api/tx/arm", tx_arm),
            ("/api/tx/fire", tx_fire),
            ("/api/tx/preview", tx_preview),
            ("/api/tx/disarm", tx_disarm),
            ("/api/tx/gps/dismiss", tx_gps_dismiss),
            ("/api/tx/stop", tx_stop),
        ):
            fn.__annotations__["request"] = Request
            if "body" in fn.__code__.co_varnames[: fn.__code__.co_argcount]:
                fn.__annotations__["body"] = Any
            app.post(path)(fn)
