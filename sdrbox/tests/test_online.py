"""What the box asks online by itself, and the switch that stops it (online.py)."""

import io
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.cli import main

from sdrbox import basemap, fleet, hamfeed, online, satpass, satplan

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "FOLDER", tmp_path / "online")
    return tmp_path / "online"


def run(*argv):
    out = io.StringIO()
    return main(["online", *argv], out), out.getvalue()


def answer(tag="v9.1.0", **more):
    return lambda url: json.dumps(
        {"tag_name": tag, "published_at": "2027-01-02T03:04:05Z", **more}
    ).encode()


def refused(*_a, **_k):
    raise AssertionError("asked online")


def test_the_command(folder):
    code, text = run()
    assert code == 0 and "about 1 km" in text and "not asked for" in text
    assert run("off")[0] == 0 and online.off()
    code, text = run()
    assert code == 0 and text.startswith("Nothing goes online by itself")
    assert run("on")[0] == 0 and not online.off()
    assert run("releases")[0] == 2
    assert run("releases", "on")[0] == 0 and online.releases_wanted()
    run("off")
    assert not online.releases_wanted()  # the large switch wins
    run("on")
    assert online.releases_wanted()  # and forgets nothing


def test_a_switch_that_cannot_be_saved_says_so(folder):
    folder.write_text("a file, where the folder should be")
    code, text = run("off")
    assert code == 1 and text.startswith("error: ") and "Traceback" not in text


def test_nobody_is_asked_once_it_is_off(tmp_path, monkeypatch):
    run("off")
    monkeypatch.setattr("urllib.request.urlopen", refused)
    with pytest.raises(OSError, match="sdrbox online on"):
        satpass._http_get("https://celestrak.org/x")
    with pytest.raises(online.Offline):
        satplan._fetch_reports()
    tiles = basemap.TileSource("https://tile.example/{z}/{x}/{y}.png", tmp_path / "tiles")
    assert tiles.get(3, 1, 1) is None and tiles.describe()["offline"]
    args = SimpleNamespace(rfmap_dir=str(tmp_path / "rfmap"))
    feed = hamfeed.Directory(args, SimpleNamespace(settings=SimpleNamespace(location=(46, 7))))
    assert feed.offline and not feed.status()["available"]
    run("on")
    assert not feed.offline  # without a restart


def test_the_weather_service_does_not_learn_the_house():
    from sdrdsp import localwx

    url = localwx.url(46.123456, 7.654321)
    assert "latitude=46.12&" in url and "longitude=7.65&" in url


def test_the_newest_version(monkeypatch):
    known = online.ask_release(answer())
    assert known["version"] == "9.1.0" and online.release() == known
    assert online.newest() == "9.1.0"
    with monkeypatch.context() as m:
        m.setattr(online, "ask_release", lambda: known)
        code, text = run("check")
    assert code == 0 and "9.1.0 is out (2027-01-02)" in text
    online.ask_release(answer("v0.0.1"))
    assert online.newest() is None


@pytest.mark.parametrize(
    "data", [b"", b"[]", b"{}", b'{"tag_name": "v1<b>"}', b'{"tag_name": 5}', b" " * (2 << 20)]
)
def test_an_answer_that_names_no_version(data, folder):
    with pytest.raises(ValueError):
        online.ask_release(lambda url: data)
    folder.mkdir()
    (folder / "release.json").write_bytes(data[:5000])
    assert online.release() is None and online.newest() is None


def test_a_new_version_is_asked_for_once_a_day_and_only_when_wanted():
    now, asked = [time.time()], []

    def ask():
        asked.append(now[0])
        if len(asked) == 2:
            raise OSError("no network")
        online.ask_release(answer())

    w = online.Watcher(ask, lambda: now[0])
    w.look()
    assert not asked  # off by default
    run("releases", "on")
    w.look()
    w.look()
    assert len(asked) == 1
    now[0] += online.DAY + 60
    w.look()
    assert w.error == "no network"
    now[0] += 600
    w.look()
    assert len(asked) == 2  # not again and again
    now[0] += online.RETRY
    w.look()
    assert len(asked) == 3 and w.error is None


def test_the_dashboard(monkeypatch):
    monkeypatch.setattr(online, "ask_release", refused)

    def client(**args):
        ext = online.make_extension(SimpleNamespace(**args), None, None)
        app = FastAPI()
        ext.routes(app)
        ext.start()  # asks nobody, as nobody wants it
        ext.stop()
        return TestClient(app)

    for args in ({"simulate": "demo", "allow_edit": True}, {"allow_edit": False}):
        c = client(**args)
        assert not c.get("/api/online").json()["editable"]
        assert c.post("/api/online", json={"offline": True}).status_code == 403
    c = client(simulate=None, allow_edit=True)
    got = c.get("/api/online").json()
    assert got["offline"] is got["releases"] is False and got["newest"] is None
    assert len(got["services"]) == len(online.SERVICES)
    assert c.post("/api/online", json={"offline": True}).json()["offline"] and online.off()
    for bad in ({}, {"offline": "yes"}, {"offline": True, "x": True}, {"releases": None}):
        assert c.post("/api/online", json=bad).status_code == 422
    assert online.off() and not (online.FOLDER / "releases").exists()


def test_the_fleet_page_names_the_boxes_with_an_older_version(monkeypatch):
    report = {"host": "pc", "started": 0, "decodes": [], "version": "x"}
    f = fleet.Fleet([], SimpleNamespace(report=lambda: report))
    assert f.page()["boxes"][0]["newest"] is None
    online.ask_release(answer())
    assert f.page()["boxes"][0]["newest"] == "9.1.0"


def test_the_page_and_the_setup_program_name_every_service():
    page = (REPO / "docs/privacy.md").read_text(encoding="utf-8")
    for s in online.SERVICES + online.CHOSEN:
        assert "| " + " | ".join(s) + " |" in page
    setup = " ".join((REPO / "packaging/windows/online.txt").read_text(encoding="utf-8").split())
    for s in online.SERVICES:
        assert f"{s.what} ({s.who}). They learn: {s.sent.replace('`', '')}." in setup
    mark = re.search(
        r"Personal \+ '([^']+offline)'", (REPO / "packaging/windows/setup.iss").read_text()
    )
    assert mark[1].replace("\\", "/") == "/var/lib/sdrbox/online/offline"
