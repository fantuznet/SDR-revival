"""Optional features plug into sdrbox here without touching the core.

A feature is a module listed in FEATURES. It may define any of:

    add_commands(subparsers)                 extra `sdrbox <cmd>` subcommands, see COMMANDS
    add_serve_args(parser)                   extra `sdrbox serve` options
    make_extension(args, config, manager)    returns an Extension or None

An Extension subscribes to manager events in attach(), adds API routes in
routes(), runs background work between start() and stop(), and may ship a
dashboard panel as static/<script>.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable
from types import ModuleType
from typing import Any

# Launch hooks run in this order, and panels appear in it (see PANEL_ORDER).
FEATURES: list[str] = [
    "sdrbox.openwebrx",
    # first on the Decoders page: a one-glance summary of the digital decoders below
    "sdrbox.decoders_overview",
    "sdrbox.store",
    "sdrbox.spectrum",
    # after spectrum: a second look at the same streams
    "sdrbox.sidebyside",
    "sdrbox.occupancy",
    "sdrbox.workbench",
    "sdrbox.scheduler",
    # after scheduler: hands it the radios that people book
    "sdrbox.radioplan",
    "sdrbox.wizard",
    "sdrbox.firstrun",
    "sdrbox.doctor",
    "sdrbox.bench",
    "sdrbox.siggen",
    "sdrbox.metrics",
    "sdrbox.gpu",
    "sdrbox.tune",
    "sdrbox.power",
    "sdrbox.txguard",
    "sdrbox.backup",
    "sdrbox.clean",
    "sdrbox.alerts",
    "sdrbox.mqtt",
    # after scheduler: leaves radios with a schedule run alone
    "sdrbox.autopilot",
    "sdrbox.storage",
    "sdrbox.recordings",
    "sdrbox.profile",
    "sdrbox.regions",
    "sdrbox.adsb",
    "sdrbox.windrivers",
    "sdrbox.rtlserial",
    "sdrbox.rtleeprom",
    "sdrbox.board",
    "sdrbox.remotes",
    "sdrbox.fleet",
    "sdrbox.perf",
    "sdrbox.calibration",
    "sdrbox.clockref",
    "sdrbox.bodnar",
    # after autopilot and clockref: asks both about a radio that does not answer
    "sdrbox.refwatch",
    "sdrbox.gps",
    "sdrbox.gain",
    # after gain: its launch hook wraps whatever gain made of the command
    "sdrbox.biastee",
    "sdrbox.tdoa",
    "sdrbox.tdoa_node",
    "sdrbox.radiolog",
    "sdrbox.callsigns",
    "sdrbox.sensors",
    "sdrbox.location",
    # after gps: takes the fixes that the GPS panel makes, too
    "sdrbox.moving",
    "sdrbox.hamwx",
    "sdrbox.countryrules",
    "sdrbox.invent",
    "sdrbox.rfmap",
    "sdrbox.survey",
    "sdrbox.bearingplan",
    # after survey: reads its antenna answers and finished surveys
    "sdrbox.reception",
    "sdrbox.basemap",
    "sdrbox.trafficmap",
    # after trafficmap: a layer of its map
    "sdrbox.adsbonline",
    "sdrbox.gadgets",
    "sdrbox.foxhunt",
    # after trafficmap: reads its satellites
    "sdrbox.pointing",
    "sdrbox.tracks",
    "sdrbox.pagers",
    "sdrbox.tetra",
    "sdrbox.dmr",
    # after tetra and dmr: joins what both hear
    "sdrbox.netwatch",
    # after netwatch: watches a chosen few of the channels it hears
    "sdrbox.stationwatch",
    # after netwatch: runs every reader on one recording and compares later
    "sdrbox.decodertest",
    # after netwatch: places the fixed DMR/TETRA stations it hears on the map
    "sdrbox.digistations",
    "sdrbox.calls",
    # after scheduler: rates its passes, then decodes the ones it recorded
    "sdrbox.satplan",
    "sdrbox.satpictures",
    "sdrbox.weathersats",
    # after satpictures: counts its passes
    "sdrbox.report",
    "sdrbox.fmstations",
    "sdrbox.gpswatch",
    "sdrbox.kiosk",
    "sdrbox.firmware",
    "sdrbox.capabilities",
    "sdrbox.components",
    "sdrbox.system",
    "sdrbox.accounts",
    "sdrbox.online",
    # after survey and adsb: names the directions that they found empty
    "sdrbox.checkup",
    # after store and metrics: keeps what they count, beside the messages
    "sdrbox.radiohistory",
    # reads what the others have kept, so that it can say what was done already
    "sdrbox.guide",
    "sdrbox.fieldtests",
]

# The module behind each command: `sdrbox netwatch show` loads that one, not all of them.
# Virus scanners look at every file a program opens, so on Windows that is felt.
COMMANDS = {
    "adsb": "sdrbox.adsb",
    "alerts": "sdrbox.alerts",
    "backup": "sdrbox.backup",
    "bench": "sdrbox.bench",
    "bias-tee": "sdrbox.biastee",
    "board": "sdrbox.board",
    "calibrate": "sdrbox.calibration",
    "calls": "sdrbox.callsigns",
    "captures": "sdrbox.workbench",
    "checkup": "sdrbox.checkup",
    "clean": "sdrbox.clean",
    "clock": "sdrbox.clockref",
    "decodertest": "sdrbox.decodertest",
    "doctor": "sdrbox.doctor",
    "drivers": "sdrbox.windrivers",
    "extras": "sdrbox.components",
    "fieldtests": "sdrbox.fieldtests",
    "firmware": "sdrbox.firmware",
    "fleet": "sdrbox.fleet",
    "gain": "sdrbox.gain",
    "gps": "sdrbox.gps",
    "gpsdo": "sdrbox.bodnar",
    "gpu": "sdrbox.gpu",
    "messages": "sdrbox.store",
    "mqtt": "sdrbox.mqtt",
    "netwatch": "sdrbox.netwatch",
    "nodes": "sdrbox.remotes",
    "online": "sdrbox.online",
    "openwebrx": "sdrbox.openwebrx",
    "perf": "sdrbox.perf",
    "plan": "sdrbox.radioplan",
    "pointing": "sdrbox.pointing",
    "power-cycle": "sdrbox.power",
    "profile": "sdrbox.profile",
    "reception": "sdrbox.reception",
    "recordings": "sdrbox.recordings",
    "regions": "sdrbox.regions",
    "replay": "sdrbox.workbench",
    "report": "sdrbox.report",
    "restore": "sdrbox.backup",
    "rtl-eeprom": "sdrbox.rtleeprom",
    "rtl-serial": "sdrbox.rtlserial",
    "runs": "sdrbox.workbench",
    "satpictures": "sdrbox.satpictures",
    "satplan": "sdrbox.satplan",
    "schedule": "sdrbox.scheduler",
    "sensors": "sdrbox.sensors",
    "setup": "sdrbox.wizard",
    "siggen": "sdrbox.siggen",
    "stationwatch": "sdrbox.stationwatch",
    "storage": "sdrbox.storage",
    "survey": "sdrbox.survey",
    "tdoa": "sdrbox.tdoa",
    "tune": "sdrbox.tune",
    "tx": "sdrbox.txguard",
    "usb-reset": "sdrbox.refwatch",
    "user": "sdrbox.accounts",
    "weathersats": "sdrbox.weathersats",
}


# The dashboard's pages, in the order of its top row (docs/dashboard.md):
# path -> label. A panel names its page with `page`; the dashboard loads a
# panel's script only on that page.
PAGES = {
    "home": "Overview",
    "guide": "Guide",
    "decode": "Decoders",
    "track": "Tracking",
    "spectrum": "Spectrum & RF",
    "ham": "Ham radio",
    "lab": "Lab",
    "fleet": "Fleet",
    "system": "System",
}


# Panels that stand in another order than their features: what you look at
# comes before what you set up. Any other panel stays behind the one it follows.
PANEL_ORDER = (
    "spectrum.js", "occupancy.js", "rfmap.js", "survey.js", "gain.js", "calibration.js", "clockref.js",
)  # fmt: skip


def in_page_order(scripts: list[str]) -> list[str]:
    """One page's panel scripts, in the order the page shows them."""
    groups: dict[str, list[str]] = {}
    current = ""
    for s in scripts:
        if s in PANEL_ORDER:
            current = s
        groups.setdefault(current, []).append(s)
    placed = ["", *(s for s in PANEL_ORDER if s in groups)]
    return [s for key in placed for s in groups.get(key, [])]


