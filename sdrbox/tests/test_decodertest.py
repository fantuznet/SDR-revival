"""The decoder test: run every reader on a recording, keep a baseline, flag what got worse."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import decodertest


def _ext(tmp_path, demo=False):
    settings = SimpleNamespace(data_dir=tmp_path, demo=demo)
    manager = SimpleNamespace(settings=settings, config=SimpleNamespace(sections={}))
    return decodertest.DecoderTest(manager, manager.config)


def _client(ext):
    app = FastAPI()
    ext.routes(app)
    return TestClient(app)


def _recording(base):
    """A short, real DMR scene written as a SigMF recording."""
    from sdrdsp import sigmf_io
    from sdrdsp.inventions import trunk_id

    iq, rate = trunk_id.simulate("dmr", seed=1, seconds=0.6)
    sigmf_io.write_samples(base, iq, rate, 439.1e6, "ci16_le")


# -- the numbers a result is judged by ------------------------------------------------------


def test_summarise_pulls_counts_and_shares():
    dmr = {
        "dmr_channels": 2,
        "networks": [{}],
        "channels": [{"read_share": 0.9}, {"readable_share": 0.5}],
    }
    assert decodertest.summarise("dmr", dmr) == {"decoded": 2, "networks": 1, "read_share": 0.5}
    tp = {
        "tetrapol_carriers": 3,
        "networks": [{}, {}],
        "carriers": [{"frames": 100, "frames_read": 80}],
    }
    assert decodertest.summarise("tetrapol", tp) == {"decoded": 3, "networks": 2, "read_share": 0.8}
    ti = {"result": {"system": "DMR (TDMA, one slot active)", "confidence": "high"}}
    assert decodertest.summarise("trunk_id", ti)["system"].startswith("DMR")


def test_compare_flags_only_what_got_worse():
    base = {
        "when": 1.0,
        "readers": {
            "trunk_id": {"system": "DMR (TDMA)", "confidence": "high"},
            "dmr": {"decoded": 6, "networks": 1, "read_share": 0.9},
            "tetra": {"decoded": 3, "networks": 2, "read_share": 0.8},
            "tetrapol": {"decoded": 4, "networks": 2, "read_share": 1.0},
        },
    }
    worse = {
        "readers": {
            "trunk_id": {"system": "unclear", "confidence": "low"},  # named something else
            "dmr": {"decoded": 4, "networks": 1, "read_share": 0.9},  # fewer decoded
            "tetra": {"decoded": 3, "networks": 2, "read_share": 0.7},  # read share dropped 0.1
            "tetrapol": {"decoded": 4, "networks": 2, "read_share": 1.0},  # unchanged
        }
    }
    got = decodertest.compare(base, worse)
    assert got["regressed"] is True
    assert got["readers"]["trunk_id"]["worse"]
    assert got["readers"]["dmr"]["worse"]
    assert got["readers"]["tetra"]["worse"]
    assert got["readers"]["tetrapol"]["worse"] == []
    # A result equal to the baseline is not a regression, and a tiny share wobble is tolerated.
    assert decodertest.compare(base, base)["regressed"] is False
    nearly = {
        "readers": {**base["readers"], "tetra": {"decoded": 3, "networks": 2, "read_share": 0.77}}
    }
    assert decodertest.compare(base, nearly)["regressed"] is False


# -- running on a recording -----------------------------------------------------------------


def test_run_save_and_compare(tmp_path):
    _recording(tmp_path / "recordings" / "dmr")
    client = _client(_ext(tmp_path))

    listing = client.get("/api/decodertest").json()
    assert listing["files"] == ["recordings/dmr.sigmf-meta"]
    assert listing["saved"] == []
    rel = listing["files"][0]

    first = client.post("/api/decodertest/run", json={"path": rel})
    assert first.status_code == 200
    body = first.json()
    assert body["readers"]["trunk_id"]["system"].startswith("DMR")
    assert "comparison" not in body  # nothing saved yet

    saved = client.post("/api/decodertest/save", json={"path": rel})
    assert saved.status_code == 200 and saved.json()["saved"] is True
    assert client.get("/api/decodertest").json()["saved"] == [rel]

    again = client.post("/api/decodertest/run", json={"path": rel})
    comp = again.json()["comparison"]
    assert comp["regressed"] is False


def test_run_refuses_a_path_outside_the_folder(tmp_path):
    client = _client(_ext(tmp_path))
    assert (
        client.post("/api/decodertest/run", json={"path": "../secrets.sigmf-meta"}).status_code
        == 422
    )
    assert client.post("/api/decodertest/run", json={"path": "nope.sigmf-meta"}).status_code == 422


def test_demo_runs_every_reader(tmp_path):
    client = _client(_ext(tmp_path, demo=True))
    readers = client.post("/api/decodertest/demo").json()["readers"]
    assert set(readers) == {"trunk_id", "dmr", "tetra", "tetrapol"}
    assert readers["dmr"]["decoded"] >= 1
    assert readers["tetrapol"]["decoded"] >= 1
    assert "DMR" in readers["trunk_id"]["system"]
