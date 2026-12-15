#!/usr/bin/env python3
"""Check the firmware pins of `sdrbox firmware` against the vendors' releases.

For every entry in sdrbox.firmware.PINS: download the release asset, check
its size and SHA-256 (and GitHub's own digest when it has one), and check
that `sdrbox firmware` finds exactly one image to flash in it. Then list each
target's latest stable release and say whether it is pinned yet.

An empty pin prints the measured SHA-256 as a warning (to copy into PINS)
instead of failing. Run weekly by .github/workflows/firmware-pins.yml, or by
hand:

    python3 scripts/ci/firmware_pins.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdrbox" / "src"))

from sdrbox import firmware as fw


def main() -> int:
    failures = 0
    for (repo, tag, asset), (size, digest) in fw.PINS.items():
        target = next(t for t in fw.TARGETS.values() if t.repo == repo)
        rel = fw.release(target, tag)
        if rel.asset != asset:
            print(f"::error::{repo} {tag}: asset is {rel.asset}, pin says {asset}")
            failures += 1
            continue
        data = fw.fetch(rel.url)
        got = fw.sha256(data)
        print(f"{repo} {tag} {asset}: {len(data)} bytes sha256 {got}")
        if len(data) != size:
            print(f"::error::{asset}: {len(data)} bytes, pin says {size}")
            failures += 1
        if rel.digest and rel.digest != got:
            print(f"::error::{asset}: GitHub digest {rel.digest} differs from the download")
            failures += 1
        if not digest:
            print(f"::warning::{asset}: no pin yet; measured sha256 {got}")
        elif digest != got:
            print(f"::error::{asset}: pinned {digest}, downloaded {got}")
            failures += 1
        for label, pattern in (("image", target.member), ("dfu", target.dfu_member)):
            if pattern is None:
                continue
            try:
                member, blob = fw.extract(data, asset, pattern, target.exclude)
                print(f"  {label}: {member} ({len(blob)} bytes, sha256 {fw.sha256(blob)})")
            except fw.FirmwareError as exc:
                print(f"::error::{exc}")
                failures += 1
    pinned = {(r, t) for r, t, _ in fw.PINS}
    for target in fw.TARGETS.values():
        latest = fw.release(target)
        mark = "pinned" if (target.repo, latest.tag) in pinned else "NOT pinned"
        print(f"latest {target.name}: {latest.tag} {latest.asset} ({mark})")
        if mark != "pinned":
            print(f"::warning::{target.name} {latest.tag} is out and not pinned in sdrbox")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
