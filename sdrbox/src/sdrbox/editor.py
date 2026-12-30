"""Change stations in the stations file from the dashboard.

Every change is checked like `sdrbox check` (and against the schedules that
name stations) before anything is written. The old file is copied to a
timestamped backup first. Only the changed values are written anew, so the
comments and the layout of the file stay (yamledit.py); a file with YAML
anchors or the like is written out whole, and then only the backup has them.
A power cut in the middle of writing loses nothing: the new text is on the disk
before the file is touched, and `finish` writes it again at the next start.

Only `stations:` entries change (plus `location:` from the RF map and GPS
panels, a measured `ppm:`, a device clock expectation or a box of the fleet in
`remotes:`). Other devices and schedules
are written back as they were read. Only a shell user on the box can set
extra command-line arguments, resource limits, progress timeouts and the
fixed edge IQ streaming policy.
"""

from __future__ import annotations

import contextlib
import glob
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
from . import goodcopy
from .yamledit import flow, newline_of, revise

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
NAME_RULE = (
    "letters, digits, '-', '_' and '.', at most 40 characters, the first a letter or a digit"
)
POLICY_KEYS = ("limits", "stall_timeout")
REFUSED_KEYS = ("args", *POLICY_KEYS)


class EditError(ValueError):
    pass


@dataclass(frozen=True)
class Saved:
    config: cfg.Config
    backup: Path | None
    note: str | None = None  # for the person who made the change

    def answer(self) -> dict[str, Any]:
        """For the page that asked for the change."""
        return {"backup": str(self.backup) if self.backup else None, "note": self.note}


def render(data: dict[str, Any], by: str = "from the dashboard") -> str:
    """The whole file anew: devices and stations one per line, the rest as YAML."""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# sdrbox stations file, last changed {by} on {stamp}.",
        "# Check it with `sdrbox check`. The file before this change is in the backup",
        "# folder (comments are kept there, not here).",
        "",
    ]
    names = [*(data.get("devices") or {}), *(data.get("stations") or {})]
    width = max((len(str(n)) for n in names), default=0) + 1
    for section in ("devices", "stations"):
        entries = data.get(section) or {}
        lines.append(f"{section}:")
        lines += [f"  {(str(n) + ':').ljust(width)} {flow(v)}" for n, v in entries.items()]
        lines.append("")
    rest = {k: v for k, v in data.items() if k not in ("devices", "stations")}
    if rest:
        lines.append(yaml.safe_dump(rest, sort_keys=False, width=100).rstrip())
    return "\n".join(lines).rstrip() + "\n"


# Several extensions can edit the same file through separate StationsFile
# instances. Serialize the entire read, validate, back up and write sequence.
_EDIT = threading.RLock()
_SAVES = itertools.count(1)
MAX_LOOKED_AT = 50  # backups, for one that loads


def _serialized(change):
    @wraps(change)
    def synchronized(*args, **kwargs):
        with _EDIT:
            return change(*args, **kwargs)

    return synchronized


def _write(path: Path, text: str, newline: str | None) -> None:
    """In place, and on the disk when it returns."""
    with open(path, "w", newline=newline) as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())


def newest_backup(path: Path, *folders: Path) -> Path | None:
    """The newest copy of a stations file that loads and has radios or stations in it."""
    names = f"{glob.escape(path.name)}.*.bak"
    found = {b for folder in (path.parent, *folders) for b in folder.glob(names)}

    def when(backup: Path) -> str:
        # Its name says it: the copy has the time of the file it was made from.
        return re.sub(r"\D", "", backup.name[len(path.name) :]).ljust(20, "0")

    for backup in sorted(found, key=when, reverse=True)[:MAX_LOOKED_AT]:
        try:
            conf = cfg.parse(yaml.safe_load(backup.read_text()) or {})
        except (OSError, ValueError, RecursionError, yaml.YAMLError):
            continue
        if conf.devices or conf.stations:
            return backup
    return None


