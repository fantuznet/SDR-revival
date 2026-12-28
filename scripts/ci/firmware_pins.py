#!/usr/bin/env python3
"""Check the firmware pins of `sdrbox firmware` against the vendors' releases.

For every entry in sdrbox.firmware.PINS: download the release asset, check
its size and SHA-256 (and GitHub's own digest when it has one), and check
that `sdrbox firmware` finds exactly one image to flash in it. Then list each
target's latest stable release and say whether it is pinned yet.

bladeRF images come from Nuand's own pages (not GitHub releases): every
file of each target's newest version is downloaded and compared with the
SHA-256 Nuand publishes (copied into sdrbox.firmware_bladerf), older
versions are spot-checked with their x40 file, and the pages are read for a
version newer than the catalogue.

An empty pin prints the measured SHA-256 as a warning (to copy into PINS)
instead of failing. Run weekly by .github/workflows/firmware-pins.yml, or by
hand:

    python3 scripts/ci/firmware_pins.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdrbox" / "src"))

from sdrbox import firmware as fw
from sdrbox import firmware_bladerf as blade

NUAND_PAGES = {
    "bladerf-fx3": "https://www.nuand.com/fx3_images/",
    "bladerf-hosted": "https://www.nuand.com/fpga_images/",
}


def check_bladerf() -> int:
    failures = 0
    for target in blade.TARGETS.values():
        for i, version in enumerate(target.versions):
            keys = (
                list(version.files) if i == 0 else [k for k in version.files if k in ("x40", "fx3")]
            )
            for key in keys:
                size = "x40" if key == "fx3" else key
                length, pin = version.files[key]
                url = blade.url_of(version, size)
                try:
                    data = fw.fetch(url)
                except Exception as exc:
                    print(f"::error::{url}: {exc}")
                    failures += 1
                    continue
                got = fw.sha256(data)
                print(f"{target.name} {version.tag} {key}: {len(data)} bytes sha256 {got}")
                if got != pin or (length and len(data) != length):
                    print(f"::error::{url}: pinned {pin} ({length or '?'} B), got {got}")
                    failures += 1
    for name, page in NUAND_PAGES.items():
        try:
            text = fw.fetch(page).decode("utf-8", "replace")
        except Exception as exc:
            print(f"::warning::{page}: {exc}")
            continue
        found = re.findall(r"\d{4}-\d{2}-\d{2}\s*-\s*(?:fpga_)?(v\d+\.\d+\.\d+)", text)
        newest = max(found, key=fw.version_key, default="")
        known = blade.TARGETS[name].versions[0].tag
        print(f"{name}: Nuand's newest {newest or '?'}, catalogue {known}")
        if newest and fw.version_key(newest) > fw.version_key(known):
            print(f"::warning::{name} {newest} is out on {page} and not in sdrbox's catalogue")
    return failures


def check_images(target: fw.Target, asset: str, data: bytes) -> int:
    """Every board image (and DFU image) sdrbox would pick is found, exactly once."""
    failures = 0
    jobs = [(f"image {b}", fw.patterns_for(target, b)) for b in target.images]
    jobs += [(f"dfu {b}", fw.patterns_for(target, b, dfu=True)) for b in target.dfu]
    for label, patterns in jobs:
        try:
            member, blob = fw.extract(data, asset, patterns)
            print(f"  {label}: {member} ({len(blob)} bytes, sha256 {fw.sha256(blob)})")
        except fw.FirmwareError as exc:
            print(f"::error::{label}: {exc}")
            failures += 1
    return failures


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
        failures += check_images(target, asset, data)
        if target.family == "airspy" and tag == fw.firmware_airspy.STOCK_TAG:
            _, payload = fw.extract(data, asset, fw.patterns_for(target, "one"))
            if fw.sha256(payload) != fw.firmware_airspy.STOCK_DIGEST:
                print("::error::The Airspy ROM-to-RAM image differs from its local update pin")
                failures += 1
    pinned = {(r, t) for r, t, _ in fw.PINS}
    for target in fw.TARGETS.values():
        try:
            found = fw.releases(target, 5)
        except Exception as exc:  # an archived repository may have none
            print(f"::warning::{target.name}: releases unknown: {exc}")
            continue
        print(f"{target.name}: {len(found)} recent release(s) in channel {target.channel}")
        for r in found:
            if isinstance(r, str):
                print(f"  - {r}")
                continue
            print(f"  {r.tag} {r.asset} {r.size} B digest {r.digest or 'none'}")
        latest = next((r for r in found if not isinstance(r, str)), None)
        if latest is None:
            continue
        if target.channel == "nightly":
            # Daily builds are never pinned; check the newest still unpacks.
            data = fw.fetch(latest.url)
            try:
                fw.verify(latest, data)
            except fw.FirmwareError as exc:
                print(f"::error::{exc}")
                failures += 1
            failures += check_images(target, latest.asset, data)
        else:
            if (target.repo, latest.tag) not in pinned:
                print(f"::warning::{target.name} {latest.tag} is out and not pinned in sdrbox")
            # Older releases may be laid out differently: the previous one
            # must still give a HackRF One / Airspy image.
            older = [r for r in found[1:] if not isinstance(r, str)][:1]
            for r in older:
                data = fw.fetch(r.url)
                try:
                    member, blob = fw.extract(data, r.asset, fw.patterns_for(target, "one"))
                    print(f"  {r.tag} image one: {member} ({len(blob)} bytes)")
                except fw.FirmwareError as exc:
                    print(f"::error::{r.tag}: {exc}")
                    failures += 1
    failures += check_bladerf()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
