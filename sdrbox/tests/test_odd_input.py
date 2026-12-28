"""Every page of the box answers odd input with a sentence, and never breaks on it.

The dashboard as `sdrbox serve --simulate demo` builds it, with every panel. What people and
programs send is not always what a page expects: no number at all, one that is too large
for the database, half a character at the end of a text that was cut in the middle of an
emoji, a list where a mapping belongs."""

import io
import json
import os
import random
import re
import sys
import urllib.parse
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

import sdrbox
from sdrbox import cli

ROOT = Path(__file__).resolve().parents[2]
SOURCES = {p: p.read_text(encoding="utf-8") for p in Path(sdrbox.__file__).parent.glob("*.py")}
# Not here: streams that do not end, what starts sdrdsp or asks another computer (each has
# tests of its own), and what would restart or change the computer this runs on.
LEFT_OUT = re.compile(
    r"/events|/stream|/live|/demo$|/run$|/fetch$|/place$|/online|/tiles|/download"
    r"|restart|update|firmware|power|backup|/usb|/reset|/logout|/login"
)
NUMBERS = ["nan", "inf", "-inf", "-1", "0", "1e308", "99999999999999999999", "0.5", "7", ""]
TEXTS = ["", "x", "../../etc/passwd", "\u00fc\u20ac\U0001f600", "a" * 3000, "[]", "47.3,8.5",
         "2026-12-27T04:00:00", "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"]  # fmt: skip
HALF = "cut \ud83d"
VALUES = [None, True, 0, 1, -1, 0.5, 1e308, 10**30, float("nan"), float("inf"), "", HALF,
          "x", "nan", "433.5M", 433.5e6, 47.3, 8.5, [], {}, [[]], [None], [HALF], {"a": None},
          "2026-12-27T04:00:00+01:00"]  # fmt: skip
BODIES = [None, [], "x", 3, float("nan"), {}, {"device": HALF, "name": HALF}]


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("odd")
    data = yaml.safe_load((ROOT / "sdrbox/examples/stations.yaml").read_text())
    for schedule in data["schedules"].values():
        schedule["enabled"] = False
    data["satellites"] = {"tle_file": str(ROOT / "sdrbox/tests/data/sats.tle")}
    data["licence"] = {"country": "CH", "callsign": "HB9GUS"}
    (tmp / "stations.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    (tmp / "token").write_text("odd-input-" + "x" * 30 + "\n")
    names = [*data["devices"], *list(data["stations"])[:6], *data["schedules"]]
    import uvicorn

    apps = []
    previous_stations = os.environ["SDRBOX_STATIONS"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(uvicorn, "run", lambda app, **kw: apps.append(app))
        # cli.main(--config) sets this before the per-test fixture in conftest
        # runs. Restore it here so later tests cannot inherit the demo position.
        mp.setenv("SDRBOX_STATIONS", previous_stations)
        mp.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
        mp.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
        mp.setenv("SDRBOX_LOCATION_FILE", str(tmp / "location.yaml"))
        mp.setenv("SDRDSP_DEM", str(tmp / "dem"))
        files = {"backup-dir": "backups", "token-file": "token", "health-log": "health.log",
                 "data-dir": "data", "db": "messages.db", "survey-dir": "survey",
                 "rfmap-dir": "rfmap", "tdoa-fixes": "fixes.jsonl", "spacewx-dir": "spacewx",
                 "sensor-names": "sensors.json", "callsign-notes": "callsigns.json"}  # fmt: skip
        argv = ["--config", str(tmp / "stations.yaml"), "--simulate", "demo", "serve"]
        argv += ["--no-autostart", "--allow-edit", "--allow-tx", "--spacewx-offline"]
        argv += [f"--{option}={tmp / name}" for option, name in files.items()]
        assert cli.main(argv, out=io.StringIO()) == 0
        headers = {"X-Sdrbox": "1", "Authorization": "Bearer odd-input-" + "x" * 30}
        with TestClient(
            apps[0], base_url="http://127.0.0.1", headers=headers, raise_server_exceptions=False
        ) as client:
            client.names = names
            yield client
    assert os.environ["SDRBOX_STATIONS"] == previous_stations


def routes(client, get):
    paths = client.get("/openapi.json").json()["paths"]
    return [
        (method.upper(), path, about.get("parameters", []))
        for path, ways in sorted(paths.items())
        for method, about in ways.items()
        if (method == "get") == get and not LEFT_OUT.search(path)
    ]


def address(rng, names, path, params):
    asked = []
    for p in params:
        if p["in"] == "path":
            name = rng.choice([*names, "x", "..", "\u00fc", "99999999999999999999"])
            path = path.replace("{" + p["name"] + "}", urllib.parse.quote(name, safe=""))
        elif p.get("required") or rng.random() < 0.7:
            asked.append((p["name"], rng.choice([rng.choice(NUMBERS), rng.choice(TEXTS)])))
    return path + ("?" + urllib.parse.urlencode(asked) if asked else "")


def keys_of(path):
    """What the module behind a path looks for in a body."""
    found = set()
    for text in SOURCES.values():
        if f'"{path}"' in text:
            found |= set(re.findall(r'\.get\(\s*"(\w+)"', text))
    return sorted(found) or ["device", "name"]


def test_every_page_takes_odd_questions(box):
    rng, broke = random.Random(7), []
    pages = routes(box, get=True)
    assert len(pages) > 80
    for method, path, params in pages:
        for _ in range(4 if params else 1):
            url = address(rng, box.names, path, params)
            if box.request(method, url).status_code == 500:
                broke.append(url)
    assert not broke


def test_every_form_takes_odd_answers(box):
    rng, broke = random.Random(7), []
    forms = routes(box, get=False)
    assert len(forms) > 60
    for method, path, params in forms:
        keys = keys_of(path)
        odd = [
            {k: rng.choice(VALUES) for k in rng.sample(keys, min(len(keys), n))} for n in (2, 4, 9)
        ]
        for body in [*BODIES, *odd]:
            url = address(rng, box.names, path, params)
            sent = json.dumps(body).encode()
            answer = box.request(method, url, content=sent)
            if answer.status_code == 500:
                broke.append((method, url, sent))
            elif answer.status_code == 422:
                assert isinstance(answer.json()["detail"], str)
    assert not broke
    # Nor is anything kept that breaks a page afterwards.
    after = [p for _, p, params in routes(box, get=True) if "{" not in p]
    assert not [p for p in after if box.get(p).status_code == 500]
