"""Recorded satellite passes: reduced, decoded and listed, with a stand-in for SatDump."""

import contextlib
import json
import os
import struct
import sys
import textwrap
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.cli import main as cli
from sdrbox.satpictures import Decode, Decoder, PictureError, Worker

from sdrbox import satpictures

pytest.importorskip("numpy")  # sdrdsp reduce needs it

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 26, 3, 40, 10, tzinfo=UTC)
METEOR = Decode("meteor_m2-x_lrpt")

# What SatDump 1.2.2 leaves behind, with and without a signal. Its text ends
# with "Done! Goodbye" either way.
FAKE = """
import json, os, struct, sys, zlib
from pathlib import Path

here = Path(__file__).parent
(here / "calls").open("a").write(json.dumps(sys.argv[1:]) + "\\n")
out = Path(sys.argv[4])
mode = (here / "mode").read_text()
if mode == "crash":
    print("\\x1b[31mterminate called after throwing an instance\\x1b[0m", file=sys.stderr)
    sys.exit(134)
if mode.startswith("frames"):
    (out / "x.cadu").write_bytes(bytes(100 * 1024))
    print("No Ephemeris or TLE", file=sys.stderr)
    sys.exit(134)
(out / "MSU-MR").mkdir()
(out / "meteor_m2-x_lrpt.cadu").write_bytes(b"\\0" * (753 * 1024 if mode == "good" else 0))
if mode == "good":
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    png = b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(b"\\0" * 15)) + chunk(b"IEND", b"")
    for name in ("MSU-MR-1", "msu_mr_rgb_MCIR", "msu_mr_rgb_MCIR_corrected_map",
                 "msu_mr_rgb_AVHRR_221_False_Color_corrected",
                 "msu_mr_3.9_um_Shortwave_IR_(Uncalibrated)_corrected"):
        (out / "MSU-MR" / f"{name}.png").write_bytes(png)
print("(I) Done! Goodbye")
"""


def recording(data: Path, name="iq/2026-12-26/20261226T034010Z_airspy_137.9000MHz_meteor-m2-4",
              rate=2.5e6, seconds=0.1, age=0.0, **fields) -> Path:  # fmt: skip
    base = data / name
    base.parent.mkdir(parents=True, exist_ok=True)
    stamp = base.name[:16]
    at = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ") if satpictures.STAMP.match(base.name) else START
    samples = Path(f"{base}.sigmf-data")
    samples.write_bytes(os.urandom(int(rate * seconds) * 4))
    meta = Path(f"{base}.sigmf-meta")
    meta.write_text(json.dumps({
        "global": {"core:datatype": "ci16_le", "core:sample_rate": rate,
                   "core:version": "1.2.0", **fields},
        "captures": [{"core:sample_start": 0, "core:frequency": 137.9e6,
                      "core:datetime": f"{at:%Y-%m-%dT%H:%M:%SZ}"}],
        "annotations": [],
    }))  # fmt: skip
    for path in (samples, meta):
        os.utime(path, (time.time() - age,) * 2)
    return meta


@pytest.fixture
def box(tmp_path):
    """A decoder whose SatDump is a small Python program."""
    fake = tmp_path / "satdump"
    fake.mkdir()
    (fake / "fake.py").write_text(textwrap.dedent(FAKE))
    (fake / "mode").write_text("good")

    class Fake(Decoder):
        def _run(self, argv, *more, **options):
            if argv[0] == "satdump":
                argv = [sys.executable, str(fake / "fake.py"), *argv[1:]]
            return super()._run(argv, *more, **options)

    data = tmp_path / "data"
    decoder = Fake(data, sys.executable, ROOT, program=lambda: "satdump")
    return SimpleNamespace(
        data=data,
        decoder=decoder,
        mode=lambda text: (fake / "mode").write_text(text),
        calls=lambda: [json.loads(x) for x in (fake / "calls").read_text().splitlines()],
    )


def test_which_passes_are_decoded():
    for name in ("METEOR-M2-3", "METEOR-M2 4", "Meteor-M 2-4"):
        assert satpictures.parse(None, name) == METEOR
    assert satpictures.parse(None, "ISS (ZARYA)") is None
    assert satpictures.parse(False, "METEOR-M2-4") is None
    got = satpictures.parse({"freq": "137.1M", "width": "150k", "keep": "reduced"}, "METEOR-M2-3")
    assert got == Decode("meteor_m2-x_lrpt", 137.1e6, 150e3, "reduced")
    assert satpictures.parse({"pipeline": "noaa_apt"}, "NOAA 19").pipeline == "noaa_apt"
    for bad in (True, {}, {"pipeline": "a b"}, "yes", {"keep": "none"}, {"rate": 1}):
        with pytest.raises(PictureError):
            satpictures.parse(bad, "ISS (ZARYA)")
    with pytest.raises(PictureError):
        satpictures.parse({"width": "10"}, "METEOR-M2-3")


