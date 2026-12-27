"""Record the sdrbox dashboard for the demo website (tools/make_site.py).

Starts `sdrbox serve --simulate demo` on a made-up day of traffic
(tools/site_day.py), does what an owner would do on the first evening (two
antenna surveys, clock and gain calibration, a GPS fix, a fox hunt, the
panels' self-tests), then writes down what every panel asks and gets:

    frames   what changes while you look (status, feed, positions), per tick
    once     everything else a panel asks for, by its exact URL
    posts    what the buttons with a self-test answered
    spectrum rows of the live spectrum's stream

site/assets/replay.js answers the dashboard from it. A panel that asks for
something that is not here shows "not in this recording": the browser test
(sdrbox/tests_ui/test_site.py) opens every page and fails on that, so a new
panel's questions belong in ONCE or TIMED.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import site_day

ROOT = Path(__file__).resolve().parents[1]
NODES = ROOT / "config" / "tdoa-nodes.example.toml"  # made-up positions
EXAMPLE_STATIONS = ROOT / "sdrbox" / "examples" / "stations.yaml"
SPACEWX = ROOT / "tests" / "fixtures" / "spacewx"  # saved answers, some values changed
ELEMENTS = ROOT / "sdrbox" / "tests" / "data" / "sats.omm.json"

METEOR = ("METEOR-M2-3", "METEOR-M2-4")  # recorded by a schedule of the example stations

# Asked on every tick of the recording; the rest once, at the end.
TIMED = [
    "/api/status",
    "/api/feed?limit=60",
    "/api/tdoa?last=200",
    "/api/reception/live?trail=0",
]
# Changes slowly and is large: on every fifth tick.
SLOW = ["/api/map/traffic?window=3600", "/api/fleet"]
# Asked before the first tick: the trails the live ones above go on from.
FIRST = ["/api/reception/live?trail=900"]
# Too large for the recording every page reads: make_site.py writes a file each.
OWN_FILES = {"/api/reception/land": "reception-land.json"}
HERE = f"lat={site_day.HOME[0]}&lon={site_day.HOME[1]}"
ONCE = [
    "/api/auth",
    "/api/guide",
    "/api/fieldtests",
    "/api/config",
    "/api/kiosk",
    "/api/autopilot",
    "/api/schedule",
    "/api/radioplan?hours=24",
    "/api/captures",
    "/api/runs?limit=40",
    "/api/perf",
    # Decoders
    "/api/messages?limit=100",
    "/api/sensors?window=24h",
    "/api/pagers?days=7",
    "/api/pagers/files",
    "/api/tetra?hours=24",
    "/api/tetra/files",
    "/api/dmr?hours=24",
    "/api/dmr/files",
    "/api/netwatch?hours=24",
    "/api/netwatch/history?days=7",
    "/api/calls",
    "/api/stationwatch?hours=24",
    "/api/decodertest",
    "/api/satpictures",
    "/api/satplan",
    "/api/fm?hours=24",
    # Tracking
    "/api/adsb/compare",
    "/api/gps",
    "/api/gpswatch?hours=6",
    "/api/tracks?window=6h&limit=300",
    "/api/fox",
    "/api/gadgets",
    "/api/tdoa/nodes",
    # Map
    "/api/basemap",
    "/api/location",
    "/api/map/satellites",
    "/api/fox/layer",
    "/api/map/digital",
    # Point: passes from the saved elements, sweeps of a made-up Yagi
    "/api/point",
    "/api/point/aims",
    "/api/point/passes",
    "/api/survey/layer",
    "/api/reception/layer?days=30",
    # Spectrum & RF. Keep both RF map states, the empty real-data view and the
    # explicit made-up town: replay.js otherwise falls back by path and would
    # answer the demo request with the recorded no-data response.
    "/api/spectrum/sources",
    "/api/rfmap?freq=145M&radius=15k&cells=61&demo=0&terrain=0",
    "/api/rfmap?freq=145M&radius=15k&cells=61&demo=1&terrain=0",
    f"/api/rfmap/data?radius=15k&{HERE}",
    "/api/rfmap/radios?freq=145M",
    "/api/rfmap/hearham",
    "/api/rfmap/oevsv",
    "/api/survey",
    # 3D reception map: its first questions (made-up receptions), and the one
    # comparison and search the planner's form starts with.
    "/api/reception?days=30",
    "/api/reception/space?days=30",
    "/api/reception/two?days=30",  # the two radios of the demo, and one before and after
    "/api/reception/two?days=30&a=1.rtl-v3&b=2.rtl-v3",
    "/api/reception/hours?days=30",
    "/api/reception/day",
    # Weather balloons with the newest made-up flight, and senders that never move.
    "/api/reception/balloons?days=30",
    "/api/reception/balloon?id=28",
    "/api/reception/fixed?days=30",
    "/api/reception/bands?days=30",  # every band and source in one list
    "/api/reception/count?days=30",
    "/api/reception/never?days=30",
    "/api/reception/site",
    "/api/reception/trend",
    "/api/reception/plan?height=15",
    "/api/reception/spots?height=15&within=5",
    "/api/gain",
    "/api/calibration",
    "/api/clock",
    # Ham radio
    "/api/hamwx",
    "/api/radiolog",
    "/api/callsigns?window=7d",
    "/api/rules",  # and compared with every country that has a file
    *(
        f"/api/rules?to={c}"
        for c in ("AT", "AU", "BE", "CA", "DE", "ES", "FR", "GB", "IT", "LI", "LU", "NL", "US")
    ),
    # Lab: the experiments and the recordings they can read.
    "/api/invent",
    "/api/invent/files",
    "/api/recordings",
    # System: the backup folder is empty and buttons only say they change
    # nothing here.
    "/api/system/storage",
    "/api/system/backups",
    "/api/system/report",
    "/api/system/biastee",
    "/api/system/alerts",
    "/api/system/host",
    "/api/checkup",
    # Transmit: switched off, as on every box until its owner turns it on.
    "/api/tx",
    "/api/tx/console",
]
# Self-tests on synthetic signals: the buttons that work in the replay too.
SELF_TESTS = [
    "/api/pagers/demo",
    "/api/tetra/demo",
    "/api/dmr/demo",
    "/api/dmr/networks/demo",
]
SPECTRUM = "/api/spectrum/stream?source=device:nesdr&freq=145500000&rate=2400000&bins=1024&fps=10"


class Box:
    """The demo box while it runs."""

    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def ask(self, url: str, body: dict | None = None, timeout: float = 60):
        """(status, answer) of a GET, or of a POST with `body`."""
        headers = {"X-Sdrbox": "1", "Origin": self.base, "Content-Type": "application/json"}
        headers["X-Sdrbox-Radio"] = "take"  # also while a schedule records a pass just now
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"null")
            except ValueError:
                return e.code, None
        except (OSError, ValueError):
            return 0, None

    def get(self, url: str):
        return self.ask(url)[1]

    def picture(self, url: str) -> str:
        """An image as text, for the recording; tools/make_site.py makes it a file again."""
        with urllib.request.urlopen(self.base + url, timeout=60) as r:
            return base64.b64encode(r.read()).decode()

    def post(self, url: str, body: dict | None = None):
        """The answer of something that must work: a recording without it would
        quietly show an empty panel."""
        status, answer = self.ask(url, body or {})
        if not 200 <= status < 300:
            raise SystemExit(f"POST {url} answered {status}: {answer}")
        return answer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _elements(tmp: Path, now: datetime) -> Path:
    """The saved orbital elements, and made-up ones for the other amateur satellites."""
    from sdrbox import satcatalog

    rows = json.loads(ELEMENTS.read_text())
    known = {r["NORAD_CAT_ID"] for r in rows}
    epoch = f"{now:%Y-%m-%dT%H:%M:%S}.000000"
    for k, sat in enumerate(satcatalog.builtin().satellites):
        if sat.norad in known:
            continue
        rows.append({
            "OBJECT_NAME": sat.name, "OBJECT_ID": "2023-001A", "NORAD_CAT_ID": sat.norad,
            "EPOCH": epoch, "MEAN_MOTION": 15.0, "ECCENTRICITY": 0.001, "INCLINATION": 97.5,
            "RA_OF_ASC_NODE": k * 47.0 % 360, "ARG_OF_PERICENTER": 90.0,
            "MEAN_ANOMALY": k * 83.0 % 360, "BSTAR": 0.0001, "MEAN_MOTION_DOT": 0.0,
            "MEAN_MOTION_DDOT": 0.0, "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U",
            "ELEMENT_SET_NO": 999, "REV_AT_EPOCH": 1,
        })  # fmt: skip
    path = tmp / "elements.json"
    path.write_text(json.dumps(rows))
    while met := _overhead(path, now):  # their planes a little further round the earth
        for row in rows:
            if row["OBJECT_NAME"] in met:
                row["RA_OF_ASC_NODE"] = (row["RA_OF_ASC_NODE"] + 25) % 360
        path.write_text(json.dumps(rows))
    return path


def _overhead(elements: Path, now: datetime) -> set[str]:
    """The Meteor satellites that pass while the demo is recorded, by the names in the file.

    The schedule of the demo gives them the Airspy, as on a real box. What its owner does
    with that radio meanwhile is refused, and there is no recording."""
    from sdrbox import satpass

    place = satpass.Location(*site_day.HOME, 450)
    start, end = now - timedelta(minutes=20), now + timedelta(minutes=40)
    orbits = satpass.ElementSource(file=elements).orbits(METEOR).values()
    return {o.name for o in orbits if satpass.passes(o, place, start, end, 10)}


def _files(tmp: Path) -> Path:
    """The stations file and three synthetic recordings."""
    import yaml

    conf = yaml.safe_load(EXAMPLE_STATIONS.read_text())
    conf["tdoa"] = {
        "nodes": str(NODES),
        "freq": "194.064M",
        "rate": "2.4M",
        "seconds": 0.3,
        "every": 5,
        "hunt": True,
    }
    conf.pop("openwebrx", None)
    # Saved, and made up for the amateur satellites: nothing is downloaded.
    conf["satellites"] = {
        "tle_file": str(_elements(tmp, datetime.now(UTC))),
        "amsat_reports": False,
    }
    # Made up, like every place on the site.
    conf["location"] = {"lat": site_day.HOME[0], "lon": site_day.HOME[1], "alt": 450}
    conf["licence"] = {"country": "CH", "callsign": "HB9XYZ"}
    stations = tmp / "stations.yaml"
    stations.write_text(yaml.safe_dump(conf, sort_keys=False))
    caps = tmp / "data" / "recordings"
    caps.mkdir(parents=True)
    (tmp / "backups").mkdir()
    for name, extra in (
        ("aprs-144m800", ["--mode", "nbfm", "--center", "144.8M", "--aprs", "3", "--seconds", "4"]),
        (
            "cw-beacon-50m",
            ["--mode", "am", "--center", "50.4M", "--morse", "VVV DE DEMO", "--seconds", "6"],
        ),
        ("fm-broadcast", ["--mode", "wbfm", "--center", "98.5M", "--seconds", "3"]),
    ):
        subprocess.run(
            [sys.executable, "-m", "sdrdsp", "testsignal", str(caps / name), *extra],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return stations


@contextlib.contextmanager
def demo_box(tmp: Path, port: int | None = None) -> Iterator[Box]:
    """`sdrbox serve --simulate demo` with a made-up day behind it. Every file it
    keeps is under `tmp`, never the box's own folders."""
    stations = _files(tmp)
    options = {
        "--data-dir": tmp / "data",
        "--db": tmp / "messages.db",
        "--health-log": tmp / "health.log",
        "--perf-dir": tmp / "perf",
        "--calibration-log": tmp / "calibration",
        "--tdoa-fixes": tmp / "fixes.jsonl",
        "--backup-dir": tmp / "backups",
        "--survey-dir": tmp / "survey",
        "--gain-store": tmp / "gain.json",
        "--rfmap-dir": tmp / "rfmap",
        "--spacewx-dir": tmp / "spacewx",
        "--callsign-notes": tmp / "callsigns.json",
        "--stationwatch-file": tmp / "stationwatch.json",
        "--autopilot-state": tmp / "autopilot.json",
        "--satplan-file": tmp / "satplan.json",
        "--bestiary-salt": tmp / "salt",
        "--map-cache": tmp / "tiles",
        "--spacewx-from-dir": SPACEWX,
        **site_day.seed(tmp, tmp / "data"),
    }
    site_day.satellite_pass(tmp / "data" / "satellites", tmp / "elements.json", time.time())
    port = port or _free_port()
    argv = [sys.executable, "-m", "sdrbox.cli", "--config", str(stations), "--simulate", "demo"]
    argv += ["serve", "--host", "127.0.0.1", "--port", str(port), "--no-openwebrx-bridge"]
    for key, value in options.items():
        argv += [key, str(value)]
    env = {**os.environ, "SDRBOX_SDRDSP_PYTHON": sys.executable, "SDRBOX_SDRDSP_DIR": str(ROOT)}
    with (tmp / "server.log").open("w") as log:
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, env=env)
        box = Box(port)
        try:
            for _ in range(300):
                if box.ask("/api/auth")[0] == 200:
                    break
                if proc.poll() is not None:
                    raise SystemExit("sdrbox serve exited:\n" + (tmp / "server.log").read_text())
                time.sleep(0.1)
            yield box
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def _survey(box: Box, name: str, receivers: list[dict]) -> str:
    """One antenna survey, finished at once: a simulated one needs no waiting."""
    run = box.post("/api/survey/start", {"name": name, "duration_s": 3600, "receivers": receivers})
    time.sleep(1)
    box.post("/api/survey/finish")
    for _ in range(120):
        if (box.get(f"/api/survey/{run['id']}") or {}).get("state") == "done":
            return run["id"]
        time.sleep(0.5)
    raise SystemExit(f"the survey {name!r} did not finish")