class Extension:
    name: str = "extension"
    script: str | None = None  # file in static/ the dashboard loads as a panel
    page: str = "home"  # which dashboard page shows the panel (a key of PAGES)
    required: bool = False  # sdrbox does not run without it (see REQUIRED)
    home_script: str | None = None  # optional compact controls for the same extension

    def attach(self, manager: Any) -> None:
        pass

    def routes(self, app: Any) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def grants(self, method: str, path: str, bearer: str) -> bool:
        """May `bearer`, which is not the dashboard's token, make this request?
        For keys that open a few addresses only (fleetnode.py)."""
        return False

    def status(self) -> dict | None:
        """Extra data merged into /api/status under the extension's name."""
        return None


def modules(names: Iterable[str] | None = None) -> list[ModuleType]:
    return [importlib.import_module(m) for m in (FEATURES if names is None else names)]


# Without these sdrbox does not start: they keep a transmission from harming a radio.
REQUIRED = {"sdrbox.txguard"}
OFF = "this part is off until sdrbox is restarted"


def build(args: Any, config: Any, manager: Any) -> list[Extension]:
    """The parts of this box. One that cannot start is left out, and the health panel says
    why: a mistake in one section of the stations file must not silence the radios."""
    out = []
    manager.extensions = {}  # name -> extension, for a feature that reads another one
    for name, mod in zip(FEATURES, modules(), strict=True):
        factory = getattr(mod, "make_extension", None)
        if factory is None:
            continue
        try:
            ext = factory(args, config, manager)
            if ext is not None:
                ext.attach(manager)
        except Exception as exc:
            if name in REQUIRED or not hasattr(manager, "faults"):
                raise
            manager.faults.add(name.removeprefix("sdrbox."), OFF, exc, "FAIL")
            continue
        if ext is not None:
            manager.extensions[ext.name] = ext
            out.append(ext)
    return out
