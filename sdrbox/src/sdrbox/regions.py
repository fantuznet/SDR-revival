"""Regions: what to receive where, and the rules that go with it.

A box near a border listens to more than one country, so several regions
can be active at once (receiving only). Each region brings extra OpenWebRX+
profiles, suggested receive stations ("presets"), links to its regulator
and short notes on what may be received and passed on. Transmitting is not
affected: sdrdsp's TX limits (/etc/sdrdsp/tx-bands.toml) stay those of the
country that issued your licence.

    regions: [CH, FR]          # in the stations file; default: none
    licence: {country: CH, callsign: HB9GUS}   # optional, shown next to the TX notes

Built-in regions live in sdrbox/regions/<code>.yaml. Add or override one
with a file of the same shape in /etc/sdrbox/regions/ (or the folder in
$SDRBOX_REGIONS_DIR), e.g. de.yaml with `code: DE`.

    sdrbox regions             list the regions known and which are active
    sdrbox regions CH FR       show them in full
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import Config, ConfigError
from .extensions import Extension
from .paths import native

BUILTIN_DIR = Path(__file__).parent / "regions"
LOCAL_DIR = native("/etc/sdrbox/regions")


@dataclass(frozen=True)
class Region:
    code: str
    name: str
    itu_region: int
    iaru_region: int
    links: tuple[tuple[str, str, str], ...] = ()
    notes: tuple[str, ...] = ()
    tx: str = ""
    profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    presets: tuple[dict[str, str], ...] = ()
    source: str = ""

    def view(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "itu_region": self.itu_region,
            "iaru_region": self.iaru_region,
            "links": [{"name": n, "about": a, "url": u} for n, a, u in self.links],
            "notes": list(self.notes),
            "tx": self.tx,
            "profiles": sorted(self.profiles),
            "presets": list(self.presets),
        }


def _region(raw: Any, source: str) -> Region:
    if not isinstance(raw, dict) or not raw.get("code") or not raw.get("name"):
        raise ConfigError(f"{source}: a region needs at least code and name")
    code = str(raw["code"]).upper()
    try:
        links = tuple((str(a), str(b), str(c)) for a, b, c in raw.get("links") or ())
        profiles = {str(k): dict(v) for k, v in (raw.get("profiles") or {}).items()}
        presets = tuple({str(k): str(v) for k, v in p.items()} for p in raw.get("presets") or ())
        return Region(
            code=code,
            name=str(raw["name"]),
            itu_region=int(raw.get("itu_region", 0)),
            iaru_region=int(raw.get("iaru_region", 0)),
            links=links,
            notes=tuple(str(n) for n in raw.get("notes") or ()),
            tx=str(raw.get("tx", "")),
            profiles=profiles,
            presets=presets,
            source=source,
        )
    except (TypeError, ValueError, AttributeError) as exc:
        raise ConfigError(f"{source}: malformed region: {exc}") from None


def local_dir() -> Path:
    return Path(os.environ.get("SDRBOX_REGIONS_DIR") or LOCAL_DIR)


def known(dirs: list[Path] | None = None) -> dict[str, Region]:
    """Every region: built in, then local files (a local file replaces a built-in one)."""
    dirs = dirs if dirs is not None else [BUILTIN_DIR, local_dir()]
    out: dict[str, Region] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.yaml")):
            try:
                raw = yaml.safe_load(f.read_text())
            except (OSError, yaml.YAMLError) as exc:
                raise ConfigError(f"{f}: {exc}") from None
            r = _region(raw, str(f))
            out[r.code] = r
    return out


def active(config: Config, dirs: list[Path] | None = None) -> list[Region]:
    """Regions named in the stations file (`regions: [CH, FR]`), in that order."""
    raw = config.sections.get("regions")
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ConfigError("regions: expected a list of region codes, e.g. [CH, FR]")
    regions = known(dirs)
    out = []
    for code in raw:
        r = regions.get(str(code).upper())
        if r is None:
            raise ConfigError(
                f"regions: unknown region {code!r} (known: {', '.join(sorted(regions))}; "
                f"add one in {local_dir()})"
            )
        out.append(r)
    return out


def licence(config: Config) -> dict[str, str] | None:
    raw = config.sections.get("licence")
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw.get("country"):
        raise ConfigError("licence: needs at least {country: <code>}")
    return {str(k): str(v) for k, v in raw.items()}


def profiles(config: Config, dirs: list[Path] | None = None) -> dict[str, dict[str, Any]]:
    """Extra OpenWebRX+ profiles from the active regions (later regions win on a clash)."""
    out: dict[str, dict[str, Any]] = {}
    for r in active(config, dirs):
        out.update(r.profiles)
    return out


def describe(r: Region) -> str:
    lines = [f"{r.code}  {r.name} (ITU region {r.itu_region}, IARU region {r.iaru_region})"]
    for name, about, url in r.links:
        lines.append(f"  {name}: {about}, {url}")
    if r.notes:
        lines.append("  Receiving:")
        lines += [f"    - {n}" for n in r.notes]
    if r.tx:
        lines.append(f"  Transmitting: {r.tx}")
    if r.profiles:
        lines.append(f"  OpenWebRX+ profiles: {', '.join(sorted(r.profiles))}")
    if r.presets:
        lines.append("  Suggested stations:")
        for p in r.presets:
            note = f" ({p['note']})" if p.get("note") else ""
            lines.append(f"    - {p.get('name')}: {p.get('freq')}, {p.get('how')}{note}")
    return "\n".join(lines)


class RegionsExtension(Extension):
    name = "regions"

    def __init__(self, config: Config):
        self.config = config
        self.regions = active(config)
        self.lic = licence(config)

    def routes(self, app) -> None:
        @app.get("/api/regions")
        def get_regions():
            return {
                "active": [r.view() for r in self.regions],
                "licence": self.lic,
                "known": sorted(known()),
            }

    def status(self) -> dict:
        return {"active": [r.code for r in self.regions], "licence": self.lic}


def make_extension(args, config: Config, manager) -> RegionsExtension | None:
    if "regions" not in config.sections and "licence" not in config.sections:
        return None
    return RegionsExtension(config)


def cmd_regions(args, out) -> int:
    from . import config as cfg

    try:
        all_regions = known()
    except ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    try:
        conf = cfg.load(args.config)
        on = [r.code for r in active(conf)]
        lic = licence(conf)
    except ConfigError as exc:
        on, lic = [], None
        if args.codes == []:
            out.write(f"note: {exc}\n")
    if not args.codes:
        for code, r in sorted(all_regions.items()):
            mark = "*" if code in on else " "
            out.write(f"{mark} {code}  {r.name}\n")
        out.write("* active in the stations file (regions: [...])\n")
        if lic:
            out.write(f"Licence: {lic.get('callsign', '')} {lic['country']}".rstrip() + "\n")
        return 0
    missing = [c for c in args.codes if c.upper() not in all_regions]
    if missing:
        out.write(f"error: unknown region {', '.join(missing)}\n")
        return 2
    out.write("\n\n".join(describe(all_regions[c.upper()]) for c in args.codes) + "\n")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("regions", help="band plans, presets and receive rules per country")
    p.add_argument("codes", nargs="*", help="show these regions in full, e.g. CH FR")
    p.set_defaults(func=cmd_regions)