def first_evening(box: Box, tmp: Path) -> tuple[dict, list[str]]:
    """What an owner does with a new box: (answers of the self-tests, survey ids)."""
    low = {"type": "whip", "place": "attic", "height_m": 6}
    high = {"type": "collinear", "place": "outdoor-high", "height_m": 11}
    yagi = {"type": "yagi", "place": "outdoor-high", "height_m": 9, "heading": 70}
    gps = {"type": "other-omni", "place": "outdoor-high", "label": "GPS patch"}
    surveys = [
        _survey(box, "Whip in the attic", [{"device": "rtl-v3", "job": "adsb", "antenna": low}]),
        _survey(
            box,
            "Collinear on the roof",
            [
                {"device": "rtl-v3", "job": "adsb", "antenna": high},
                {"device": "airspy", "job": "adsb", "antenna": yagi, "take_over": True},
                {"device": "hackrf", "job": "gps", "antenna": gps, "take_over": True},
            ],
        ),
    ]
    for reading in site_day.fox_readings(time.time()):
        box.post("/api/fox/reading", reading)
    for sweep in site_day.sweeps():
        box.post("/api/point/sweep", sweep)
    for check in site_day.pointing_checks(time.time()):
        box.post("/api/point/check", check)
    for device in ("airspy", "hackrf"):
        box.post(f"/api/devices/{device}/free")
        box.post("/api/gps/capture", {"device": device, "fix": True})
    noise = box.post("/api/calibration/noise", {"device": "airspy"})["rows"]
    with (tmp / "calibration").open("a") as log:
        for row in site_day.noise_log(noise):
            log.write(json.dumps(row) + "\n")
    posts = {url: box.post(url) for url in SELF_TESTS}
    for _ in range(60):  # the orbits of the amateur satellites load at the first question
        if not (box.get("/api/satplan") or {}).get("loading"):
            break
        time.sleep(0.5)
    for _ in range(90):
        gps = box.get("/api/gps") or {}
        if not gps.get("running") and not gps.get("queue") and gps.get("fix"):
            break
        time.sleep(0.5)
    for freq in ("145M", "1090M"):
        box.post("/api/gain/tune", {"device": "airspy", "freq": freq, "mode": "quick"})
    for _ in range(2):  # the second one has something to compare with
        box.post("/api/checkup/run", {"device": "airspy", "freq": 145e6})
        for _ in range(120):
            if not (box.get("/api/checkup") or {}).get("running"):
                break
            time.sleep(0.5)
    # Back to work: what these radios did before.
    for station in ("wide", "explore"):
        box.ask(f"/api/stations/{station}/start", {})
    booking = {"radio": "hackrf", "minutes": 90, "note": "antenna test with SDR++"}
    tonight = datetime.now(UTC) + timedelta(hours=3)
    box.post("/api/radioplan/book", {**booking, "start": tonight.isoformat()})
    return posts, surveys