def test_a_pass_becomes_pictures(box):
    meta = recording(box.data)
    note = box.decoder.add(meta, METEOR, "METEOR-M2-4", max_elevation=29.0)
    assert note["state"] == "waiting" and note["id"] == "20261226T034010Z_meteor-m2-4"
    got = box.decoder.decode(note)
    assert got["state"] == "done", got
    assert got["frames"] == 753 and got["max_elevation"] == 29.0
    # SatDump gets the channel alone at the reduced rate, never the full recording.
    (call,) = box.calls()
    assert call[:2] == ["meteor_m2-x_lrpt", "baseband"]
    assert call[4:] == ["--samplerate", "250000", "--baseband_format", "cs16"]
    # Finished pictures come first and carry names a person can read.
    assert [p["title"] for p in got["pictures"]] == [
        "MCIR corrected map",
        "AVHRR 221 False Color corrected",
        "MCIR",
        "3.9 um Shortwave IR (Uncalibrated) corrected",
        "MSU-MR-1",
    ]
    assert (got["pictures"][0]["width"], got["pictures"][0]["height"]) == (4, 3)
    folder = box.decoder.folder(got["id"])
    assert sorted(p.name for p in folder.iterdir()) == ["pass.json", "satdump", "satdump.log"]
    assert json.loads((folder / "pass.json").read_text()) == got == box.decoder.passes()[0]
    assert meta.is_file() and meta.with_suffix(".sigmf-data").is_file()  # nothing is deleted
    assert box.decoder.picture(got["id"], 0).name == "msu_mr_rgb_MCIR_corrected_map.png"
    for rid, number in ((got["id"], 5), (got["id"], -1), ("../x", 0), ("20261226T000000Z_x", 0)):
        with pytest.raises(PictureError):
            box.decoder.picture(rid, number)
    for rid in ("", "..", "/etc", "20261226T000000Z_a/..", "20261226T000000Z_a\n"):
        with pytest.raises(PictureError):
            box.decoder.folder(rid)


