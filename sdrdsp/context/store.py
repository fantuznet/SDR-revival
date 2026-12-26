"""Local cache of environment data: raw responses plus one JSON-lines record log.

    <dir>/raw/<source>.json     last response of each source, as received
    <dir>/records.jsonl         normalised records, de-duplicated, oldest first

The directory is $SDRDSP_CONTEXT, else /var/lib/sdrbox/context when that is
writable (the box), else ~/.cache/sdrdsp/context.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..boxpaths import native


def default_dir() -> Path:
    env = os.environ.get("SDRDSP_CONTEXT")
    if env:
        return Path(env)
    box = native("/var/lib/sdrbox")
    if box.is_dir() and os.access(box, os.W_OK):
        return box / "context"
    return Path.home() / ".cache" / "sdrdsp" / "context"


def _key(r: dict) -> tuple:
    return (
        r.get("kind"),
        r.get("t"),
        r.get("source"),
        r.get("lat"),
        r.get("lon"),
        r.get("station"),
    )


def latest_ionosonde(records) -> dict | None:
    """Pick the nearest station among readings at the most recent timestamp."""
    return max(
        (r for r in records if r["kind"] == "ionosonde"),
        key=lambda r: (r["t"], -r.get("distance_km", float("inf"))),
        default=None,
    )


class Store:
    def __init__(self, folder=None):
        self.dir = Path(folder) if folder else default_dir()

    @property
    def records_path(self) -> Path:
        return self.dir / "records.jsonl"

    def save_raw(self, source: str, data) -> Path:
        p = self.dir / "raw" / f"{source}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".part")
        tmp.write_text(json.dumps(data))
        tmp.replace(p)
        return p

    def raw(self, source: str):
        p = self.dir / "raw" / f"{source}.json"
        return json.loads(p.read_text()) if p.is_file() else None

    def records(self, kinds=None, since: str | None = None) -> list[dict]:
        if not self.records_path.is_file():
            return []
        out = []
        for line in self.records_path.read_text().splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if kinds and r.get("kind") not in kinds:
                continue
            if since and r.get("t", "") < since:
                continue
            out.append(r)
        return out

    def add(self, records: list[dict]) -> int:
        """Merge records in (newer value wins for the same key); returns how many were new."""
        have = {_key(r): r for r in self.records()}
        before = len(have)
        for r in records:
            have[_key(r)] = r
        rows = sorted(have.values(), key=lambda r: (r.get("t", ""), r.get("kind", "")))
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.records_path.with_suffix(".part")
        tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
        tmp.replace(self.records_path)
        return len(have) - before
