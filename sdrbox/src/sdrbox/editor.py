"""Change stations in the stations file from the dashboard.

Every change is checked like `sdrbox check` (and against the schedules that
name stations) before anything is written. The old file is copied to a
timestamped backup first. Comments in the file are not kept by a dashboard
edit; the backup still has them.

Only `stations:` entries change (plus `location:` from the RF map and GPS
panels, a measured `ppm:`, a device clock expectation or a box of the fleet in
`remotes:`). Other devices and schedules
are written back as they were read. Only a shell user on the box can set
extra command-line arguments, resource limits, progress timeouts and the
fixed edge IQ streaming policy.
"""

from __future__ import annotations

import itertools
import os
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any

import yaml

from . import config as cfg

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
POLICY_KEYS = ("limits", "stall_timeout")
REFUSED_KEYS = ("args", *POLICY_KEYS)


class EditError(ValueError):
    pass


@dataclass(frozen=True)
class Saved:
    config: cfg.Config
    backup: Path | None


def _flow(value: Any) -> str:
    return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=10**6).strip()


def render(data: dict[str, Any]) -> str:
    """devices and stations one per line (as `sdrbox setup` writes them), the rest as YAML."""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# sdrbox stations file, last changed from the dashboard on {stamp}.",
        "# Check it with `sdrbox check`. The file before this change is in the backup",
        "# folder (comments are kept there, not here).",
        "",
    ]
    names = [*(data.get("devices") or {}), *(data.get("stations") or {})]
    width = max((len(str(n)) for n in names), default=0) + 1
    for section in ("devices", "stations"):
        entries = data.get(section) or {}
        lines.append(f"{section}:")
        lines += [f"  {(str(n) + ':').ljust(width)} {_flow(v)}" for n, v in entries.items()]
        lines.append("")
    rest = {k: v for k, v in data.items() if k not in ("devices", "stations")}
    if rest:
        lines.append(yaml.safe_dump(rest, sort_keys=False, width=100).rstrip())
    return "\n".join(lines).rstrip() + "\n"


def _with_remote(text: str, name: str, entry: dict[str, Any] | None) -> str:
    """`text` with one line under `remotes:` added, changed or removed. A guess
    from the usual layout: the caller checks that it means the right thing."""
    lines = text.rstrip().split("\n")
    new = [] if entry is None else [f"  {_flow({name: entry})[1:-1]}"]
    head = next((i for i, ln in enumerate(lines) if re.match(r"remotes:\s*(#.*)?$", ln)), None)
    if head is None:
        return "\n".join([*lines, "", "remotes:", *new]) + "\n"
    end = next(
        (i for i in range(head + 1, len(lines)) if re.match(r"[^\s#]", lines[i])), len(lines)
    )
    block = lines[head + 1 : end]
    indent = next((m[0] for ln in block if (m := re.match(r" +(?=[^\s#])", ln))), "  ")
    new = [indent + ln.strip() for ln in new]
    key = rf"{indent}['\"]?{re.escape(name)}['\"]?:"
    old = re.compile(rf"{key}\s*(\{{.*\}}|[^\s{{#]+)\s*(#.*)?$")
    at = next((i for i, ln in enumerate(block) if old.match(ln)), None)
    if at is None:
        if any(re.match(key, ln) for ln in block):
            return ""  # spread over several lines: not one to change by hand
        block = [*new, *block]
    else:
        block[at : at + 1] = new
    kept = lines[head : head + 1] if any(re.match(r" +[^\s#]", ln) for ln in block) else []
    return "\n".join([*lines[:head], *kept, *block, *lines[end:]]) + "\n"


def _means(text: str, data: dict[str, Any]) -> bool:
    try:
        return yaml.safe_load(text) == data
    except yaml.YAMLError:
        return False


# Several extensions can edit the same file through separate StationsFile
# instances. Serialize the entire read, validate, back up and write sequence.
_EDIT = threading.RLock()
_SAVES = itertools.count(1)


def _serialized(change):
    @wraps(change)
    def synchronized(*args, **kwargs):
        with _EDIT:
            return change(*args, **kwargs)

    return synchronized