@pytest.mark.parametrize("found", [True, False])
def test_the_satellite_is_kept_in_the_middle(box, monkeypatch, found):
    asked = []
    real = type(box.decoder)._run

    def run(self, argv, *more, **options):
        asked.append(argv)
        got, words = real(self, argv, *more, **options)
        if found and "reduce" in argv:
            said = json.loads(got.stdout) | {"followed": {"baud": 72e3}}
            got = SimpleNamespace(returncode=0, stdout=json.dumps(said))
        return got, words

    monkeypatch.setattr(type(box.decoder), "_run", run)
    got = box.decoder.decode(box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4"))
    assert got["state"] == "done" and asked[0][-2:] == ["--follow", "72000"]
    # Held in place only when it is in the middle: else SatDump would find nothing.
    assert (box.calls()[0][-2:] == ["--costas_max_offset", "1"]) is found


def test_an_unknown_signal_is_only_cut_out(box):
    other = recording(box.data, "iq/2026-12-26/20261226T050000Z_airspy_137.1000MHz_other")
    got = box.decoder.decode(box.decoder.add(other, Decode("other_lrpt"), "OTHER"))
    assert got["state"] == "done" and "--costas_max_offset" not in box.calls()[0]


def test_a_list_changed_by_hand_opens_no_other_file(box):
    note = box.decoder.decode(box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4"))
    outside = box.data / "secret.png"
    outside.write_bytes(b"x")
    note["pictures"][0]["file"] = "../../../secret.png"
    satpictures._write(box.decoder.folder(note["id"]), note)
    with pytest.raises(PictureError):
        box.decoder.picture(note["id"], 0)


def test_a_weak_pass_says_so(box):
    """SatDump prints "Done!" without a frame too: its files tell the truth."""
    box.mode("weak")
    got = box.decoder.decode(box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4"))
    assert (got["state"], got["frames"], got["pictures"]) == ("empty", 0, [])
    said = satpictures.summary(got)
    assert said.startswith("no picture, 0 frames. If the next passes") and "137.1 MHz" in said


def test_failures_keep_the_recording_and_older_pictures(box):
    meta = recording(box.data)
    note = box.decoder.decode(box.decoder.add(meta, METEOR, "METEOR-M2-4"))
    box.mode("crash")
    got = box.decoder.decode(note)
    assert got["state"] == "failed" and "134: terminate called" in got["error"]
    assert "\x1b" not in got["error"]
    assert box.decoder.picture(note["id"], 0).is_file()
    # Reduction refused: the reason is sdrdsp's own.
    how = Decode("meteor_m2-x_lrpt", freq=150e6)
    got = box.decoder.decode(box.decoder.add(meta, how, "METEOR-M2-4"))
    assert "outside the recording" in got["error"]
    # No SatDump.
    bare = Decoder(box.data, sys.executable, ROOT, program=lambda: None)
    got = bare.decode(bare.add(meta, METEOR, "METEOR-M2-4"))
    assert got["state"] == "failed" and "more-decoders" in got["error"]
    assert meta.is_file()
    folder = box.decoder.folder(note["id"])
    assert not [p.name for p in folder.iterdir() if p.name.startswith(".")]


def test_keep_reduced_deletes_the_full_recording_later(box):
    how = Decode("meteor_m2-x_lrpt", keep="reduced")
    meta = recording(box.data)
    got = box.decoder.decode(box.decoder.add(meta, how, "METEOR-M2-4"))
    small = box.decoder.recording(got)
    assert small.name.endswith("_meteor-m2-4_reduced.sigmf-meta") and small.parent == meta.parent
    assert small.with_suffix(".sigmf-data").stat().st_size == 100_000
    box.decoder.tidy()
    assert meta.is_file()  # too recent
    old = time.time() - satpictures.MIN_AGE_S - 60
    for path in (meta, meta.with_suffix(".sigmf-data")):
        os.utime(path, (old, old))
    box.decoder.tidy()
    assert not meta.exists() and not meta.with_suffix(".sigmf-data").exists()
    assert small.is_file() and small.with_suffix(".sigmf-data").is_file()
    assert box.decoder.passes()[0]["saved"] >= 1_000_000
    # Once more from the small one: it is not reduced into a third file.
    got = box.decoder.decode(got)
    assert got["state"] == "done" and box.decoder.recording(got) == small
    assert len(list(meta.parent.iterdir())) == 2


@pytest.mark.parametrize("why", ["kept", "no picture", "small one gone"])
def test_the_full_recording_stays(box, why):
    how = Decode("meteor_m2-x_lrpt", keep="reduced")
    fields = {"sdrbox:keep": True} if why == "kept" else {}
    meta = recording(box.data, age=satpictures.MIN_AGE_S + 60, **fields)
    if why == "no picture":
        box.mode("weak")
    got = box.decoder.decode(box.decoder.add(meta, how, "METEOR-M2-4"))
    if why == "small one gone":
        box.decoder.recording(got).unlink()
    box.decoder.tidy()
    box.decoder.tidy()
    assert meta.is_file() and meta.with_suffix(".sigmf-data").is_file()


def test_the_recording_of_a_pass_is_found(box):
    end = START + timedelta(minutes=13)
    find = lambda: satpictures.find_recordings(box.data, "meteor", "meteor-m2-4", START, end)  # noqa: E731
    assert find() == []
    day = "iq/2026-12-26/"
    recording(box.data, day + "20261226T034009Z_airspy_137.9000MHz_meteor-m2-4", seconds=0.01)
    recording(box.data, day + "20261226T034012Z_airspy_137.9000MHz_meteor-m2-3")
    recording(box.data, day + "20261226T020012Z_airspy_137.9000MHz_meteor-m2-4")
    assert [one.name[:16] for one in find()] == ["20261226T034009Z"]
    # A recorder that started twice left two files: the longer one comes first.
    longer = recording(
        box.data, "recordings/meteor/20261226T034112Z_airspy_137.9000MHz_meteor-m2-4", seconds=0.02
    )
    assert find()[0] == longer and len(find()) == 2
    # A scheduled `sdrdsp record` job runs under the satellite's name, its folder too.
    longest = recording(
        box.data, "recordings/meteor-m2-4/20261226T034212Z_airspy_137.9000MHz_meteor-m2-4",
        seconds=0.03,
    )  # fmt: skip
    assert find()[0] == longest


def test_a_restart_in_the_middle_of_a_pass_gives_two_passes(box, monkeypatch):
    """Issue 488: the box went on recording 4 s later, and the first part was never decoded."""
    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    name = "iq/2026-12-26/20261226T03{}Z_airspy_137.9000MHz_meteor-m2-4"
    recording(box.data, name.format("4010"), seconds=0.06)
    recording(box.data, name.format("4614"), seconds=0.1)
    recording(box.data, name.format("4610"), seconds=0.01)  # the start that failed in between
    run = SimpleNamespace(
        schedule="passes", satellite="METEOR-M2-4", label="meteor-m2-4", station="meteor",
        start=START, end=START + timedelta(minutes=13), max_elevation=29.0, northbound=True,
    )  # fmt: skip
    worker = Worker(box.decoder)
    states = []
    decode = box.decoder.decode
    monkeypatch.setattr(
        box.decoder, "decode",
        lambda note: states.append([n["state"] for n in box.decoder.passes()]) or decode(note),
    )  # fmt: skip
    worker.do("pass", (run, METEOR))
    assert states[0] == ["waiting", "waiting"]  # another restart now would lose neither
    got = box.decoder.passes()
    assert [n["id"][:16] for n in got] == ["20261226T034614Z", "20261226T034010Z"]
    assert all(n["state"] == "done" and n["schedule"] == "passes" for n in got)
    recording(box.data, name.format("4900"), seconds=0.2)
    worker.do("pass", (run, METEOR))  # a longer one: the others are not decoded again
    assert len(states) == 3 and len(box.decoder.passes()) == 3


def test_the_worker_goes_on_after_a_restart_and_an_error(box):
    note = box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4")
    worker = Worker(box.decoder)
    worker.put("pass", (None, None))  # breaks: the next one is decoded all the same
    worker.start()
    try:
        until = time.monotonic() + 30
        while box.decoder.note(note["id"])["state"] != "done" and time.monotonic() < until:
            time.sleep(0.05)
        assert box.decoder.note(note["id"])["state"] == "done"
    finally:
        worker.stop()
    assert not worker._thread.is_alive()


def test_a_note_is_never_replaced_while_it_is_read(box, monkeypatch):
    """Windows refuses that: the page asked, and the decoding broke off or the pass was gone."""
    note = box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4")
    reading = []

    @contextlib.contextmanager
    def slow_open(*args):
        with open(*args) as f:
            reading.append(1)
            time.sleep(0.002)
            yield f
            reading.pop()

    def windows_replace(src, dst, real=os.replace):
        if reading:
            raise PermissionError(13, "in use", str(dst))
        real(src, dst)

    monkeypatch.setattr(satpictures, "open", slow_open, raising=False)
    monkeypatch.setattr(satpictures.os, "replace", windows_replace)
    end = threading.Event()
    page = threading.Thread(
        target=lambda: [box.decoder.note(note["id"]) for _ in iter(end.is_set, True)]
    )
    page.start()
    try:
        for n in range(50):
            satpictures._write(box.decoder.folder(note["id"]), note | {"n": n})
    finally:
        end.set()
        page.join()
    assert box.decoder.note(note["id"])["n"] == 49


def test_a_stopped_service_decodes_again_later(box):
    note = box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4")
    box.decoder.stop()
    assert box.decoder.decode(note)["state"] == "waiting"


def test_the_scheduler_hands_over_a_finished_pass(box, tmp_path):
    """From the end of a run to the pictures, over the manager's own event."""
    heard = {}
    schedule = SimpleNamespace(
        name="passes", decode=None, enabled=True, satellites=("METEOR-M2-4",), tune=False
    )
    manager = SimpleNamespace(
        settings=SimpleNamespace(
            data_dir=box.data, demo=False, sdrdsp_python=sys.executable, sdrdsp_dir=str(ROOT)
        ),
        subscribe=lambda event, fn: heard.setdefault(event, fn),
        scheduler=SimpleNamespace(by_name={"passes": schedule}, schedules=[schedule]),
    )
    ext = satpictures.make_extension(None, None, manager)
    ext.decoder = ext.worker.decoder = box.decoder
    ext.attach(manager)
    app = FastAPI()
    ext.routes(app)
    recording(box.data)
    run = SimpleNamespace(
        schedule="passes", satellite="METEOR-M2-4", label="meteor-m2-4", station="meteor",
        start=START, end=START + timedelta(minutes=13), max_elevation=29.0, northbound=True,
    )  # fmt: skip
    heard["run_finished"](run=run)
    schedule.decode = False
    heard["run_finished"](run=run)
    assert len(ext.worker.queue) == 1
    with TestClient(app) as web:
        assert web.get("/api/satpictures").json()["passes"] == []
        [decision] = web.get("/api/satpictures").json()["observations"]
        assert decision["capture"] == "record_only" and decision["signal"] == "unknown"
        ext.worker.do(*ext.worker.queue.popleft())
        got = web.get("/api/satpictures").json()
        assert got["satdump"] and got["active"] is None and got["schedules"] == []
        (one,) = got["passes"]
        assert one["state"] == "done" and one["schedule"] == "passes" and one["northbound"]
        [reading] = [r for r in got["observations"] if r["capture"] == "recorded"]
        assert reading["signal"] == "evidence" and reading["pass_id"] == one["id"]
        res = web.get(f"/api/satpictures/{one['id']}/0")
        assert res.headers["content-type"] == "image/png" and res.content[:4] == b"\x89PNG"
        for bad in ("99", "-1"):
            assert web.get(f"/api/satpictures/{one['id']}/{bad}").status_code == 404
        assert web.get("/api/satpictures/..%2fx/0").status_code == 404
        assert web.post(f"/api/satpictures/{one['id']}/decode").json() == {"ok": True}
        assert web.post(f"/api/satpictures/{one['id']}/decode").status_code == 409  # waiting
        ext.worker.do(*ext.worker.queue.popleft())
        assert box.decoder.note(one["id"])["state"] == "done"
        box.decoder.recording(one).unlink()
        assert "gone" in web.post(f"/api/satpictures/{one['id']}/decode").json()["detail"]
        assert web.post("/api/satpictures/20260101T000000Z_x/decode").status_code == 404
        # A link in the folder of the passes leads nowhere: nothing is written behind it.
        outside = tmp_path / "20260102T000000Z_away"
        outside.mkdir()
        kept = json.dumps({**one, "id": outside.name, "state": "failed"})
        (outside / "pass.json").write_text(kept, encoding="utf-8")
        recording(box.data)
        try:
            (box.decoder.root / outside.name).symlink_to(outside, target_is_directory=True)
        except OSError:
            return  # Windows without the right to make links
        assert web.post(f"/api/satpictures/{outside.name}/decode").status_code == 404
        assert (outside / "pass.json").read_text(encoding="utf-8") == kept


def test_command_line(box, monkeypatch, capsys):
    data = str(box.data)
    assert cli(["satpictures", "--data", data]) == 0
    assert "No pass decoded yet" in capsys.readouterr().out
    monkeypatch.setattr(satpictures, "Decoder", lambda _data: box.decoder)
    meta = recording(box.data)
    assert cli(["satpictures", "decode", str(meta), "--data", data]) == 0
    text = capsys.readouterr().out
    assert "5 pictures, 753 frames" in text and "20261226T034010Z_meteor-m2-4" in text
    assert cli(["satpictures", "list", "--data", data]) == 0
    assert "METEOR-M2-4" in capsys.readouterr().out
    other = recording(box.data, "iq/x")
    assert cli(["satpictures", "decode", str(other), "--data", data]) == 2
    assert "--satellite" in capsys.readouterr().out


def test_png_sizes(tmp_path):
    path = tmp_path / "a.png"
    body = b"IHDR" + struct.pack(">II", 1568, 900) + b"\0" * 5
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + body + b"\0" * 4)
    assert satpictures.png_size(path) == (1568, 900)
    path.write_bytes(b"GIF89a")
    assert satpictures.png_size(path) is None


def _restart(box, enabled=True):
    from sdrbox.scheduler import Schedule

    schedule = Schedule("passes", "meteor", "airspy", satellites=("METEOR-M2-4",), enabled=enabled)
    callbacks = {}
    manager = SimpleNamespace(
        settings=SimpleNamespace(data_dir=box.data, demo=False),
        subscribe=lambda event, fn: callbacks.setdefault(event, fn),
        scheduler=SimpleNamespace(by_name={"passes": schedule}),
    )
    ext = satpictures.make_extension(None, None, manager)
    ext.decoder = ext.worker.decoder = box.decoder
    ext.attach(manager)
    return ext, callbacks


def _begun(token="a"):
    from sdrbox.scheduler import Run

    return Run(
        "passes",
        "meteor",
        "airspy",
        START,
        START + timedelta(minutes=13),
        satellite="METEOR-M2-4",
        max_elevation=29.0,
        northbound=True,
        label="p" + token * 24 + "_meteor-m2-4",
    )


def _fragment(box, run, stamp="034010", seconds=0.1):
    name = f"iq/2026-12-26/20261226T{stamp}Z_airspy_137.9000MHz_{run.label}"
    return recording(
        box.data, name, seconds=seconds, **{"core:description": run.label + " (gain 2)"}
    )


def test_recording_is_recovered_after_set_but_a_manual_one_stays_alone(box, monkeypatch):
    """#492. No run_finished event arrives after the restart."""
    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    old, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    meta = _fragment(box, run)
    manual = recording(box.data, "iq/2026-12-26/20261226T034030Z_airspy_137.9000MHz_meteor-m2-4")
    _fragment(box, run, "034040", seconds=0.01)
    # Even a file matching the ticket by name must have the correct metadata.
    recording(box.data, f"iq/2026-12-26/20261226T034050Z_airspy_137.9000MHz_{run.label}")
    old.worker._recover()
    assert not box.decoder.passes()  # this process still owns the recording
    new, _ = _restart(box)
    new.start()
    try:
        until = time.monotonic() + 20
        while time.monotonic() < until:
            if box.decoder.passes() and box.decoder.passes()[0]["state"] == "done":
                break
            time.sleep(0.02)
    finally:
        new.stop()
    [note] = box.decoder.passes()
    assert note["state"] == "done" and note["schedule"] == "passes"
    assert box.decoder.recording(note) == meta
    assert note["northbound"] and note["max_elevation"] == 29
    [row] = _restart(box)[0].worker.history.recent(box.decoder.passes())
    assert row["capture"] == "recovered" and row["receiver"] == "airspy"
    assert row["seconds"] == 0.1 and row["planned_s"] == 780
    assert manual.exists() and manual.with_suffix(".sigmf-data").is_file()
    assert not _restart(box)[0].worker.pending.previous


@pytest.mark.parametrize("blocked", ["scan", "metadata", "data"])
def test_retry_recovery_after_locked_file(box, monkeypatch, blocked):
    """#436 and #492. Keep the ticket when another process holds the files."""
    from sdrbox import fileio

    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    _, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    meta = _fragment(box, run)
    new, _ = _restart(box)
    with monkeypatch.context() as patch:
        if blocked == "scan":
            scan = satpictures.os.scandir

            def locked_scan(path):
                if path == meta.parent:
                    raise PermissionError
                return scan(path)

            patch.setattr(satpictures.os, "scandir", locked_scan)
        elif blocked == "metadata":
            read = fileio.read_regular_bytes_rooted

            def locked_meta(root, path, limit):
                if path == meta:
                    raise fileio.FileBoundaryError("busy") from PermissionError()
                return read(root, path, limit)

            patch.setattr(fileio, "read_regular_bytes_rooted", locked_meta)
            patch.setattr(fileio, "WAIT_S", 0)
        else:
            stat = Path.lstat

            def locked_samples(path):
                if path == meta.with_suffix(".sigmf-data"):
                    raise PermissionError
                return stat(path)

            patch.setattr(Path, "lstat", locked_samples)
        new.worker._recover()
    assert not box.decoder.passes() and meta.exists()
    retry, _ = _restart(box)
    assert retry.worker.pending.previous
    retry.worker._recover()
    assert len(box.calls()) == 1
    assert not _restart(box)[0].worker.pending.previous


def test_saved_pass_survives_a_second_restart_without_redecode(box, monkeypatch):
    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    old, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    _fragment(box, run)
    hooks["run_finished"](run=run)
    with monkeypatch.context() as patch:
        patch.setattr(old.worker.pending, "forget", lambda label: None)
        old.worker.do(*old.worker.queue.popleft())
    assert len(box.calls()) == 1
    new, _ = _restart(box)
    assert new.worker.pending.previous
    new.worker._recover()
    assert len(box.calls()) == 1
    assert not _restart(box)[0].worker.pending.previous


def test_short_recovery_fragment_is_not_reported_as_silence(box):
    _, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    meta = _fragment(box, run)
    restarted, _ = _restart(box)
    restarted.worker._recover()
    [row] = restarted.worker.history.recent([])
    assert row["capture"] == "not_recovered" and row["signal"] == "unknown"
    assert meta.exists() and not box.decoder.passes()


def test_recovered_duration_is_available_even_without_a_decoder(box, monkeypatch):
    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    box.decoder.program = lambda: None
    _, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    _fragment(box, run, seconds=0.2)
    restarted, _ = _restart(box)
    restarted.worker._recover()
    [row] = restarted.worker.history.recent(box.decoder.passes())
    assert row["seconds"] == 0.2 and row["capture"] == "recovered"
    assert row["signal"] == "unknown" and row["decoder"] == "failed"


@pytest.mark.parametrize("legacy", [True, False])
def test_unconfirmed_or_manual_origin_is_not_an_automatic_observation(box, legacy):
    _, hooks = _restart(box)
    run = _begun()
    run.manual = not legacy
    hooks["run_recording"](run=run)
    token = run.label.partition("_")[0]
    if legacy:
        path = box.decoder.root / ".pending" / token
        ticket = json.loads(path.read_text())
        del ticket["manual"], ticket["device"]
        path.write_text(json.dumps(ticket))
    restarted, _ = _restart(box)
    assert restarted.worker.pending.resume(token)  # still eligible for decoding
    restarted.worker._recover()
    assert not restarted.worker.history.recent([])


def test_interrupted_first_note_does_not_block_a_later_restart(box, monkeypatch):
    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    _, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    meta = _fragment(box, run)
    dest = box.decoder.root / "20261226T034010Z_meteor-m2-4"

    def interrupt(folder, note):
        assert not dest.exists()
        assert (folder / "plan.json").is_file()
        raise OSError("interrupted before pass.json")

    with monkeypatch.context() as patch:
        patch.setattr(satpictures, "_write", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            box.decoder.add(meta, METEOR, run.satellite, extra={"plan.json": "{}"})
    assert not dest.exists()
    # A directory somebody else made isn't an entry, nor ours to replace.
    dest.mkdir()
    other = dest / "plan.json"
    other.write_text("manual")
    _restart(box)[0].worker._recover()
    assert other.read_text() == "manual"
    assert _restart(box)[0].worker.pending.previous
    dest.rename(dest.with_name("manual"))
    _restart(box)[0].worker._recover()
    assert (dest / "pass.json").is_file()
    assert box.decoder.passes()[0]["state"] == "done"
    assert not _restart(box)[0].worker.pending.previous


def test_recovery_respects_schedule_and_ticket_budget(box, monkeypatch):
    from sdrbox import satrecovery

    monkeypatch.setattr(satpictures, "PART_S", 0.05)
    monkeypatch.setattr(satrecovery, "MAX_TICKETS", 1)
    _, hooks = _restart(box)
    run = _begun()
    hooks["run_recording"](run=run)
    _fragment(box, run)
    hooks["run_recording"](run=_begun("b"))
    new, _ = _restart(box, enabled=False)
    assert new.worker.pending.previous == [run.label.partition("_")[0]]
    new.worker._recover()
    assert not box.decoder.passes()
    assert not _restart(box)[0].worker.pending.previous


def test_failed_ticket_write_does_not_leave_a_partial_request(box, monkeypatch):
    from sdrbox import fileio

    old, hooks = _restart(box)

    def denied(*args):
        raise PermissionError("busy")

    monkeypatch.setattr(fileio, "replace", denied)
    with pytest.raises(PermissionError):
        hooks["run_recording"](run=_begun())
    assert not list((old.decoder.root / ".pending").iterdir())


def test_decode_retry_reserves_before_writing_and_releases_on_failure(box, monkeypatch):
    monkeypatch.setattr(satpictures, "MAX_WAITING", 1)
    ext, _ = _restart(box)
    app = FastAPI()
    ext.routes(app)
    worker = ext.worker
    note = box.decoder.add(recording(box.data), METEOR, "METEOR-M2-4")
    note["state"] = "empty"
    satpictures._write(box.decoder.folder(note["id"]), note)
    url = f"/api/satpictures/{note['id']}/decode"
    worker.put("decode", "occupied")
    with TestClient(app) as client:
        assert client.post(url).status_code == 409
        assert box.decoder.note(note["id"])["state"] == "empty"
        assert worker.queue.popleft() == ("decode", "occupied")

        def interrupt(folder, data):
            assert not worker.retry(note)
            worker.put("pass", (_begun(), METEOR))
            assert not worker.queue
            raise OSError("write failed")

        with monkeypatch.context() as patch:
            patch.setattr(satpictures, "_write", interrupt)
            with pytest.raises(OSError, match="write failed"):
                worker.retry(note)
        assert client.post(url).status_code == 200
        assert box.decoder.note(note["id"])["state"] == "waiting"
        assert list(worker.queue) == [("decode", note["id"])]


# -- the wide signals at 1.7 GHz, and sound ----------------------------------------------


def wide(box, freq=1701.3e6, rate=5e6, kind="ci16_le", size=4, name="metop-b"):
    meta = recording(box.data, f"iq/2026-12-26/20261226T034010Z_airspy_1701.3000MHz_{name}")
    doc = json.loads(meta.read_text())
    doc["global"].update({"core:datatype": kind, "core:sample_rate": rate})
    doc["captures"][0]["core:frequency"] = freq
    meta.write_text(json.dumps(doc))
    meta.with_suffix(".sigmf-data").write_bytes(bytes(int(rate * 0.02) * size))
    return meta


def test_a_wide_signal_goes_to_satdump_as_it_is(box):
    for kind, size, called in (("ci16_le", 4, "cs16"), ("ci8", 2, "cs8"), ("cf32_le", 8, "cf32")):
        meta = wide(box, kind=kind, size=size)
        how = satpictures.parse(True, "METOP-B", 1701.3e6)
        got = box.decoder.decode(box.decoder.add(meta, how, "METOP-B"))
        assert got["state"] == "done" and got["seconds"] == pytest.approx(0.02, abs=0.05)
        call = box.calls()[-1]
        assert call[:3] == ["metop_ahrpt", "baseband", str(meta.with_suffix(".sigmf-data"))]
        assert call[4:] == ["--samplerate", "5000000", "--baseband_format", called, "--dc_block"]
    # HRPT has a carrier in its middle, which must stay.
    how = satpictures.parse(True, "METEOR-M2-4", 1700e6)
    box.decoder.decode(box.decoder.add(wide(box, 1700e6), how, "METEOR-M2-4"))
    assert box.calls()[-1][0] == "meteor_hrpt" and "--dc_block" not in box.calls()[-1]


def test_a_signal_beside_the_middle_is_cut_out_first(box):
    meta = wide(box, freq=1700.3e6, rate=10e6)
    how = satpictures.parse({"freq": "1701.3M"}, "METOP-B", 1700.3e6)
    got = box.decoder.decode(box.decoder.add(meta, how, "METOP-B"))
    assert got["state"] == "done", got
    call = box.calls()[-1]
    assert call[2].endswith(".reduced.sigmf-data") and call[5] == "5000000"


def test_a_recording_too_narrow_for_the_signal_says_so(box):
    how = satpictures.parse(True, "METOP-B", 1701.3e6)
    got = box.decoder.decode(box.decoder.add(wide(box, rate=2.5e6), how, "METOP-B"))
    assert got["state"] == "failed" and "record at 4 MS/s or more" in got["error"]


def test_frames_without_a_picture_are_told(box):
    """Offline SatDump has no orbit and breaks off after the frames."""
    box.mode("frames, then a crash")
    how = satpictures.parse(True, "METOP-B", 1701.3e6)
    got = box.decoder.decode(box.decoder.add(wide(box), how, "METOP-B"))
    assert (got["state"], got["frames"]) == ("empty", 100)
    assert "134: No Ephemeris" in got["warning"]
    assert "100 frames. SatDump ended" in satpictures.summary(got)
    box.mode("good")
    got = box.decoder.decode(got)
    assert got["state"] == "done" and "warning" not in got


@pytest.mark.parametrize("cadu", [True, False])
def test_keep_frames_deletes_a_wide_recording_later(box, cadu):
    how = satpictures.parse({"keep": "frames"}, "METOP-B", 1701.3e6)
    meta = wide(box)
    got = box.decoder.decode(box.decoder.add(meta, how, "METOP-B"))
    assert got["full"] == got["recording"]
    frames = next((box.decoder.folder(got["id"]) / "satdump").glob("*.cadu"))
    if not cadu:
        frames.unlink()
    box.decoder.tidy()
    assert meta.is_file()  # too recent
    old = time.time() - satpictures.MIN_AGE_S - 60
    for path in (meta, meta.with_suffix(".sigmf-data")):
        os.utime(path, (old, old))
    box.decoder.tidy()
    assert meta.is_file() is not cadu  # the frames are gone: then it is the only copy
    assert box.decoder.passes()[0]["pictures"]


def test_the_pictures_of_the_camera_come_first(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 4, 3)
    for name in ("AMSU/amsu_rgb_all_corrected.png", "AVHRR/AVHRR-1.png", "AVHRR/avhrr_3_rgb_221.png",
                 "IASI/iasi_1.png"):  # fmt: skip
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(png)
    got = [p["file"].split("/")[0] for p in satpictures.pictures(tmp_path)]
    assert got == ["AVHRR", "AVHRR", "AMSU", "IASI"]


def sound(path, seconds=1):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, 11025, 0, "NONE", ""))
        w.writeframes(bytes(2 * 11025 * seconds))
    return path


def test_the_sound_of_a_noaa_pass(box, tmp_path):
    path = sound(tmp_path / "NOAA-19 2024-06-01 08.15.30.wav")
    assert satpictures.describe(path) == (0.0, 11025.0, datetime(2024, 6, 1, 8, 15, 30, tzinfo=UTC))
    at = satpictures.describe(path)[2]
    how = satpictures.parse(None, "NOAA-19", None, at)
    assert how.pipeline == "noaa_apt"
    got = box.decoder.decode(box.decoder.add(path, how, "NOAA-19", at=at))
    assert got["state"] == "done" and got["id"] == "20240601T081530Z_noaa-19"
    call = box.calls()[-1]
    assert call[:3] == ["noaa_apt", "audio_wav", str(path)]
    assert call[4:] == ["--satellite_number", "19", "--start_timestamp", f"{at.timestamp():.0f}"]
    # Another satellite's sound, or none that is named, is no use.
    for name, pipeline in (("ISS", "noaa_apt"), ("NOAA-19", "metop_ahrpt")):
        got = box.decoder.decode(box.decoder.add(path, Decode(pipeline), name))
        assert got["state"] == "failed"
    (tmp_path / "bad.wav").write_bytes(b"RIFF")
    with pytest.raises(PictureError):
        satpictures.describe(tmp_path / "bad.wav")
    # Without a time in its name the file's date counts, less its length.
    plain = sound(tmp_path / "pass.wav", 60)
    os.utime(plain, (1_700_000_000, 1_700_000_000))
    assert satpictures.describe(plain)[2].timestamp() == pytest.approx(1_700_000_000 - 60)


def test_the_command_knows_sound_and_time(box, tmp_path, monkeypatch):
    import io

    path = sound(tmp_path / "old.wav")
    monkeypatch.setattr(satpictures, "Decoder", lambda data: box.decoder)
    base = ["satpictures", "decode", str(path), "--data", str(box.data)]
    out = io.StringIO()
    code = cli([*base, "--satellite", "noaa 18", "--time", "2024-06-01T08:15Z"], out=out)
    assert code == 0, out.getvalue()
    assert "20240601T081500Z_noaa-18" in out.getvalue()
    assert cli([*base, "--satellite", "NOAA-18", "--time", "soon"], out=io.StringIO()) == 2
    out = io.StringIO()
    assert cli(base, out=out) == 2 and "name the satellite" in out.getvalue()
