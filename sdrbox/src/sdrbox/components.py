"""The optional pieces of the SDR box, on every platform: `sdrbox extras`.

One table (components.txt, next to this file) says what the box offers
(decoders, ADS-B, AIS/ACARS, the sdrdsp toolkit, desktop apps, GPU, kiosk,
OpenWebRX+), which programs (or, for OpenWebRX+, which container) prove each
is installed, how to add it, and
which platform installs it by default: the PC install, the live USB images
(and systems installed from them) and the Raspberry Pi SD images. The
installers and image builds read the same table (scripts/components.sh), so
the platforms cannot drift apart, and CI checks every built image against
it (`sdrbox extras check`).

    sdrbox extras                 what this box has, and what it could add
    sudo sdrbox extras install ID add one (runs scripts/components.sh)
    sdrbox extras check           exit 1 if a default piece of this platform is missing

The dashboard menus use it too: a feature whose programs are missing stays
in the list with "not installed on this box" and the command that adds it,
so every radio shows everything it could do.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import decoderpins
from .processio import run_control

TABLE = Path(__file__).with_name("components.txt")
PLATFORMS = ("pc", "live", "pi", "win")
LEVELS = ("base", "opt", "no")
PLATFORM_FILE = Path("/etc/sdr-box-platform")  # written by the live and Pi image builds
SOURCE_DIRS = (Path("/opt/sdr-box/src"),)  # where the images keep the repository


@dataclass(frozen=True)
class Component:
    id: str
    levels: dict[str, str]  # platform -> base / opt / no
    proves: tuple[str, ...]
    install: str
    label: str

    def level(self, platform: str) -> str:
        return self.levels.get(platform, "opt")


def parse(text: str) -> list[Component]:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("|")]
        if len(cols) != 8:
            raise ValueError(f"components.txt line {n}: {len(cols)} columns, want 8")
        cid, pc, live, pi, win, proves, install, label = cols
        levels = dict(zip(PLATFORMS, (pc, live, pi, win), strict=True))
        bad = [v for v in levels.values() if v not in LEVELS]
        if bad:
            raise ValueError(f"components.txt line {n}: level {bad[0]!r} is not one of {LEVELS}")
        if not (proves and install and label):
            raise ValueError(f"components.txt line {n}: empty column")
        out.append(Component(cid, levels, tuple(p for p in proves.split(",") if p), install, label))
    ids = [c.id for c in out]
    if len(set(ids)) != len(ids):
        raise ValueError("components.txt: duplicate id")
    return out


def load(path: Path | None = None) -> list[Component]:
    return parse((path or TABLE).read_text(encoding="utf-8"))


def by_id(cid: str, table: list[Component] | None = None) -> Component:
    for c in table or load():
        if c.id == cid:
            return c
    raise KeyError(cid)


def detect_platform() -> str:
    """pc, live, pi or win: SDRBOX_PLATFORM, Windows, the marker the images
    write, else the board."""
    env = os.environ.get("SDRBOX_PLATFORM", "").strip().lower()
    if env in PLATFORMS:
        return env
    if _windows():
        return "win"
    try:
        marker = PLATFORM_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        marker = ""
    if marker in PLATFORMS:
        return marker
    try:
        from .board import detect

        if detect().edge:
            return "pi"
    except Exception:  # a board probe never stops the listing
        pass
    return "pc"


def _windows() -> bool:
    return os.name == "nt"


def _py_module(name: str) -> bool:
    """Whether the distro's python3 (the one sdrdsp runs with) imports `name`."""
    from .sdrdsp_jobs import default_python

    try:
        r = run_control(
            [default_python(), "-c", f"import {name}"],
            status_only=True,
            timeout=20,
            cwd="/",  # not the repository, whose gnuradio/ folder would import
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _docker_container(name: str) -> bool:
    """Whether a Docker container `name` exists (running or not). False where
    Docker is missing or this user may not ask it (sdrbox's user `sdr`)."""
    docker = shutil.which("docker")
    if not docker:
        return False
    try:
        r = run_control([docker, "ps", "-aq", "--filter", f"name=^{name}$"], timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def _sdrdsp_checkout() -> bool:
    """sdrbox also runs sdrdsp from a repository checkout (no /usr/bin/sdrdsp),
    which works only where GNU Radio is installed."""
    from .sdrdsp_jobs import default_repo_dir

    return (default_repo_dir() / "sdrdsp" / "__main__.py").is_file() and _py_module("gnuradio.gr")


LIB_DIRS = (Path("/usr/lib"), Path("/usr/local/lib"))


def _soapy_module(name: str) -> bool:
    """A SoapySDR driver: from the distribution, or built here (/usr/local)."""
    module = f"SoapySDR/modules*/lib{name}Support.so"
    return any(any(d.glob(module)) or any(d.glob(f"*/{module}")) for d in LIB_DIRS)


def _have(prog: str, which: Callable[[str], str | None]) -> bool:
    if which is not shutil.which:  # tests: the fake decides for every kind of proof
        return bool(which(prog))
    if prog.startswith("py:"):
        return _py_module(prog[3:])
    if prog.startswith("soapy:"):
        return _soapy_module(prog[6:])
    if prog.startswith("docker:"):
        return _docker_container(prog[7:])
    if prog.startswith("/"):
        return os.access(prog, os.X_OK)
    return bool(which(prog)) or (prog == "sdrdsp" and _sdrdsp_checkout())


# On Windows another program does the work of `adsb` (commands._sdrdsp_adsb), and
# the modules of SoapySDR lie elsewhere: they come together with the radio's tools.
WINDOWS_PROVES = {"adsb": ("sdrdsp",), "airspy-hf": ("airspyhf_info",)}


def state(c: Component, which: Callable[[str], str | None] = shutil.which) -> tuple[str, list]:
    """("installed" | "partial" | "missing", the programs not found)."""
    proves = WINDOWS_PROVES.get(c.id, c.proves) if _windows() else c.proves
    missing = [p for p in proves if not _have(p, which)]
    if not missing:
        return "installed", []
    if proves[0] in missing:
        return "missing", missing
    return "partial", missing


_CACHE: dict[str, tuple[float, bool]] = {}
CACHE_SECONDS = 60.0


def installed(cid: str, which: Callable[[str], str | None] = shutil.which) -> bool:
    """Whether the component is there (cached a minute: the dashboard asks often)."""
    now = time.monotonic()
    hit = _CACHE.get(cid)
    if which is shutil.which and hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        ok = state(by_id(cid), which)[0] != "missing"
    except KeyError:
        ok = True
    if which is shutil.which:
        _CACHE[cid] = (now, ok)
    return ok


def program(name: str, which: Callable[[str], str | None] = shutil.which) -> bool:
    """Whether one program is on PATH (cached a minute like installed())."""
    key = "prog:" + name
    now = time.monotonic()
    hit = _CACHE.get(key)
    if which is shutil.which and hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    ok = _have(name, which)
    if which is shutil.which:
        _CACHE[key] = (now, ok)
    return ok


def source_dir() -> Path | None:
    """The repository folder whose scripts install the components."""
    from .sdrdsp_jobs import REPO_DIR

    env = os.environ.get("SDRBOX_SRC")
    for d in ([Path(env)] if env else []) + list(SOURCE_DIRS) + [REPO_DIR]:
        if (d / "scripts" / "components.sh").is_file():
            return d
    return None


def add_hint(cid: str) -> str:
    return f"sudo sdrbox extras install {cid}"


def rows(platform: str, which=shutil.which) -> list[dict]:
    out = []
    updates = decoderpins.outdated()
    for c in load():
        st, missing = state(c, which)
        out.append(
            {
                "id": c.id,
                "label": c.label,
                "default": c.level(platform),
                "state": st,
                "missing": missing,
                "install": c.install,
                # decoders built from source that are older than this release wants
                "updates": [str(u) for u in updates if u.component == c.id],
            }
        )
    return out


def problems(platform: str, which=shutil.which, skip: tuple[str, ...] = ()) -> list[str]:
    """Default pieces of this platform that are not installed."""
    return [
        f"{r['id']}: {r['label']} (missing {', '.join(r['missing'])})"
        for r in rows(platform, which)
        if r["default"] == "base" and r["state"] == "missing" and r["id"] not in skip
    ]


# --- command line -----------------------------------------------------------


def cmd_list(args, out) -> int:
    platform = args.platform or detect_platform()
    rs = rows(platform)
    if args.json:
        out.write(json.dumps({"platform": platform, "components": rs}, indent=2) + "\n")
        return 0
    mark = {"installed": "yes", "partial": "partly", "missing": "no"}
    out.write(f"Platform: {platform}  (installed / default here / what it gives you)\n\n")
    for r in rs:
        word = "update" if r["updates"] else mark[r["state"]]
        out.write(f"  {r['id']:<14} {word:<7} {r['default']:<5} {r['label']}\n")
        for update in r["updates"]:
            out.write(f"  {'':<14} {update}\n")
        if r["state"] == "partial" and r["default"] != "no":
            out.write(f"  {'':<14} not found: {', '.join(r['missing'])}\n")
    old = [r["id"] for r in rs if r["updates"]]
    if old:
        out.write(f"\nBuild the newer version with: {add_hint(' '.join(old))}\n")
    todo = [r for r in rs if r["state"] == "missing" and r["default"] != "no"]
    if todo:
        out.write(
            "\nAdd one with: sudo sdrbox extras install <id>   (e.g. " + todo[0]["id"] + ")\n"
        )
    return 0


def cmd_check(args, out) -> int:
    platform = args.platform or detect_platform()
    skip = tuple(x for x in ",".join(args.skip or []).split(",") if x)
    bad = problems(platform, skip=skip)
    for b in bad:
        out.write(f"MISSING {b}\n")
    if not bad:
        out.write(f"OK: every default component of the {platform} platform is installed\n")
    return 1 if bad else 0


def cmd_install(args, out) -> int:
    if _windows():
        out.write(
            "On Windows nothing is added after the installation: `sdrbox extras` lists what\n"
            "is there, the rest does not run on Windows (docs/windows.md).\n"
        )
        return 1
    table = load()
    known = {c.id for c in table}
    unknown = [i for i in args.ids if i not in known]
    if unknown:
        out.write(f"unknown component(s): {', '.join(unknown)}; see: sdrbox extras\n")
        return 2
    src = source_dir()
    if src is None:
        out.write(
            "The installer scripts are not on this box. Get them with:\n"
            "  git clone https://github.com/fantuznet/sdr-revival && cd sdr-revival\n"
            f"  sudo scripts/components.sh install {' '.join(args.ids)}\n"
        )
        return 1
    argv = ["bash", str(src / "scripts" / "components.sh"), "install", *args.ids]
    if args.dry_run:
        argv.insert(3, "--dry-run")
    out.write("+ " + " ".join(argv) + "\n")
    out.flush()
    return subprocess.call(argv, cwd=src)


def add_commands(sub) -> None:
    ex = sub.add_parser(
        "extras",
        help="what this box can add: decoders, ADS-B, AIS/ACARS, sdrdsp, desktop apps, kiosk",
        description=__doc__.split("\n\n")[0],
    )
    ex.add_argument("--platform", choices=PLATFORMS, help="judge as this platform")
    ex.add_argument("--json", action="store_true")
    ex.set_defaults(func=cmd_list)
    esub = ex.add_subparsers(dest="extras_command")
    ls = esub.add_parser("list", help="installed, default and missing components")
    ls.add_argument("--platform", choices=PLATFORMS, default=argparse.SUPPRESS)
    ls.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    ls.set_defaults(func=cmd_list)
    ck = esub.add_parser("check", help="exit 1 if a default component of this platform is missing")
    ck.add_argument("--platform", choices=PLATFORMS, default=argparse.SUPPRESS)
    ck.add_argument(
        "--skip", action="append", metavar="ID,ID", help="leave these out (an image without them)"
    )
    ck.set_defaults(func=cmd_check)
    ins = esub.add_parser("install", help="add components (needs root)")
    ins.add_argument("ids", nargs="+", metavar="ID")
    ins.add_argument("--dry-run", action="store_true", help="show what would run")
    ins.set_defaults(func=cmd_install)


def platform_matrix() -> list[list[str]]:
    """Component x platform, for docs/platforms.md (tools/make_platform_matrix.py)."""
    words = {"base": "default", "opt": "add", "no": "-"}
    rows = [["Component", "What it gives you", "PC", "Live USB", "Raspberry Pi", "Windows"]]
    for c in load():
        rows.append([f"`{c.id}`", c.label, *(words[c.level(p)] for p in PLATFORMS)])
    return rows