def spectrum(box: Box, rows: int) -> dict:
    """The live spectrum's stream: its head and `rows` lines, as the browser gets them."""
    out: dict = {"start": None, "rows": []}
    event = None
    with urllib.request.urlopen(box.base + SPECTRUM, timeout=30) as r:
        for raw in r:
            line = raw.decode().strip()
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:") and event == "start":
                out["start"] = json.loads(line[5:])
            elif line.startswith("data:") and event == "row":
                out["rows"].append(json.loads(line[5:]))
                if len(out["rows"]) >= rows:
                    break
    return out


def clearest_way(got: dict | None) -> str | None:
    """The request the 3D reception map makes for its clearest reflected
    signal (the query exactly as static/reception.js writes it)."""
    pts = (got or {}).get("points") or {"rows": []}
    rows = [dict(zip(pts["fields"], r, strict=True)) for r in pts["rows"]]
    beyond = pts["paths"].index("beyond") if rows else None
    rows = [r for r in rows if r["path"] == beyond and r["stronger_db"] is not None]
    if not rows:
        return None
    p = max(rows, key=lambda r: r["stronger_db"])
    query = {
        "lat": f"{p['lat']:.5f}".rstrip("0").rstrip("."),
        "lon": f"{p['lon']:.5f}".rstrip("0").rstrip("."),
        "kind": pts["kinds"][p["kind"]],
        "device": pts["devices"][p["device"]],
        "alt": p["alt_m"],
    }
    return "/api/reception/path?" + urllib.parse.urlencode(query)