class StationsFile:
    def __init__(self, path: Path, backup_dir: Path | None = None):
        self.path = Path(path)
        self.backup_dir = Path(backup_dir) if backup_dir else self.path.parent

    # -- reading ---------------------------------------------------------
    def raw(self) -> dict[str, Any]:
        try:
            data = yaml.safe_load(self.path.read_text()) or {}
        except FileNotFoundError:
            raise EditError(f"stations file not found: {self.path}") from None
        if not isinstance(data, dict):
            raise EditError("stations file must be a mapping")
        return data

    def writable(self) -> str | None:
        """None when the file can be changed, else the reason it cannot."""
        if not self.path.exists():
            return f"{self.path} does not exist"
        if not os.access(self.path, os.W_OK):
            return (
                f"{self.path} is read-only for this user. Allow it with: "
                f"sudo chgrp plugdev {self.path} && sudo chmod g+w {self.path}"
            )
        if not self.backup_dir.is_dir() or not os.access(self.backup_dir, os.W_OK):
            return f"backup folder {self.backup_dir} is missing or read-only"
        return None

    # -- changing --------------------------------------------------------
    def _check_policy(self, old: dict[str, Any], removing: bool) -> None:
        if cfg.edge_iq(old):
            raise EditError(f"Edit edge-iq stations only in {self.path}")
        if removing and any(key in old for key in POLICY_KEYS):
            raise EditError(f"Rename or delete stations with supervision settings in {self.path}")

    @_serialized
    def upsert(
        self,
        name: str,
        fields: dict[str, Any],
        rename_from: str | None = None,
        check: Callable[[cfg.Config, str], None] | None = None,
    ) -> Saved:
        """Add or change a station. check(config, name) may refuse it (raise
        ValueError) before anything is written, e.g. a decoder that cannot
        run on the radio the station names."""
        if not NAME_RE.match(name or ""):
            raise EditError(
                "station name: letters, digits, '-', '_' and '.', at most 40 characters"
            )
        if not isinstance(fields, dict):
            raise EditError("station must be a mapping of keys to values")
        if cfg.edge_iq(fields):
            raise EditError(f"Configure edge-iq only in {self.path}")
        refused = [k for k in REFUSED_KEYS if k in fields]
        if refused:
            raise EditError(
                f"{', '.join(refused)} cannot be changed from the dashboard; edit {self.path}"
            )
        data = self.raw()
        stations = dict(data.get("stations") or {})
        old_key = rename_from or name
        if rename_from and rename_from not in stations:
            raise EditError(f"unknown station {rename_from!r}")
        if name != old_key and name in stations:
            raise EditError(f"a station named {name!r} already exists")
        old = stations.get(old_key) or {}
        self._check_policy(old, removing=name != old_key)
        # Keys the editor does not show (args, say) survive an edit.
        kept = {k: v for k, v in old.items() if k in REFUSED_KEYS}
        clean = {k: v for k, v in fields.items() if v is not None and v != "" and v != []}
        if (
            old.get("command") == clean.get("command") == "multi"
            and "channels" in old
            and "channels" not in fields
            and "receivers" not in clean
        ):
            kept["channels"] = old["channels"]
        new_entry = {**clean, **kept}
        # Keep the station's place in the file.
        stations = {(name if k == old_key else k): v for k, v in stations.items()}
        stations[name] = new_entry
        data["stations"] = stations
        return self._save(data, (lambda conf: check(conf, name)) if check else None)

    @_serialized
    def delete(self, name: str) -> Saved:
        data = self.raw()
        stations = dict(data.get("stations") or {})
        if name not in stations:
            raise EditError(f"unknown station {name!r}")
        self._check_policy(stations[name], removing=True)
        del stations[name]
        data["stations"] = stations
        return self._save(data)

    @_serialized
    def set_location(
        self, lat: float, lon: float, alt: float | None = None, remote: str | None = None
    ) -> Saved:
        """Set the top-level `location:` (the antennas' position), or with
        remote, that edge node's `remotes: <name>: location:`. An altitude
        already in the file stays unless a new one is given."""
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            raise EditError("location: lat and lon must be numbers") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise EditError("location: lat must be -90..90 and lon -180..180")
        data = self.raw()
        holder: dict[str, Any] = data
        if remote is not None:
            remotes = data.get("remotes")
            if not isinstance(remotes, dict) or remote not in remotes:
                raise EditError(f"unknown remote {remote!r}")
            entry = remotes[remote]
            holder = {"host": entry} if isinstance(entry, str) else dict(entry or {})
            remotes[remote] = holder
        old = holder.get("location") if isinstance(holder.get("location"), dict) else {}
        loc: dict[str, Any] = {"lat": round(lat, 6), "lon": round(lon, 6)}
        if alt is not None:
            try:
                loc["alt"] = round(float(alt), 1)
            except (TypeError, ValueError):
                raise EditError("location: alt must be a number (metres)") from None
        elif "alt" in old:
            loc["alt"] = old["alt"]
        holder["location"] = loc
        return self._save(data)

    @_serialized
    def set_remote(self, name: str, entry: dict[str, Any] | None) -> Saved:
        """Add, change or (None) remove one box in `remotes:` (sdrbox fleet
        join / leave). The rest of the file, comments included, stays as
        written when that is possible."""
        data = self.raw()
        remotes = dict(data.get("remotes") or {})
        if entry is None and name not in remotes:
            raise EditError(f"unknown remote {name!r}")
        if entry is None:
            del remotes[name]
        else:
            remotes[name] = entry
        data["remotes"] = remotes
        if not remotes:
            del data["remotes"]
        return self._save(data, text=_with_remote(self.path.read_text(), name, entry))

    @_serialized
    def set_remote_messages(self, name: str, keep: bool) -> Saved:
        """Keep the messages of a paired box here, or not (fleetlog.py)."""
        entry = (self.raw().get("remotes") or {}).get(name)
        if not isinstance(entry, dict) or not entry.get("key_file"):
            raise EditError(f"{name!r} is not a paired box in {self.path}")
        entry = {k: v for k, v in entry.items() if k != "messages"}
        return self.set_remote(name, {**entry, "messages": True} if keep else entry)

    @_serialized
    def set_device_ppm(
        self, device: str, ppm: float, *, expected_spec: cfg.DeviceSpec | None = None
    ) -> Saved:
        """Set a device's clock correction (`ppm:`), e.g. from a GPS measurement.
        A radio on an external reference (`clock: external`) keeps 0."""
        try:
            ppm = float(ppm)
        except (TypeError, ValueError):
            raise EditError("ppm must be a number") from None
        data = self.raw()
        if expected_spec and self._validate(data).devices.get(device) != expected_spec:
            raise EditError("The radio settings changed. Reload and measure again.")
        devices = data.get("devices")
        if not isinstance(devices, dict) or device not in devices:
            raise EditError(f"unknown device {device!r}")
        entry = devices[device]
        if not isinstance(entry, dict):
            raise EditError(f"device {device!r} is not a mapping; edit {self.path}")
        if str(entry.get("clock", "internal")).lower() == "external":
            raise EditError(
                f"{device} expects an external reference (clock: external): "
                "its ppm stays 0; a GPS reading far from 0 means it is not locked"
            )
        entry = dict(entry)
        entry["ppm"] = round(ppm, 3)
        devices[device] = entry
        return self._save(data)

    @_serialized
    def set_clock(self, name: str, current: cfg.Config, clock: str) -> Saved:
        """Change only the expected reference, preserving any ppm correction."""
        data = self.raw()
        # This update deliberately skips full rediscovery. An unrelated
        # pending edit must be applied before we can update just one radio.
        if cfg.with_location(self._validate(data)) != current:
            raise EditError("The stations file changed. Reload and probe again.")
        devices = data["devices"]
        devices[name] = dict(devices[name], clock=clock)
        return self._save(data)

    def _validate(self, data: dict[str, Any]) -> cfg.Config:
        try:
            conf = cfg.parse(data)
        except cfg.ConfigError as exc:
            raise EditError(str(exc)) from None
        from .scheduler import ScheduleError, parse_schedules

        try:
            parse_schedules(conf)
        except ScheduleError as exc:
            raise EditError(f"schedules: {exc}") from None
        return conf

    def _save(
        self,
        data: dict[str, Any],
        check: Callable[[cfg.Config], None] | None = None,
        text: str | None = None,
    ) -> Saved:
        """`text` is the new file as a small change to the old one; it is used
        only when it means exactly `data`, else the file is written anew."""
        conf = self._validate(data)
        if check is not None:
            try:
                check(conf)
            except ValueError as exc:
                raise EditError(str(exc)) from None
        reason = self.writable()
        if reason:
            raise EditError(reason)
        if text is None or not _means(text, data):
            text = render(data)
        # Written text must load back to the same config.
        if cfg.parse(yaml.safe_load(text)) != conf:
            raise EditError("internal error: the rewritten file does not match the change")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = self.backup_dir / f"{self.path.name}.{stamp}.bak"
        shutil.copy2(self.path, backup)
        # Written in place, not replaced: the service user may be allowed to
        # write the file but not /etc/sdrbox itself. The text is complete
        # before the file is opened, so a failure leaves the backup to restore.
        with open(self.path, "w") as fh:
            fh.write(text)
        # The dashboard's position (sdrbox.location) still wins over `location:`.
        return Saved(replace(cfg.with_location(conf), edit_order=next(_SAVES)), backup)