class StationsFile:
    def __init__(self, path: Path, backup_dir: Path | None = None):
        self.path = Path(path)
        self.backup_dir = Path(backup_dir) if backup_dir else self.path.parent
        self._text = ""  # of the file when raw() read it

    # -- reading ---------------------------------------------------------
    @_serialized
    def raw(self) -> dict[str, Any]:
        try:
            self._text = self.path.read_text()
        except FileNotFoundError:
            raise EditError(f"stations file not found: {self.path}") from None
        except (OSError, UnicodeDecodeError) as exc:
            raise EditError(f"cannot read {self.path}: {exc}") from None
        try:
            data = yaml.safe_load(self._text) or {}
        except (yaml.YAMLError, RecursionError) as exc:
            raise EditError(f"{self.path} is not valid YAML: {exc}") from None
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

    @property
    def pending(self) -> Path:
        """The complete new text, there only while the file is being written."""
        return self.backup_dir / f"{self.path.name}.new"

    @_serialized
    def finish(self) -> str | None:
        """Write a change again that a power cut interrupted. Says what it did, or None
        when there was nothing to do. A file that somebody changed since stays."""
        try:
            wanted = self.pending.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            return f"cannot read {self.pending}: {exc}"
        try:
            now = self.path.read_bytes()
            # Cut off, empty, or with zeros where the rest should be.
            if now != wanted and wanted.startswith(now.rstrip(b"\0")):
                self._validate(yaml.safe_load(wanted.decode()) or {})
                with open(self.path, "wb") as fh:
                    fh.write(wanted)
                    fh.flush()
                    os.fsync(fh.fileno())
                said = f"{self.path} was cut off while it was written. The change is complete now."
            else:
                said = None
            self.pending.unlink()
        except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:
            return f"{self.path} may be cut off, and {self.pending} could not replace it: {exc}"
        return said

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
        if not NAME_RE.fullmatch(name or ""):
            raise EditError(f"station name: {NAME_RULE}")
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
        join / leave)."""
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
        return self._save(data)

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
            parse_schedules(cfg.with_location(conf))
        except ScheduleError as exc:
            raise EditError(f"schedules: {exc}") from None
        return conf

    def _save(
        self,
        data: dict[str, Any],
        check: Callable[[cfg.Config], None] | None = None,
    ) -> Saved:
        """Write `data`: as a small change to the old text where that is possible."""
        conf = self._validate(data)
        if check is not None:
            try:
                check(conf)
            except ValueError as exc:
                raise EditError(str(exc)) from None
        reason = self.writable()
        if reason:
            raise EditError(reason)
        changed = revise(self._text, data)
        text = changed or render(data)
        # Written text must load back to the same config.
        if cfg.parse(yaml.safe_load(text)) != conf:
            raise EditError("internal error: the rewritten file does not match the change")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = self.backup_dir / f"{self.path.name}.{stamp}.bak"
        try:
            shutil.copy2(self.path, backup)
        except OSError as exc:
            with contextlib.suppress(OSError):
                backup.unlink(missing_ok=True)  # half of it
            raise EditError(f"cannot write to {self.backup_dir}: {exc}") from None
        newline = newline_of(self.path)
        # An editor, `sdrbox setup` or `fleet join` may have written it meanwhile.
        if self.path.read_text() != self._text:
            backup.unlink(missing_ok=True)
            raise EditError(f"{self.path} was changed by someone else just now; try again")
        # Written in place, not replaced: the service user may be allowed to
        # write the file but not /etc/sdrbox itself. The text is complete
        # before the file is opened; a disk that is full gets the old one back.
        try:
            self._announce(text, newline)
        except OSError as exc:
            raise EditError(f"cannot write to {self.backup_dir}: {exc}") from None
        try:
            _write(self.path, text, newline)
        except OSError as exc:
            with contextlib.suppress(OSError):
                self.path.write_bytes(backup.read_bytes())
            raise EditError(f"cannot write {self.path}: {exc}; it is also in {backup}") from None
        finally:
            with contextlib.suppress(OSError):
                self.pending.unlink(missing_ok=True)
        goodcopy.keep(self.path, self.backup_dir, text)
        # The dashboard's position (sdrbox.location) still wins over `location:`.
        conf = replace(cfg.with_location(conf), edit_order=next(_SAVES))
        lost = changed is None and re.search(r"(^|\s)#", self._text)
        note = (
            f"This layout of {self.path} cannot be changed in place, so the file was written "
            f"anew. Its comments are only in the backup now: {backup}"
        )
        return Saved(conf, backup, note if lost else None)

    def _announce(self, text: str, newline: str | None) -> None:
        """Put the new text beside the backups, for `finish`. Under its name only when all
        of it is there: a power cut before that leaves the old file and nothing to do."""
        part = self.pending.with_name(self.pending.name + ".part")
        with contextlib.suppress(FileNotFoundError):
            part.unlink()
        # The stations file can be private; the default mode of a new file may not be.
        os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            _write(part, text, newline)
            os.replace(part, self.pending)
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise
