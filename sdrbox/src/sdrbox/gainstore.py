"""Best gain per radio (serial) and band, what each station runs with, and why.

One JSON file (default /var/lib/sdrbox/gain/tuning.json, in backups):

    policy    dashboard overrides of the stations file's `autotune:` section
    radios    "<driver>:<serial>" -> bands -> "<band>[|<path>]" -> record
    applied   station -> the setting it was started with, and where it came from

A band record:

    best        the tuned setting (sdrbox/gainmodel.py) and its measurement
    pin         a setting fixed by hand from the dashboard: wins over best
    trial       a neighbour being tried for `trial_hours` (refine: explore)
    traffic     per setting label: decoded messages, seconds on air, SNR sum
    ladder_bad  labels the last sweep found overloading (trials never go there)
    history     the last tunes, newest last
    dc          bladeRF 1: the last DC offset calibration on this band
    dc_failed   why the last one failed

The sdrbox server and the station launcher (`sdrbox gain launch`, a separate
process) both write it, under a lock file, replacing it atomically.
"""

from __future__ import annotations

import contextlib
import json
import math
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import fileio, gainmodel
from .config import ConfigError
from .paths import native

DEFAULT_PATH = native("/var/lib/sdrbox/gain/tuning.json")

POLICY_DEFAULTS: dict[str, Any] = {
    # quick: tune before a station starts when its radio has no fresh setting
    #        for the band; stored: only use what is stored; off: programs' own gain
    "prelaunch": "quick",
    # off | observe (count decodes per setting, promote a clearly better one
    # at the next start) | explore (also try the neighbouring settings for
    # trial_hours each, restarting the station for a few seconds to switch)
    "refine": "observe",
    "max_age_days": 14.0,
    "headroom_db": 3.0,
    "knee_db": 4.0,
    "airspy_preset": "linearity",
    "hackrf_rx_amp": False,
    "trial_hours": 6.0,
    "min_messages": 30,
    "tune_timeout": 25.0,
    # bladeRF 1: measure and remove its DC offset at every start (dccal.py)
    "dc_calibration": True,
}
PRELAUNCH = ("quick", "stored", "off")
REFINE = ("off", "observe", "explore")
HISTORY = 10
# How the tuner chose. 2: an Airspy's own noise is measured (issue 358); before,
# it often stopped far too low. 3: one gain step that gives less than the radio's table
# says no longer passes for compression.
RULE = 3
RETRY_AFTER_FAIL_S = 3600.0


def parse_policy(raw: Any, base: dict | None = None) -> dict[str, Any]:
    """Check an `autotune:` mapping (stations file or dashboard) on top of base."""
    out = dict(POLICY_DEFAULTS if base is None else base)
    if raw is None:
        return out
    if not isinstance(raw, dict):
        raise ConfigError("autotune: expected a mapping")
    if unknown := set(raw) - set(POLICY_DEFAULTS):
        raise ConfigError(f"autotune: unknown keys {', '.join(sorted(unknown))}")
    for key, value in raw.items():
        default = POLICY_DEFAULTS[key]
        if key == "prelaunch":
            if value not in PRELAUNCH:
                raise ConfigError(f"autotune: prelaunch is {', '.join(PRELAUNCH)}, not {value!r}")
        elif key == "refine":
            if value not in REFINE:
                raise ConfigError(f"autotune: refine is {', '.join(REFINE)}, not {value!r}")
        elif key == "airspy_preset":
            if value not in gainmodel.AIRSPY_PRESETS:
                raise ConfigError("autotune: airspy_preset is linearity or sensitivity")
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"autotune: {key} is true or false")
        else:
            try:
                value = type(default)(value)
            except (TypeError, ValueError):
                raise ConfigError(f"autotune: {key} must be a number") from None
            if not math.isfinite(value) or value < 0:
                raise ConfigError(f"autotune: {key} must be a positive number")
        out[key] = value
    return out


def band_key(band: str, path: str = "") -> str:
    return f"{band}|{path}" if path else band


@dataclass
class Decision:
    """What a station starts with."""

    setting: dict | None  # None: the program's own default (or the station's gain)
    source: str  # station | pinned | trial | tuned | stale | agc | default | none
    needs_tune: bool = False
    around: int | None = None  # ladder index of an old best: quick tune starts near it
    note: str = ""


