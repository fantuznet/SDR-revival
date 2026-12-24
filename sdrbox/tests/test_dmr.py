"""Recorded DMR checks never reserve a radio or return a payload."""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import dmr, invent


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(Path(__file__).resolve().parents[2]))
    manager = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    panel = dmr.make_extension(None, None, manager)
    app = FastAPI()
    panel.routes(app)
    assert panel.page == "decode" and panel.script == "dmr.js"
    with TestClient(app) as client:
        yield client
    panel.stop()


@pytest.mark.checkout
def test_fixture_and_silent_recording(box, tmp_path):
    scene = box.post("/api/dmr/demo")
    assert scene.status_code == 200, scene.text
    demo = scene.json()
    assert demo["source"] == "synthetic" and demo["dmr"] and demo["colour_code"] == 7
    assert len(demo["slot_syncs"]) == 2 and sum(demo["slot_syncs"]) == demo["sync_count"]
    band = box.post("/api/dmr/networks/demo")
    assert band.status_code == 200, band.text
    band = band.json()
    assert band["ok"] and band["source"] == "synthetic" and band["dmr_channels"] == 6
    assert {c["encryption"] for c in band["channels"]} == {"clear", "mixed", None}

    folder = tmp_path / "recordings"
    folder.mkdir()
    meta = folder / "quiet.sigmf-meta"
    meta.write_text(
        json.dumps(
            {
                "global": {"core:sample_rate": 48000, "core:datatype": "ci8"},
                "captures": [{"core:sample_start": 0, "core:frequency": 438500000}],
            }
        )
    )
    meta.with_suffix(".sigmf-data").write_bytes(bytes(48000))
    name = "recordings/quiet.sigmf-meta"
    assert box.get("/api/dmr/files").json()["files"] == [name]
    scan = box.post("/api/dmr/scan", json={"path": name, "freq": "438.51M"})
    assert scan.status_code == 200, scan.text
    result = scan.json()
    assert result["source"] == "recording" and result["frequency_hz"] == 438510000
    assert not result["dmr"] and result["colour_code"] is None and result["slot_syncs"] == [0, 0]
    quiet = box.post("/api/dmr/networks", json={"path": name})
    assert quiet.status_code == 200, quiet.text
    assert quiet.json()["channels"] == [] and "No DMR found" in quiet.json()["note"]
    wrong = box.post("/api/dmr/scan", json={"path": name, "freq": "144M"})
    assert wrong.status_code == 422 and "12.5 kHz" in wrong.text
    assert box.post("/api/dmr/listen").status_code == 404


def test_bad_inputs_never_start_a_worker(box, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid request reached DSP")

    monkeypatch.setattr(dmr, "sdrdsp_json", unexpected)
    name = "one.sigmf-meta"
    for rel in (
        "../" + name,
        "/" + name,
        "a//" + name,
        ".hidden/" + name,
        "C:/data/" + name,
        "C:\\data\\" + name,
        "a/" * 5 + name,
        "a" * 1024 + name,
        "log.json",
        None,
        [name],
    ):
        for action in ("scan", "networks"):
            assert box.post("/api/dmr/" + action, json={"path": rel}).status_code == 422
    for value in (True, "NaN", "1e300", "9G", -1, "abc", ["123"]):
        assert box.post("/api/dmr/scan", json={"path": name, "freq": value}).status_code == 422
    assert box.post("/api/dmr/scan", json={"path": name, "device": "rtl"}).status_code == 422
    assert box.post("/api/dmr/networks", json={"path": name, "freq": "438M"}).status_code == 422


def test_listing_filters_before_truncating(box, tmp_path, monkeypatch):
    monkeypatch.setattr(invent, "MAX_FILES", 1)
    for name in ("a.sigmf-meta", "b.sigmf-meta", "newer.log"):
        (tmp_path / name).touch()
    reply = box.get("/api/dmr/files").json()
    assert reply["partial"] and len(reply["files"]) == 1
    assert reply["files"][0].endswith(".sigmf-meta")


def test_busy_scan_and_cancel_release_capacity(box, tmp_path, monkeypatch):
    started, finish = threading.Event(), threading.Event()

    def compute(argv, timeout, slot, owner):
        assert timeout == 45 and slot and not owner.is_set()
        if argv == ["dmr-demo"]:
            return {"dmr": True, "source": "synthetic", "slot_syncs": [10, 5]}
        assert argv == ["dmr-scan", str(tmp_path.resolve() / "x.sigmf-meta")]
        started.set()
        assert finish.wait(5)
        raise invent.PanelError("cancelled")

    monkeypatch.setattr(dmr, "sdrdsp_json", compute)
    with ThreadPoolExecutor(1) as executor:
        task = executor.submit(box.post, "/api/dmr/scan", json={"path": "x.sigmf-meta"})
        try:
            assert started.wait(5)
            assert box.post("/api/dmr/demo").status_code == 409
        finally:
            finish.set()
        assert task.result(5).status_code == 499
    assert box.post("/api/dmr/demo").status_code == 200


@pytest.mark.parametrize("error", ["invalid choice: 'dmr-demo'", "sdrdsp is not installed", ""])
def test_mismatched_helper_never_claims_a_result(box, monkeypatch, error):
    def incompatible(*args, **kwargs):
        if error:
            raise invent.PanelError(error)
        return {"dmr": True}

    monkeypatch.setattr(dmr, "sdrdsp_json", incompatible)
    for action in ("demo", "networks/demo"):
        reply = box.post("/api/dmr/" + action)
        assert reply.status_code == 503 and "matching" in reply.text


def test_wideband_scan_gets_more_time(box, tmp_path, monkeypatch):
    def compute(argv, timeout, slot, owner):
        assert argv == ["dmr-networks", str(tmp_path.resolve() / "x.sigmf-meta")]
        assert timeout == 120
        return {"source": "recording", "channels": [], "networks": []}

    monkeypatch.setattr(dmr, "sdrdsp_json", compute)
    assert box.post("/api/dmr/networks", json={"path": "x.sigmf-meta"}).status_code == 200


def test_disconnected_job_holds_capacity_until_reaped(box, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    demo = next(route.endpoint for route in box.app.routes if route.path == "/api/dmr/demo")
    started, cancelled, finish = threading.Event(), threading.Event(), threading.Event()

    def stuck(*args, owner, **kwargs):
        started.set()
        assert owner.wait(5)
        cancelled.set()
        assert finish.wait(5)
        raise invent.PanelError("cancelled")

    monkeypatch.setattr(dmr, "sdrdsp_json", stuck)

    async def scenario():
        request = SimpleNamespace(receive=asyncio.Queue().get)
        task = asyncio.create_task(demo(request))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await asyncio.to_thread(cancelled.wait, 5)
            with pytest.raises(HTTPException) as denied:
                await demo(request)
            assert denied.value.status_code == 409
        finally:
            finish.set()

    asyncio.run(scenario())
