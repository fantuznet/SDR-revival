"""Licence texts of everything in the Windows bundle, and one list of it all.

    python -I licences.py STAGE CONDA_ENV decoders.json

Copies the licence files that each conda package brings (info/licenses in its package
folder) to STAGE\\licences\\NAME and writes STAGE\\THIRD-PARTY.txt: name, version, licence
and where the source is. build.ps1 has put the text of each decoder beside its program
already. Some packages under a GNU licence leave its text out: for those it is in texts\\
here, word for word as the GNU project publishes it. Ends with an error when a decoder has no text, or a package under the GPL, LGPL
or AGPL has none."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

TEXTS = Path(__file__).resolve().parent / "texts"
# What conda-forge calls the licence of a package that brings no text of it.
OURS = {
    "GPL-3.0-only WITH GCC-exception-3.1": ("GPL-3.0.txt", "GCC-exception-3.1.txt"),
    "LGPL 3": ("LGPL-3.0.txt", "GPL-3.0.txt"),  # the first adds to the second
}

HEAD = """Programs and libraries that come with SDR box for Windows
=========================================================

SDR box itself: LICENSE.txt, https://github.com/fantuznet/sdr-revival

They are unchanged copies of what their projects or conda-forge publish. The texts
of their licences are in the folders named here.

"""
CONDA = """
From conda-forge, in python\\
----------------------------
Recipe and source address of a package: https://github.com/conda-forge/NAME-feedstock
(NAME as below, sometimes the name of the whole project). The exact files are in
python\\conda-explicit.txt.

"""


class Missing(Exception):
    pass


def decoders(stage: Path, pins: Path) -> list[str]:
    lines = ["Decoders, in bin\\decoders\\", "--------------------------"]
    for d in json.loads(pins.read_text(encoding="utf-8"))["decoders"]:
        text = stage / "bin" / "decoders" / d["name"] / "LICENSE.txt"
        if not text.is_file() or text.stat().st_size < 500:
            raise Missing(f"{d['name']}: no licence text in {text}")
        lines += [f"{d['name']} {d['version']}  ({d['licence']})",
                  f"  text:   bin\\decoders\\{d['name']}\\LICENSE.txt",
                  f"  source: {d['source']}"]  # fmt: skip
    return lines


def copyleft(licence: str) -> bool:
    return "GPL" in licence.upper()


def packages(stage: Path, env: Path) -> list[str]:
    lines, missing = [], []
    for meta in sorted((env / "conda-meta").glob("*.json"), key=lambda p: p.name.lower()):
        raw = json.loads(meta.read_text(encoding="utf-8"))
        name, licence = raw["name"], str(raw.get("license") or "not said")
        folder = Path(raw.get("extracted_package_dir") or "-") / "info" / "licenses"
        found = folder.is_dir() and any(p.is_file() for p in folder.rglob("*"))
        if found:
            shutil.copytree(folder, stage / "licences" / name, dirs_exist_ok=True)
        elif licence in OURS and raw.get("files"):
            found = True
            (stage / "licences" / name).mkdir(parents=True, exist_ok=True)
            for text in OURS[licence]:
                shutil.copy(TEXTS / text, stage / "licences" / name / text)
        elif copyleft(licence) and raw.get("files"):  # a package without files is only a name
            missing.append(f"{name} ({licence})")
        lines.append(f"{name} {raw['version']}  ({licence})"
                     + (f"  licences\\{name}\\" if found else ""))  # fmt: skip
    if not lines:
        raise Missing(f"no packages in {env}")
    if missing:
        raise Missing("no licence text in: " + ", ".join(missing))
    return lines


def main(argv: list[str]) -> int:
    stage, env, pins = map(Path, argv)
    try:
        ours = decoders(stage, pins)
        theirs = packages(stage, env)
    except Missing as exc:
        print(f"error: {exc}")
        return 1
    text = HEAD + "\n".join(ours) + "\n" + CONDA + "\n".join(theirs) + "\n"
    (stage / "THIRD-PARTY.txt").write_text(text, encoding="utf-8", newline="\r\n")
    print(
        f"    {len(theirs)} packages, {sum('licences' in t for t in theirs)} with a text of their licence"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