class Store:
    def __init__(self, path: Path | str = DEFAULT_PATH):
        self.path = Path(path)
        self._cache: tuple[tuple[int, int, int], dict] | None = None

    # -- file ---------------------------------------------------------------
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix(".lock")
        with open(lock, "a+") as fh:
            try:
                import fcntl

                fcntl.flock(fh, fcntl.LOCK_EX)
            except ImportError:  # Windows: one writer at a time is the norm there
                pass
            yield

    def read(self) -> dict:
        try:
            s = self.path.stat()
        except OSError:
            return _empty()
        # Not the time alone: Linux stamps files in steps of up to 10 ms, and the
        # launcher saves twice in a row. Every save is a new file.
        seen = (s.st_mtime_ns, s.st_size, s.st_ino)
        if self._cache and self._cache[0] == seen:
            return self._cache[1]
        try:
            data = fileio.read_json(self.path)
        except OSError:  # it is there, so ask again the next time
            return self._cache[1] if self._cache else _empty()
        except ValueError:
            data = None
        self._cache = (seen, _whole(data))
        return self._cache[1]

    @contextlib.contextmanager
    def edit(self) -> Iterator[dict]:
        """Read, change and write back under the lock."""
        with self._locked():
            data = _whole(fileio.json_to_change(self.path))
            yield data
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
            fileio.replace(tmp, self.path)
            self._cache = None

    # -- records --------------------------------------------------------------
    def record(self, radio: str, bkey: str, data: dict | None = None) -> dict:
        data = self.read() if data is None else data
        return data["radios"].get(radio, {}).get("bands", {}).get(bkey) or {}

    def policy(self, section: dict | None) -> dict:
        """Stations file `autotune:` with the dashboard's changes on top."""
        base = parse_policy(section)
        try:
            return parse_policy(self.read().get("policy") or {}, base)
        except ConfigError:
            return base

    def set_policy(self, changes: dict, section: dict | None) -> dict:
        parse_policy(changes, parse_policy(section))  # raises on bad values
        with self.edit() as data:
            data["policy"] = {**(data.get("policy") or {}), **changes}
        return self.policy(section)


def _empty() -> dict:
    return {"version": 1, "policy": {}, "radios": {}, "applied": {}}


def _whole(data: Any) -> dict:
    return _empty() | (data if isinstance(data, dict) else {})


def _rec(data: dict, radio: str, driver: str, bkey: str) -> dict:
    r = data["radios"].setdefault(radio, {"driver": driver, "bands": {}})
    r["driver"] = driver
    return r["bands"].setdefault(bkey, {})


def save_tune(store: Store, radio: str, driver: str, bkey: str, result: dict, method: str,
              ladder: list[dict] | None = None, now: float | None = None) -> dict:  # fmt: skip
    """Keep an autotune result (sdrdsp autotune's final JSON) as the band's best."""
    now = time.time() if now is None else now
    best = gainmodel.normalize(driver, result["best"]["setting"])
    meas = {
        k: result.get(k)
        for k in (
            "rate",
            "bins",
            "enbw_bins",
            "floor_dbfs_hz",
            "floor_ref_dbfs_hz",
            "peak_dbfs",
            "floor_db",
            "floor_ref_db",
            "rise_db",
            "snr_db",
            "headroom_db",
            "reason",
        )
        if k in result
    }
    meas["warnings"] = result.get("warnings") or []
    with store.edit() as data:
        rec = _rec(data, radio, driver, bkey)
        rec["best"] = best
        rec["label"] = gainmodel.label(driver, best)
        rec["tuned_at"] = now
        rec["method"] = method
        rec["rule"] = RULE
        rec["measure"] = meas
        rec.pop("failed_at", None)
        rec.pop("failed", None)
        # steps the sweep found overloading: trials never go there
        rec["ladder_bad"] = [s.get("label") for s in result.get("steps", []) if not s.get("usable")]
        rec["steps"] = [
            {
                k: s.get(k)
                for k in (
                    "label",
                    "floor_db",
                    "floor_dbfs_hz",
                    "peak_dbfs",
                    "top_dbfs",
                    "snr_db",
                    "usable",
                    "why",
                )
            }
            for s in result.get("steps", [])
        ]
        hist = rec.setdefault("history", [])
        hist.append({"time": now, "method": method, "label": rec["label"], **meas})
        del hist[:-HISTORY]
        return rec


def save_failure(store: Store, radio: str, driver: str, bkey: str, why: str, now=None) -> None:
    with store.edit() as data:
        rec = _rec(data, radio, driver, bkey)
        rec["failed_at"] = time.time() if now is None else now
        rec["failed"] = why[-300:]


def save_dc(store: Store, radio: str, driver: str, bkey: str, result: dict | None,
            why: str = "") -> dict:  # fmt: skip
    """Keep a DC offset calibration with its band, or why it failed."""
    with store.edit() as data:
        rec = _rec(data, radio, driver, bkey)
        if result is None:
            rec["dc_failed"] = why[-300:]
        else:
            rec["dc"] = result
            rec.pop("dc_failed", None)
        return rec


def set_pin(store: Store, radio: str, driver: str, bkey: str, setting: dict | None) -> dict:
    setting = gainmodel.normalize(driver, setting) if setting is not None else None
    with store.edit() as data:
        rec = _rec(data, radio, driver, bkey)
        if setting is None:
            rec.pop("pin", None)
        else:
            rec["pin"] = setting
            rec["pin_label"] = gainmodel.label(driver, setting)
        return rec


def forget(store: Store, radio: str, bkey: str | None = None) -> bool:
    with store.edit() as data:
        r = data["radios"].get(radio)
        if r is None:
            return False
        if bkey is None:
            del data["radios"][radio]
            return True
        return r["bands"].pop(bkey, None) is not None