def land_around(got: dict | None) -> str:
    """The land the 3D reception map draws, for the antenna as it stands and
    the first of its stations (static/reception.js asks exactly this)."""
    return f"/api/reception/land?height={(got or {}).get('antenna_m') or 5:g}&other=10"


def flown_hours(day: dict | None, hours: dict | None) -> list[int]:
    """Hours since 1970 that "Play a day" of the 3D reception map can play in
    the replay: a few from where it starts by itself, and those around the
    last hours that are named as worse."""
    if not day or not day["radios"]:
        return []
    radio = day["radios"][0]
    wanted = set(range(radio["start"], radio["start"] + 5))
    for w in (hours or {}).get("worse", [])[:1]:
        first = int(w["last"] // 3600)
        wanted |= set(range(first - 1, first + (w["to"] - w["from"]) % 24 + 1))
    return sorted(wanted & {h[0] for h in radio["hours"]})


def _details(box: Box, once: dict, status: dict, surveys: list[str]) -> Iterator[str]:
    """What opens on a click, for the first few of each list."""
    if way := clearest_way(once.get("/api/reception?days=30")):  # "Show the clearest one"
        yield way
    yield land_around(once.get("/api/reception?days=30"))
    hours = once.get("/api/reception/hours?days=30")
    for h in flown_hours(once.get("/api/reception/day"), hours):
        yield f"/api/reception/day?hour={h}"
    for sid in surveys:
        yield f"/api/survey/{sid}"
    for p in (once.get("/api/point/passes") or {}).get("passes", []):
        yield "/api/point/pass?" + urllib.parse.urlencode({"sat": p["name"]})
    # "Details" of the passes that are listed at first, and the Doppler curves of one.
    for p in (once.get("/api/satplan") or {}).get("passes", []):
        if p["status"] in ("best", "planned", "running", "done"):
            name, start = (urllib.parse.quote(p[k], safe="") for k in ("satellite", "start"))
            yield f"/api/satplan/pass?satellite={name}&start={start}"
    for p in (once.get("/api/satpictures") or {}).get("passes", []):
        yield f"/api/satpictures/{p['id']}/doppler"
        yield f"/api/satpictures/{p['id']}/doppler.png"
    # Record details and one full waterfall per synthetic recording.
    for c in (once.get("/api/captures") or {}).get("items", [])[:3]:
        yield f"/api/captures/{c['id']}"
        yield f"/api/captures/{c['id']}/waterfall?rows=300&bins=1024"
    for st in status.get("stations", []):
        if (st.get("job") or {}).get("command"):
            yield f"/api/stations/{st['name']}/log?lines=300"
    for t in (once.get("/api/tracks?window=6h&limit=300") or {}).get("tracks", []):
        if t["links"] or t["kind"] in ("aprs", "ism", "other"):
            query = {"kind": t["kind"], "ident": t["ident"], "window": "6h"}
            yield "/api/tracks/one?" + urllib.parse.urlencode(query)


def record(seconds: float, tick: float) -> dict:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with demo_box(tmp) as box:
            posts, surveys = first_evening(box, tmp)
            first = {u: box.get(u) for u in FIRST}
            started = time.time()
            frames = []
            while time.time() - started < seconds:
                t = round(time.time() - started, 2)
                urls = TIMED + (SLOW if len(frames) % 5 == 0 else [])
                frames.append({"t": t, "get": {u: box.get(u) for u in urls}})
                time.sleep(max(0.0, tick - (time.time() - started - t)))
            once = first | {u: box.get(u) for u in ONCE}
            status = frames[-1]["get"]["/api/status"] or {}
            for u in _details(box, once, status, surveys):
                once[u] = box.picture(u) if u.endswith(".png") else box.get(u)
            stream = spectrum(box, 80)
        missing = [u for u, v in once.items() if v is None]
        # An empty answer (204) is one too: no terrain on this box, no tiles.
        if missing:
            print("no answer recorded for:", *missing, sep="\n  ", file=sys.stderr)
        # Temporary paths read as the box's real folders.
        text = json.dumps({"frames": frames, "once": once, "posts": posts})
        text = text.replace(str(tmp / "data"), "/srv/sdr").replace(str(tmp), "/var/lib/sdrbox")
        text = text.replace(str(ROOT), "/opt/sdr-revival")
        node = json.dumps(platform.node())
        for key in ("host", "name", "box"):  # the last two: the Fleet page's row of this box
            text = text.replace(f'"{key}": {node}', f'"{key}": "sdrbox"')
        rec = json.loads(text)
    # Panels load from /static/ on a box; on the site they sit next to the page.
    for f in rec["frames"]:
        st = f["get"].get("/api/status")
        if isinstance(st, dict):
            st["panels"] = [p.replace("/static/", "") for p in st.get("panels", [])]
            st["panel_pages"] = {
                p.replace("/static/", ""): page for p, page in st.get("panel_pages", {}).items()
            }
            st["editable"] = False
    # Keep an answer only when it changed since the frame before (replay.js
    # looks back for the others): most of the status stays the same.
    last: dict = {}
    for f in rec["frames"]:
        changed = {u: v for u, v in f["get"].items() if last.get(u) != v}
        last.update(f["get"])
        f["get"] = changed
    return {
        "about": "Recorded from `sdrbox serve --simulate demo` (simulated radios)",
        "started": round(started, 2),
        **rec,
        "spectrum": stream,
    }
