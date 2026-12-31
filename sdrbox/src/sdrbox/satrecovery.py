"""Carry scheduled satellite recordings across a restart, even after set.

Every real recording run gets a random prefix. The satellite name alone is
never evidence that a recording belongs to the scheduler. The worker checks
only tickets left by a previous service instance, outside the scheduler lock.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path

from . import fileio, satpass, satpictures, satsignals

log = logging.getLogger(__name__)
MAX_TICKETS = 32
MAX_BYTES = 8192
TOKEN = re.compile(r"p[0-9a-f]{24}")


def _directory(data: Path) -> Path:
    root = data / satpictures.FOLDER
    folder = root / ".pending"
    if fileio.is_link_or_junction(root) or fileio.is_link_or_junction(folder):
        raise ValueError("refusing a linked satellite directory")
    return folder


def _tickets(folder: Path) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return [e.name for e in islice(entries, MAX_TICKETS)]
    except FileNotFoundError:
        return []


class Pending:
    def __init__(self, data: Path, manager):
        self.data = data
        self.manager = manager
        # Snapshot before any scheduler thread starts. A new run owns a new
        # token even if the next controller resumes the very same pass.
        self.previous = []
        try:
            self.previous = [k for k in _tickets(_directory(data)) if TOKEN.fullmatch(k)]
        except (ValueError, OSError) as exc:
            log.warning("cannot check unfinished satellite passes: %s", exc)

    def started(self, run):
        """The recorder started. Save only run identity and the original orbit."""
        token = run.label.partition("_")[0]
        if not TOKEN.fullmatch(token):
            return
        scheduler = self.manager.scheduler
        schedule = scheduler.by_name[run.schedule]
        doc = {
            "schedule": run.schedule,
            "station": run.station,
            "satellite": run.satellite,
            "manual": run.manual,
            "device": run.device,
            "start": run.start.isoformat(),
            "end": run.end.isoformat(),
            "northbound": run.northbound,
            "max_elevation": run.max_elevation,
        }
        if schedule.tune:
            from sgp4.exporter import export_omm

            orbit = scheduler._orbits[run.satellite]
            doc["orbit"] = export_omm(orbit.satrec, run.satellite)
        payload = json.dumps(doc, allow_nan=False).encode()
        folder = _directory(self.data)
        if len(payload) > MAX_BYTES or len(_tickets(folder)) >= MAX_TICKETS:
            log.warning("satellite restart notes full; keep %s for manual decoding", run.label)
            return
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # No partially written marker becomes a recovery request.
        tmp = folder / (token + ".tmp")
        stream = tmp.open("xb")
        try:
            with stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            fileio.replace(tmp, folder / token)
        finally:
            tmp.unlink(missing_ok=True)

    def forget(self, label):
        token = label.partition("_")[0]
        if TOKEN.fullmatch(token):
            try:
                (_directory(self.data) / token).unlink(missing_ok=True)
            except (OSError, ValueError) as exc:
                log.warning("could not retire %s: %s", token, exc)

    def resume(self, token):
        """Take decoder settings from the enabled schedule, never from a marker."""
        from .scheduler import Run

        path = _directory(self.data) / token
        doc = json.loads(fileio.read_shared_rooted(self.data, path, MAX_BYTES).data)
        scheduler = getattr(self.manager, "scheduler", None)
        if scheduler is None:
            return None
        s = scheduler.by_name.get(doc["schedule"])
        sat = doc["satellite"]
        if (
            not s
            or not s.enabled
            or s.station != doc["station"]
            or sat not in s.satellites
            or s.tune != ("orbit" in doc)
            or s.decode is False
        ):
            return None
        start, end = (datetime.fromisoformat(doc[k]) for k in ("start", "end"))
        if (
            not start.tzinfo
            or not end.tzinfo
            or not timedelta(0) < end - start <= timedelta(days=1)
        ):
            raise ValueError("invalid satellite pass times")
        run = Run(
            s.name,
            s.station,
            s.device if doc.get("device") == s.device else "",
            start,
            end,
            satellite=sat,
            # Older tickets still decode but cannot establish automatic origin.
            manual=doc.get("manual") is not False,
            northbound=doc["northbound"],
            max_elevation=doc["max_elevation"],
        )
        run.label = f"{token}_{run.file_label()}"
        if s.tune:
            orbit = satpass.Orbit.from_omm(doc["orbit"])
            how = satsignals.job(scheduler, s, run, orbit=orbit)
        else:
            freq = satpictures.station_freq(self.manager, run)
            how = satpictures.parse(s.decode, sat, freq, start)
        return (run, how) if how else None


def eligible_seconds(data: Path, meta: Path, run) -> float | None:
    """Duration of a recoverable recording. Refuse links, copies and short starts."""
    try:
        raw = fileio.read_shared_rooted(data, meta, 1 << 20)
        fields = json.loads(raw.data)["global"]
        size = satsignals.BYTES[fields["core:datatype"]]
        rate = float(fields["core:sample_rate"])
        info = meta.with_suffix(".sigmf-data").lstat()
        if (
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and 0 < rate <= 1e9
            and info.st_size >= satpictures.PART_S * size * rate
            and fields.get("core:description", "").split(" ", 1)[0] == run.label
        ):
            return info.st_size / (size * rate)
    except PermissionError:
        raise  # still busy, leave the ticket for the next startup
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        pass
    return None
