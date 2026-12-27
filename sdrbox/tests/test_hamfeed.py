"""One local directory, bounded downloads and opt-in daily updates."""

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import hamfeed, rfmap

API = "/api/rfmap/hearham"
SITE = dict(name="TEST-A", lat=46.51, lon=7.01, freq=145625000, mode="FM")


def panel(folder, location=(46.5, 7), demo=False, **kw):
    manager = SimpleNamespace(settings=SimpleNamespace(location=location, demo=demo))
    ext = rfmap.make_extension(SimpleNamespace(rfmap_dir=str(folder), **kw), None, manager)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_control_download_persistence_and_forget(tmp_path, monkeypatch):
    calls = []

    def fetch(command, timeout, *, slot):
        assert command == ["rfmap-hearham"] and timeout == 45
        calls.append(command)
        return {"sites": [SITE]}

    monkeypatch.setattr(hamfeed, "sdrdsp_json", fetch)
    ext, client = panel(tmp_path)
    manual = tmp_path / "repeaters.json"
    manual.write_bytes(b"[]")
    assert client.get(API).json()["available"]
    assert client.post(API + "?action=daily").status_code == 422
    assert not calls
    downloaded = client.post(API + "?action=refresh").json()
    assert downloaded["updated"] and not downloaded["enabled"]
    assert ext.directory.generation == 1
    res = client.post(API + "?action=refresh")
    assert res.status_code == 429 and 0 < int(res.headers["Retry-After"]) <= 3600
    assert client.post(API + "?action=enable").json()["enabled"]
    assert len(calls) == 1
    _, client = panel(tmp_path)
    assert client.get(API).json()["enabled"]
    assert client.post(API + "?action=refresh").status_code == 429
    assert not client.post(API + "?action=disable").json()["enabled"]
    assert json.loads((tmp_path / "hearham.json").read_text()) == [SITE]
    assert client.post(API + "?action=enable").json()["enabled"]
    cleared = client.post(API + "?action=forget").json()
    assert not cleared["enabled"] and not cleared["updated"]
    assert list(tmp_path.iterdir()) == [manual] and len(calls) == 1


@pytest.mark.parametrize(
    "settings",
    [
        {"location": None},
        {"spacewx_offline": True},
        {"spacewx_from_dir": "/fixture"},
        {"demo": True},
        {"simulate": "fixture.yml"},
    ],
)
def test_blocked_modes_do_not_fetch_but_can_stop(tmp_path, monkeypatch, settings):
    monkeypatch.setattr(hamfeed, "sdrdsp_json", lambda *a, **kw: pytest.fail("unexpected network"))
    (tmp_path / "hearham.auto").write_bytes(b"daily\n")
    ext, client = panel(tmp_path, **settings)
    ext.start()
    try:
        status = client.get(API).json()
        assert not status["available"] and status["reason"] and status["enabled"]
        for action in ("enable", "refresh"):
            assert client.post(API + "?action=" + action).status_code == 403
        assert not client.post(API + "?action=disable").json()["enabled"]
    finally:
        ext.stop()
    assert not ext.directory._thread or not ext.directory._thread.is_alive()


@pytest.mark.parametrize("error", ["timeout", "no sites", "too many", "too big", "disk"])
def test_failed_refresh_keeps_previous_snapshot_and_backs_off(tmp_path, monkeypatch, error):
    path = tmp_path / "hearham.json"
    old = json.dumps([SITE]).encode()
    path.write_bytes(old)
    os.utime(path, (100, 100))

    def download(*args, **kwargs):
        if error == "timeout":
            raise hamfeed.PanelError("timed out")
        return {"sites": [] if error == "no sites" else [SITE]}

    def disk(*_args):
        raise OSError("full")

    monkeypatch.setattr(hamfeed, "sdrdsp_json", download)
    if error == "too big":
        monkeypatch.setattr(hamfeed, "MAX_BYTES", 8)
    elif error == "too many":
        monkeypatch.setattr(hamfeed, "MAX_ROWS", 0)
    elif error == "disk":
        monkeypatch.setattr(hamfeed.fileio, "replace", disk)
    ext, client = panel(tmp_path)
    assert client.post(API + "?action=enable").status_code == 502
    info = client.get(API).json()
    assert info["error"] and not info["busy"] and not info["enabled"]
    assert info["retry_after"] and ext.directory.generation == 0
    assert not info["fresh"]
    assert client.post(API + "?action=enable").status_code == 429
    assert client.post(API + "?action=refresh").status_code == 429
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == old


def test_daily_on_move_and_stop_during_download(tmp_path, monkeypatch):
    entered = threading.Event()
    cancelled = threading.Event()

    def fetch(argv, timeout, *, slot):
        entered.set()
        assert cancelled.wait(5)
        return {"sites": [SITE]}

    (tmp_path / "hearham.auto").write_bytes(b"daily\n")
    ext, client = panel(tmp_path, location=None)
    directory = ext.directory
    monkeypatch.setattr(hamfeed, "sdrdsp_json", fetch)
    monkeypatch.setattr(directory._slot, "cancel", cancelled.set)
    ext.start()
    try:
        assert not entered.is_set()
        directory.manager.settings.location = (46.5, 7)
        directory.wake()
        assert entered.wait(5)
        assert client.get(API).json()["busy"]
        assert client.post(API + "?action=refresh").status_code == 409
    finally:
        ext.stop()
    assert not directory._thread.is_alive()
    assert not directory.status()["busy"]
    assert not (tmp_path / "hearham.json").exists()


def test_stale_cache_automatically_refreshes_without_browser(tmp_path, monkeypatch):
    path = tmp_path / "hearham.json"
    path.write_text("[]")
    os.utime(path, (100, 100))
    (tmp_path / "hearham.auto").write_bytes(b"daily\n")
    calls = []

    def fetch(*_args, **_kwargs):
        calls.append(True)
        return {"sites": [SITE]}

    monkeypatch.setattr(hamfeed, "sdrdsp_json", fetch)
    ext, client = panel(tmp_path)
    ext.start()
    try:
        deadline = time.monotonic() + 5
        while not ext.directory.generation or ext.directory.status()["busy"]:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert json.loads(path.read_text()) == [SITE]
        assert client.get(API).json()["enabled"]
        ext.directory.apply("daily")
        assert calls == [True]
    finally:
        ext.stop()


@pytest.mark.parametrize("flag", [b"", b"off", b"daily\nextra"])
def test_only_an_explicit_preference_can_schedule_downloads(tmp_path, flag):
    (tmp_path / "hearham.auto").write_bytes(flag)
    ext, _ = panel(tmp_path)
    assert not ext.directory.status()["enabled"]


def test_each_directory_has_its_own_files_and_worker(tmp_path, monkeypatch):
    asked = []

    def fetch(command, timeout, *, slot):
        asked.append(command)
        return {"sites": [SITE]}

    monkeypatch.setattr(hamfeed, "sdrdsp_json", fetch)
    ext, client = panel(tmp_path)
    assert client.post("/api/rfmap/oevsv?action=enable").json()["enabled"]
    assert asked == [["rfmap-oevsv"]]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["oevsv.auto", "oevsv.json"]
    world = client.get(API).json()
    assert not world["enabled"] and not world["updated"] and not world["retry_after"]
    assert client.post(API + "?action=refresh").json()["updated"]
    assert client.post("/api/rfmap/oevsv?action=forget").json()["updated"] is None
    assert [p.name for p in tmp_path.iterdir()] == ["hearham.json"]
    assert {d.generation for d in ext.directories.values()} == {1, 2}
    assert client.get("/api/rfmap/other").status_code == 404
