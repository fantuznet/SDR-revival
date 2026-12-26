"""Gadgets panel: bestiary from the message store, hunter catches from hunt.jsonl."""

import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import gadgets

ROOT = Path(__file__).resolve().parents[2]


def _store(path: Path, rows) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, ts REAL, station TEXT, kind TEXT,"
        " ident TEXT, label TEXT, text TEXT, data TEXT)"
    )
    for ts, kind, data in rows:
        con.execute(
            "INSERT INTO messages(ts, station, kind, text, data) VALUES (?, 'ism', ?, '', ?)",
            (ts, kind, json.dumps(data)),
        )
    con.commit()
    con.close()


def _client(tmp_path, with_db=True):
    sys.path.insert(0, str(ROOT))  # sdrdsp lives at the repository root
    now = time.time()
    db = tmp_path / "messages.db"
    if with_db:
        _store(
            db,
            [
                (
                    now - 60,
                    "ism",
                    {"model": "Nexus-TH", "id": 12, "temperature_C": 4.1, "freq": 433.92},
                ),
                (now - 50, "ism", {"model": "Nexus-TH", "id": 99, "temperature_C": 3.0}),
                (now - 40, "ism", {"model": "Schrader-EG53MA4", "id": "ABC", "pressure_kPa": 230}),
                (now - 30, "ism", {"model": "Honeywell-Doorbell", "id": 7, "freq": 868.3}),
                (now - 20, "adsb", {"hex": "abc123"}),
                (now - 90 * 86400, "ism", {"model": "Old-Sensor", "id": 1}),
            ],
        )
    hunt = tmp_path / "hunt"
    hunt.mkdir()
    (hunt / "hunt.jsonl").write_text(
        json.dumps(
            {
                "time": now,
                "freq": 433920000,
                "duration_ms": 12.5,
                "snr_db": 30,
                "summary": "pwm 24 bits",
                "file": "x.sigmf-meta",
            }
        )
        + "\nnot json\n"
    )
    args = SimpleNamespace(db=str(db), hunt_dir=str(hunt), bestiary_salt=str(tmp_path / "salt"))
    ext = gadgets.make_extension(args, None, None)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_panel_shows_bestiary_and_catches(tmp_path):
    ext, c = _client(tmp_path)
    res = c.get("/api/gadgets").json()
    assert res["available"] and res["note"] == ""
    b = res["bestiary"]
    models = {s["model"]: s for s in b["table"]}
    assert set(models) == {
        "Nexus-TH",
        "Schrader-EG53MA4",
        "Honeywell-Doorbell",
    }  # 30 days, ism only
    assert models["Nexus-TH"]["individuals"] == 2 and models["Nexus-TH"]["class"] == "weather"
    assert models["Schrader-EG53MA4"]["class"] == "tyre"
    assert models["Honeywell-Doorbell"]["class"] == "doorbell"
    assert "ABC" not in json.dumps(b) and all("id" not in s for s in b["table"])  # no device IDs
    done = {a["name"] for a in b["achievements"] if a["done"]}
    assert {"First catch", "Tyre whisperer", "Ding dong", "Two bands"} <= done
    assert res["catches"][0]["summary"] == "pwm 24 bits"
    assert ext.script == "gadgets.js"
    assert ext.status() == {"species": 3, "achievements": len(done), "catches": 1}
    # The salt is made once and kept private.
    salt = (tmp_path / "salt").read_text().strip()
    assert len(salt) == 32 and gadgets.salt(tmp_path / "salt") == salt
    assert oct((tmp_path / "salt").stat().st_mode & 0o777) == "0o600"


def test_panel_without_store_or_sdrdsp(tmp_path, monkeypatch):
    _, c = _client(tmp_path, with_db=False)
    res = c.get("/api/gadgets").json()
    assert res["bestiary"]["species"] == 0 and "no message store" in res["note"]
    monkeypatch.setattr(gadgets, "_modules", lambda: None)
    other = tmp_path / "other"
    other.mkdir()
    ext, c = _client(other)
    res = c.get("/api/gadgets").json()
    assert not res["available"] and "sdrdsp" in res["why"]
    assert ext.status() is None


def test_damaged_store_does_not_break_the_page(tmp_path):
    _, c = _client(tmp_path, with_db=False)
    (tmp_path / "messages.db").write_text("not a database")
    res = c.get("/api/gadgets").json()
    assert res["available"] and "unreadable" in res["note"]


def test_salt_survives_a_read_only_place(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        assert len(gadgets.salt(ro / "sub" / "salt")) == 32
    finally:
        ro.chmod(0o700)
