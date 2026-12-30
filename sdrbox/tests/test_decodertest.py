"""The decoder test: run every reader on a recording, keep a baseline, flag what got worse."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import decodertest


@pytest.fixture(autouse=True)
def this_python(monkeypatch):
    """The readers need numpy, which the system's Python may not have."""
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(Path(__file__).resolve().parents[2]))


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


def test_a_reader_that_now_errors_counts_as_worse():
    base = {"when": 1.0, "readers": {"dmr": {"decoded": 6, "networks": 1, "read_share": 0.9}}}
    now = {"readers": {"dmr": {"error": "the panel crashed"}}}
    got = decodertest.compare(base, now)
    assert got["regressed"] is True
    assert got["readers"]["dmr"]["checked"] is True and got["readers"]["dmr"]["worse"]
    # A reader that errored when the baseline was saved cannot be compared: not checked,
    # and not counted a regression if it now reads fine.
    base2 = {"when": 1.0, "readers": {"dmr": {"error": "was broken then"}}}
    now2 = {"readers": {"dmr": {"decoded": 6, "networks": 1, "read_share": 0.9}}}
    g2 = decodertest.compare(base2, now2)
    assert g2["readers"]["dmr"]["checked"] is False and g2["regressed"] is False


# -- baselines ------------------------------------------------------------------------------


def test_similar_recording_names_do_not_share_a_baseline(tmp_path):
    t = decodertest.Tester(tmp_path)
    assert t._baseline_path("a/b.sigmf-meta") != t._baseline_path("a_b.sigmf-meta")
    t.save("a/b.sigmf-meta", {"recording": "a/b.sigmf-meta", "when": 1.0, "readers": {}})
    assert t.expected("a/b.sigmf-meta")["recording"] == "a/b.sigmf-meta"
    assert t.expected("a_b.sigmf-meta") is None  # does not pick up the other name's baseline


def test_a_baseline_that_is_not_an_object_is_ignored(tmp_path):
    t = decodertest.Tester(tmp_path)
    t.tests.mkdir(parents=True, exist_ok=True)
    t._baseline_path("x.sigmf-meta").write_text("[1, 2, 3]", "utf-8")  # a list, not an object
    assert t.expected("x.sigmf-meta") is None  # no AttributeError
    assert t.saved() == set()  # saved() tolerates it too


# -- cancellation ---------------------------------------------------------------------------


def test_cancel_aborts_the_whole_run_and_a_later_run_is_clean(tmp_path):
    _recording(tmp_path / "recordings" / "dmr")
    t = decodertest.Tester(tmp_path)
    heads = []

    def cancel_after_first(head, full):
        heads.append(head)
        t.cancel()  # a cancel arrives while the first reader is running
        return {"error": "cancelled"}

    t._reader = cancel_after_first
    with pytest.raises(decodertest.PanelError):
        t.run("recordings/dmr.sigmf-meta")
    assert len(heads) == 1  # it did not start the next reader

    # A later run clears the cancel and goes through every reader.
    heads.clear()
    t._reader = lambda head, full: {"result": {}}
    out = t.run("recordings/dmr.sigmf-meta")
    assert set(out["readers"]) == {"trunk_id", "dmr", "tetra", "tetrapol"}


def test_save_reports_a_reader_that_could_not_run(tmp_path):
    _recording(tmp_path / "recordings" / "dmr")
    ext = _ext(tmp_path)

    def one_reader_errors(head, full):
        return {"error": "boom"} if head == ["tetra-scan"] else {"result": {}}

    ext.tester._reader = one_reader_errors
    client = _client(ext)
    saved = client.post("/api/decodertest/save", json={"path": "recordings/dmr.sigmf-meta"}).json()
    assert saved["saved"] is True and saved["has_errors"] is True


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
    long = client.post("/api/decodertest/save", json={"path": "x" * 5000 + ".sigmf-meta"})
    # Windows calls so long a name one that does not exist.
    assert long.status_code == 422 and re.search("cannot read|file in", long.json()["detail"])


def test_demo_runs_every_reader(tmp_path):
    client = _client(_ext(tmp_path, demo=True))
    readers = client.post("/api/decodertest/demo").json()["readers"]
    assert set(readers) == {"trunk_id", "dmr", "tetra", "tetrapol"}
    assert readers["dmr"]["decoded"] >= 1
    assert readers["tetrapol"]["decoded"] >= 1
    assert "DMR" in readers["trunk_id"]["system"]