def set_applied(store: Store, station: str, info: dict | None) -> None:
    with store.edit() as data:
        if info is None:
            data["applied"].pop(station, None)
        else:
            data["applied"][station] = info


def outdated(driver: str, rec: dict) -> bool:
    """The band's best comes from a tuner that often chose far too little gain.
    One that decoded more than another setting has proved itself."""
    if not rec.get("best") or rec.get("method") == "traffic":
        return False
    rule = rec.get("rule", 1)
    if driver == "airspy" and rule < 2:
        return True
    return rule < 3 and any("compression" in (s.get("why") or "") for s in rec.get("steps") or [])


def decide(store: Store, policy: dict, radio: str, driver: str, bkey: str, *, station_gain,
           gain_mode: str | None, stages=None, ladder: list[dict] | None = None,
           now: float | None = None) -> Decision:  # fmt: skip
    """The setting a station starts with, in this order: the station's own
    gain or gain_stages, a pin, a running trial, a fresh tune; else tune now
    (prelaunch quick, or gain: tune), else a stale tune, else the program's default."""
    now = time.time() if now is None else now
    if stages is not None:
        return Decision(gainmodel.normalize(driver, stages), "station")
    if station_gain is not None:
        return Decision(None, "station")
    if gain_mode == "agc":
        return Decision(None, "agc")
    prelaunch = "quick" if gain_mode == "tune" else policy["prelaunch"]
    if prelaunch == "off":
        return Decision(None, "default")
    rec = store.record(radio, bkey)
    if rec.get("pin"):
        return Decision(rec["pin"], "pinned")
    trial = rec.get("trial")
    if trial and trial.get("setting"):
        return Decision(trial["setting"], "trial")
    best = rec.get("best")
    old = outdated(driver, rec)
    fresh = (
        best and now - float(rec.get("tuned_at", 0)) < policy["max_age_days"] * 86400 and not old
    )
    if fresh:
        return Decision(best, "tuned")
    recently_failed = now - float(rec.get("failed_at", 0)) < RETRY_AFTER_FAIL_S
    if prelaunch == "quick" and not recently_failed:
        near = ladder and best and not old
        around = gainmodel.ladder_index(driver, ladder, best) if near else None
        return Decision(best, "stale" if best else "none", needs_tune=True, around=around)
    if best:
        note = "from an older tuner, often too low" if old else "older than max_age_days"
        return Decision(best, "stale", note=note)
    note = "tuning failed less than an hour ago" if recently_failed else ""
    return Decision(None, "default", note=note)


# -- learning from decoded traffic ----------------------------------------------


def add_traffic(store: Store, radio: str, driver: str, bkey: str, counts: dict[str, dict]) -> None:
    """Merge counters {label: {msgs, seconds, snr_sum, snr_n}} into the record."""
    if not counts:
        return
    with store.edit() as data:
        rec = _rec(data, radio, driver, bkey)
        t = rec.setdefault("traffic", {})
        for label, c in counts.items():
            cur = t.setdefault(label, {})
            for k in ("msgs", "seconds", "snr_sum", "snr_n"):
                cur[k] = round(cur.get(k, 0) + c.get(k, 0), 3)
            if c.get("setting"):
                cur["setting"] = c["setting"]


def rate(stats: dict) -> float:
    return stats.get("msgs", 0) / stats["seconds"] if stats.get("seconds") else 0.0


def better(a: dict, b: dict, min_messages: int, min_seconds: float) -> str | None:
    """Why b's decodes beat a's, or None. A Poisson rate test (z >= 2 and at
    least 15 % more messages per hour), or the same rate within 10 % with a
    mean SNR 1.5 dB higher; both need enough messages and time on air."""
    for s in (a, b):
        if s.get("msgs", 0) < min_messages or s.get("seconds", 0) < min_seconds:
            return None
    ra, rb = rate(a), rate(b)
    var = b["msgs"] / b["seconds"] ** 2 + a["msgs"] / a["seconds"] ** 2
    z = (rb - ra) / math.sqrt(var) if var > 0 else 0.0
    if rb >= 1.15 * ra and z >= 2:
        return f"{rb * 3600:.0f} vs {ra * 3600:.0f} messages/h (z={z:.1f})"
    if a.get("snr_n", 0) >= 20 and b.get("snr_n", 0) >= 20 and abs(rb - ra) <= 0.1 * max(ra, 1e-9):
        sa, sb = a["snr_sum"] / a["snr_n"], b["snr_sum"] / b["snr_n"]
        if sb >= sa + 1.5:
            return f"same message rate, SNR {sb:.1f} vs {sa:.1f} dB"
    return None


def neighbours(driver: str, ladder: list[dict], setting: dict, bad_labels=()) -> list[dict]:
    """The ladder steps next to setting that the last sweep did not find overloading."""
    i = gainmodel.ladder_index(driver, ladder, setting)
    if i is None:
        return []
    out = []
    for j in (i - 1, i + 1):
        if 0 <= j < len(ladder) and gainmodel.label(driver, ladder[j]) not in (bad_labels or ()):
            out.append(ladder[j])
    return out
