"""Explain scheduled satellite observations without predicting or retrying passes.

Only a terminal scheduler/worker decision or a recording note is evidence.
A quiet recording cannot tell us whether the satellite transmitted.
"""

from __future__ import annotations

import threading
from collections import deque
from datetime import UTC
from itertools import islice

LIMIT = 40
MAX_NOTES = 100
MAX_NAME = 64
MAX_SECONDS = 86400

# These decisions never created a pass.json. Do not echo the scheduler log,
# which can include arbitrary program output or the text of a private booking.
ACTIONS = {
    "skipped": "Check overlapping jobs, priorities and bookings in the radio plan.",
    "start_failed": "Check the device and the start error in the schedule log.",
    "no_recording": "Check recorder logs and free space. No matching recording was found.",
    "record_only": "Check the recording directly. Automatic decoding was disabled.",
    "no_decoder": "Check the schedule's decoder settings and satellite catalogue.",
    "queue_full": "The decoder queue filled up. Check saved recordings before retrying.",
    "not_recovered": "Check the interrupted recording's duration and metadata before manual decoding.",
    "blocked": "Check the existing pass directory. Recovery will retry on restart.",
}


def _name(text):
    return text[:MAX_NAME] if isinstance(text, str) else ""


def _seconds(value):
    if type(value) in (int, float) and 0 <= value <= MAX_SECONDS:
        return round(value, 1)
    return None


def _overflows(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def capture(run, recovered_s=None):
    """Small immutable facts kept beside the original recording's decoder note."""
    if getattr(run, "manual", False) or not getattr(run, "satellite", None):
        return None
    return {
        "start": run.start.astimezone(UTC).isoformat(timespec="seconds"),
        "planned_s": _seconds((run.end - run.start).total_seconds()),
        "receiver": _name(getattr(run, "device", "")),
        "recovered": recovered_s is not None,
        "recovered_s": _seconds(recovered_s),
        "run_overflows": _overflows(getattr(run, "run_overflows", None))
        if recovered_s is None and getattr(run, "began", None) is not None
        else None,
        "run_failed": getattr(run, "status", "") == "failed"
        and getattr(run, "began", None) is not None,
    }


def _outcome(note):
    """A new attempt may still have fields from the previous decode. State wins."""
    state = note.get("state")
    if state in ("waiting", "reducing", "decoding"):
        return "unknown", "Wait for the decoder to finish."
    if state == "failed":
        return "unknown", "Check the decoder error and the recording before trying again."
    if state == "done":
        return "evidence", "Open the decoded result below."
    if note.get("kind") != "signals":
        if type(note.get("frames")) is int and note["frames"] > 0:
            return "evidence", "Frames but no picture. Check the SatDump pipeline and log."
        return "unknown", "No picture. Check the LRPT channel, timing and SatDump log."
    evidence = "evidence" if note.get("heard") is True else "unknown"
    if note.get("heard") is False:
        evidence = "not_detected"
    if note.get("needs_gr") or note.get("usp_missing"):
        return evidence, "Check gr-satellites availability before decoding telemetry again."
    if evidence == "evidence":
        return evidence, "Inspect the Doppler track and check the modulation and baud rate."
    return evidence, "Check the downlink, antenna pointing and orbital elements."


def _recording(note):
    data = note.get("capture")
    if not isinstance(data, dict) or not _name(data.get("start")) or not note.get("schedule"):
        return None
    state = note.get("state")
    if state not in ("waiting", "reducing", "decoding", "failed", "done", "empty"):
        return None
    signal, action = _outcome(note)
    # Recovered duration comes from the actual file size, even if decoding
    # failed. Other durations need a completed decode, never a stale result.
    seconds = _seconds(data.get("recovered_s"))
    if seconds is None and state in ("done", "empty"):
        seconds = _seconds(note.get("seconds"))
    return {
        "start": _name(data.get("start")),
        "satellite": _name(note.get("satellite")),
        "schedule": _name(note.get("schedule")),
        "receiver": _name(data.get("receiver")),
        "planned_s": _seconds(data.get("planned_s")),
        "seconds": seconds,
        "pass_id": note["id"],
        "capture": "recovered" if data.get("recovered") else "recorded",
        "run_failed": data.get("run_failed") is True,
        "run_overflows": None if data.get("recovered") else _overflows(data.get("run_overflows")),
        "signal": signal,
        "decoder": state,
        "next": action,
    }


class History:
    """Only decisions without a pass note need separate, in-memory storage."""

    def __init__(self):
        self._lock = threading.Lock()
        self._events = deque(maxlen=LIMIT)
        self.changed = 0

    def record(self, run, decision):
        data = capture(run)
        if not data:
            return
        row = {
            "start": data["start"],
            "schedule": _name(run.schedule),
            "satellite": _name(run.satellite),
            "receiver": data["receiver"],
            "planned_s": data["planned_s"],
            "run_failed": data["run_failed"],
            "run_overflows": data["run_overflows"],
            "capture": decision,
            "signal": "unknown",
            "decoder": "not_run",
            "next": ACTIONS[decision],
        }
        rule = getattr(run, "rule", None)
        if decision == "skipped" and rule in ("booked", "running", "picked", "priority", "first"):
            row["rule"] = rule
        with self._lock:
            self._events.appendleft(row)
            self.changed += 1

    def unstarted(self, run):
        self.record(run, "skipped" if run.status == "skipped" else "start_failed")

    def recent(self, notes):
        with self._lock:
            rows = list(self._events)
        rows.extend(row for note in islice(notes, MAX_NOTES) if (row := _recording(note)))
        return sorted(rows, key=lambda r: r["start"], reverse=True)[:LIMIT]
