"""Radio log panel: WSPR and APRS logs from the decoders, served to the dashboard."""

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import cli, extensions, radiolog

ROOT = Path(__file__).resolve().parents[2]

WSPR = """\
261214 0102  -12  0.2   14.097104  0  K1ABC FN42 37
261214 0104  -25  0.1    7.040123  0  DL1XY JO62 23
garbage line
"""
APRS = """\
[0.5] N0CALL-9>APRS,WIDE1-1:!4632.16N/00702.35E>Driving
N0WX>APRS,RELAY*,WIDE2-1:@141200z4631.08N/00650.59E_220/004g010t041r000p012h85b10132
"""


def _client(tmp_path, **kw):
    sys.path.insert(0, str(ROOT))  # sdrdsp lives at the repository root
    (tmp_path / "wspr.txt").write_text(WSPR)
    (tmp_path / "aprs.log").write_text(APRS)
    args = SimpleNamespace(
        wspr_log=str(tmp_path / "wspr.txt"),
        aprs_log=str(tmp_path / "aprs.log"),
        wspr_locator=kw.get("locator", "JN18"),
        radio_home=kw.get("home", "46.5:7.0"),
    )
    ext = radiolog.make_extension(args, None, None)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_panel_serves_wspr_and_aprs(tmp_path):
    ext, c = _client(tmp_path)
    res = c.get("/api/radiolog").json()
    assert res["available"]
    assert res["wspr"]["spots"] == 2
    assert set(res["wspr"]["bands"]) == {"20m", "40m"}
    assert res["wspr"]["recent"][0]["call"] == "DL1XY" and res["wspr"]["recent"][0]["km"] > 0
    calls = {s["call"]: s for s in res["aprs"]["table"]}
    assert calls["N0WX"]["weather"]["temp_c"] == 5.0 and calls["N0WX"]["digipeated"] == 1
    assert 4 < calls["N0CALL-9"]["km"] < 6
    assert ext.status() == {"wspr_spots": 2, "aprs_stations": 2}
    assert ext.script == "radiolog.js"
    # cached until the file changes
    assert c.get("/api/radiolog").json()["wspr"]["spots"] == 2
    with (tmp_path / "wspr.txt").open("a") as f:
        f.write("261214 0106  -5  0.0   14.097150  0  K1ABC FN42 37\n")
    import os

    os.utime(tmp_path / "wspr.txt", (1, 2))
    assert c.get("/api/radiolog").json()["wspr"]["spots"] == 3


def test_panel_without_locator_home_or_logs(tmp_path):
    ext, c = _client(tmp_path, locator="", home="")
    res = c.get("/api/radiolog").json()
    assert res["wspr"]["bands"] == {} and res["wspr"]["recent"][0]["km"] is None
    assert "km" not in res["aprs"]["table"][0]
    (tmp_path / "wspr.txt").unlink()
    (tmp_path / "aprs.log").unlink()
    ext._cache.clear()
    res = c.get("/api/radiolog").json()
    assert res["wspr"] is None and res["aprs"] is None
    assert ext.status() is None


def test_panel_without_sdrdsp(tmp_path, monkeypatch):
    ext, c = _client(tmp_path)
    monkeypatch.setattr(radiolog, "_modules", lambda: None)
    res = c.get("/api/radiolog").json()
    assert res == {
        "available": False,
        "why": "Install the sdrdsp package to decode WSPR and APRS logs.",
    }
    assert ext.status() is None


def test_tail_reads_only_the_end(tmp_path):
    p = tmp_path / "big.log"
    p.write_text("".join(f"line {i}\n" for i in range(1000)))
    lines = radiolog.tail_lines(p, limit=100)
    assert lines[-1] == "line 999" and len(lines) < 20 and lines[0].startswith("line ")
    assert radiolog.tail_lines(tmp_path / "missing") == []

    sparse = tmp_path / "sparse.log"
    with sparse.open("wb") as fh:
        fh.seek(1024 * 1024 * 1024)
        fh.write(b"old-part\nnewest\n")
    # The bounded window begins in the sparse prefix, so its first partial
    # record is deliberately discarded.
    assert radiolog.tail_lines(sparse, limit=32) == ["newest"]

    link = tmp_path / "linked.log"
    link.symlink_to(p)
    assert radiolog.tail_lines(link) == []
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "decoder.fifo"
        os.mkfifo(fifo)
        assert stat.S_ISFIFO(fifo.stat().st_mode)
        assert radiolog.tail_lines(fifo) == []


def test_registered_and_serve_args():
    assert "sdrbox.radiolog" in extensions.FEATURES
    args = cli.build_parser().parse_args(["serve"])
    assert args.wspr_log == str(radiolog.WSPR_LOG) and args.radio_home == ""
