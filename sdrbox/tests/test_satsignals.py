"""Recorded passes of amateur satellites, decoded by the service (made-up signals)."""

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import orbit_elements
from sdrbox.cli import main
from sdrbox.satpictures import MAX_NOTE, Decoder, PictureError
from sdrbox.scheduler import Run, Schedule

from sdrbox import satcatalog, satdoppler, satpass, satpictures, satsignals

np = pytest.importorskip("numpy")
pytest.importorskip("sgp4")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from sdrdsp import downlink, g3ruh, morse, sigmf_io  # noqa: E402
from sdrdsp.afsk import ax25_frame  # noqa: E402

RATE = 125_000
SECONDS = 24
PLACE = satpass.Location(46.5, 7.0, 0)
EPOCH = datetime(2026, 12, 27, 16, 0, tzinfo=UTC)
FRAMES = [ax25_frame("N0CALL", "CQ", f"UBAT 8.{k} V") for k in range(3)]


@pytest.fixture(scope="module")
def orbit():
    return satpass.Orbit.from_omm(orbit_elements("LASARSAT", 62391, 3, EPOCH))


@pytest.fixture(scope="module")
def flight(orbit):
    """A pass, and a time in it at which the shift changes quickly."""
    found = satpass.passes(orbit, PLACE, EPOCH, EPOCH + timedelta(days=2), 30)
    return max(found, key=lambda p: p.max_elevation)


def sky(orbit, start, tuned, parts, seed=1, length=SECONDS):
    """What the box records: each part (second, frequency, kind, audio) with the Doppler
    shift of the orbit, in noise."""
    rng = np.random.default_rng(seed)
    n, fm = length * RATE, 48_000
    t, at = np.arange(n) / RATE, np.arange(length * fm) / fm
    seconds = np.arange(0, length + 1.0)
    share = np.array([orbit.doppler(PLACE, start + timedelta(seconds=float(s))) for s in seconds])
    path = np.cumsum(np.interp(at, seconds, share)) / fm
    x = 0.5 * (rng.normal(size=n) + 1j * rng.normal(size=n))
    for begin, freq, kind, wave in parts:
        a = round(begin * fm)
        audio, on = np.zeros(at.size), np.zeros(at.size)
        on[a : a + wave.size] = wave if kind == "cw" else 1
        if kind == "fm":
            audio[a : a + wave.size] = 2400 * wave / np.abs(wave).max()
        turns = np.interp(t, at, np.cumsum(audio) / fm) + (freq - tuned) * t
        turns += freq * np.interp(t, at, path)
        x += np.interp(t, at, on) * np.exp(2j * np.pi * np.mod(turns, 1))
    return (x / 8).astype(np.complex64)


def record(folder, samples, start, tuned, name):
    base = folder / f"{start:%Y%m%dT%H%M%SZ}_airspy_{tuned / 1e6:.4f}MHz_{name}"
    base.parent.mkdir(parents=True, exist_ok=True)
    meta = Path(sigmf_io.write_samples(base, samples, RATE, tuned, "ci16_le"))
    doc = json.loads(meta.read_text())
    doc["captures"][0]["core:datetime"] = start.isoformat().replace("+00:00", "Z")
    meta.write_text(json.dumps(doc))
    return meta


def age(meta):
    """As if it had been there for an hour."""
    old = time.time() - 3600
    for path in (meta, meta.with_suffix(".sigmf-data")):
        os.utime(path, (old, old))


@pytest.fixture(scope="module")
def heard(orbit, flight):
    """(satellite, tuning, start, samples) of a pass with packets and a Morse beacon."""
    sat = satcatalog.Satellite(
        "LASARSAT", 62391, (satcatalog.Downlink(436.025e6, ("fsk", "cw"), note="made up"),)
    )
    start = (flight.max_at - timedelta(seconds=SECONDS / 2)).replace(microsecond=0)
    tuned = satcatalog.tuning(sat, start)
    parts = [
        (2, 436.0252e6, "fm", g3ruh.modulate(FRAMES, 48_000)),
        (6, 436.0252e6, "cw", morse.envelope("DE LASARSAT UBAT 8.1V", 20, 48_000)),
    ]
    return sat, tuned, start, sky(orbit, start, tuned.freq, parts)


@pytest.fixture
def decoder(tmp_path):
    return Decoder(tmp_path, sys.executable, ROOT, gr_satellites=lambda: None)


def job(heard, orbit, **more):
    sat, tuned, _, _ = heard
    return satsignals.Job(sat, tuned.downlinks, orbit, PLACE, **more)


def test_what_a_schedule_asks_for():
    assert satsignals.parse(None) == satsignals.parse(True) == satsignals.parse({}) == "heard"
    assert satsignals.parse(False) is None
    assert satsignals.parse({"keep": "full"}) == "full"
    assert satsignals.parse({"keep": False}) == "none"
    for bad in ("yes", {"keep": "all"}, {"width": 3}):
        with pytest.raises(PictureError):
            satsignals.parse(bad)


def test_the_doppler_table_follows_the_orbit(heard, orbit, flight):
    plan = satsignals.plan(job(heard, orbit), flight.aos, 600)
    share = plan["doppler"]["share"]
    assert len(share) == 122 and plan["doppler"]["step"] == 5
    assert 1.5e-5 < share[0] < 2.6e-5  # it comes towards us, then goes
    assert all(a >= b for a, b in pairwise(share[:90]))
    links, table = downlink.read_plan(_write(plan))
    assert links[0].modes == ("fsk", "cw") and table.at(0) == pytest.approx(share[0])


def _write(plan):
    import tempfile

    path = Path(tempfile.mkdtemp()) / "plan.json"
    path.write_text(json.dumps(plan))
    return path


def test_a_pass_is_decoded(decoder, heard, orbit, tmp_path):
    _, tuned, start, samples = heard
    meta = record(tmp_path / "recordings" / "lasarsat", samples, start, tuned.freq, "lasarsat")
    note = satsignals.add(decoder, meta, job(heard, orbit), schedule="amateur", max_elevation=60)
    assert note["state"] == "waiting" and note["kind"] == "signals"
    got = decoder.decode(note)
    assert got["state"] == "done", got
    assert got["packets"] == 3 and got["senders"] == [["N0CALL", 3]]
    assert [t["text"] for t in got["texts"]] == ["UBAT 8.0 V", "UBAT 8.1 V", "UBAT 8.2 V"]
    assert "LASARSAT UBAT 8.1V" in got["beacons"][0]["text"]
    (link,) = got["downlinks"]
    assert link["signal_s"] >= 10 and abs(link["offset_hz"] - 200) < 300
    folder = decoder.folder(got["id"])
    assert sorted(p.name for p in folder.iterdir()) == ["pass.json", "plan.json", "signals"]
    assert (folder / "signals" / "packets.kss").stat().st_size > 60
    assert satsignals.summary(got) == "3 packets, 1 Morse text"
    assert (folder / "pass.json").stat().st_size < MAX_NOTE
    # A pass that gave something keeps its recording, also after a second time.
    assert not got["drop"]
    age(meta)
    decoder.tidy()
    assert meta.is_file()
    assert decoder.decode(decoder.note(got["id"]))["packets"] == 3


@pytest.mark.parametrize("keep, stays", [("heard", False), ("full", True), ("none", False)])
def test_a_recording_with_nothing_in_it_goes(decoder, heard, orbit, tmp_path, keep, stays):
    _, tuned, start, _ = heard
    silence = sky(orbit, start, tuned.freq, [], seed=5)
    meta = record(tmp_path / "recordings" / "lasarsat", silence, start, tuned.freq, "lasarsat")
    got = decoder.decode(satsignals.add(decoder, meta, job(heard, orbit, keep=keep)))
    assert got["state"] == "empty" and not got["heard"]
    assert satsignals.summary(got) == "no signal"
    decoder.tidy()  # too young: a person may still want to look
    assert meta.is_file()
    age(meta)
    decoder.tidy()
    assert meta.is_file() is stays
    after = decoder.note(got["id"])
    assert after["drop"] is False if not stays else True
    assert bool(after.get("saved")) is not stays


def test_a_recording_somebody_keeps_stays(decoder, heard, orbit, tmp_path):
    _, tuned, start, _ = heard
    silence = sky(orbit, start, tuned.freq, [], seed=6)
    meta = record(tmp_path / "recordings" / "lasarsat", silence, start, tuned.freq, "lasarsat")
    note = decoder.decode(satsignals.add(decoder, meta, job(heard, orbit)))
    doc = json.loads(meta.read_text())
    doc["annotations"] = [{"core:sample_start": 0, "core:label": "what is this?"}]
    meta.write_text(json.dumps(doc))
    age(meta)
    decoder.tidy()
    assert meta.is_file() and decoder.note(note["id"])["drop"] is False


def test_failures_are_said(decoder, heard, orbit, tmp_path):
    _, _, start, samples = heard
    far = record(tmp_path / "recordings" / "x", samples[:RATE], start, 430e6, "lasarsat")
    got = decoder.decode(satsignals.add(decoder, far, job(heard, orbit)))
    assert got["state"] == "failed" and "outside the recording" in got["error"]
    (decoder.folder(got["id"]) / "plan.json").unlink()
    assert "plan.json" in decoder.decode(got)["error"]
    far.unlink()
    assert "gone" in decoder.decode(got)["error"]


# gr-satellites, as far as sdrbox uses it: a KISS file, and words on the output.
FAKE = """
import sys
from pathlib import Path

args = sys.argv[1:]
(Path(__file__).parent / "calls").open("a").write(" ".join(args) + "\\n")
if args[0] == "404":
    print("Satellite 404 not found")
    sys.exit(1)
data = Path(args[args.index("--rawint16") + 1])
assert data.stat().st_size > 1000
stamp = b"\\xc0\\x09" + bytes(8) + b"\\xc0"
Path(args[args.index("--kiss_out") + 1]).write_bytes((stamp + b"\\xc0\\x00hello\\xc0") * 2)
print("-> Packet from 9k6 FSK downlink\\nbattery = 8.1")
"""


def test_gr_satellites_reads_along_where_it_is(decoder, heard, orbit, tmp_path):
    _, tuned, start, samples = heard
    fake = tmp_path / "bin" / "gr_satellites"
    fake.parent.mkdir()
    fake.with_suffix(".py").write_text(FAKE)
    decoder.gr_satellites = lambda: str(fake)
    real = decoder._run

    def run(argv, *more, **kw):
        if argv[0] == str(fake):
            argv = [sys.executable, str(fake.with_suffix(".py")), *argv[1:]]
        return real(argv, *more, **kw)

    decoder._run = run
    meta = record(tmp_path / "recordings" / "lasarsat", samples, start, tuned.freq, "lasarsat")
    got = decoder.decode(satsignals.add(decoder, meta, job(heard, orbit)))
    assert got["telemetry"] == 2 and "2 frames from gr-satellites" in satsignals.summary(got)
    folder = decoder.folder(got["id"]) / "signals"
    assert "battery = 8.1" in (folder / "telemetry.txt").read_text()
    assert not list(folder.glob("channel-*")) and not list(folder.glob(".gr*"))
    (call,) = (fake.parent / "calls").read_text().splitlines()
    assert call.startswith("62391 --rawint16 ") and " --iq " in call and "--samp_rate 4" in call
    # One that gr-satellites does not know is no error.
    note = decoder.note(got["id"])
    note["how"]["norad"] = 404
    got = decoder.decode(note)
    assert got["state"] == "done" and got["telemetry"] == 0 and got["packets"] == 3


def test_the_scheduler_hands_the_pass_over(decoder, heard, orbit, tmp_path):
    sat, tuned, start, samples = heard
    schedule = Schedule(
        name="amateur", station="amsat", device="airspy", satellites=("LASARSAT",),
        location=PLACE, tune=True, per_day=12,
    )  # fmt: skip
    sch = SimpleNamespace(
        by_name={"amateur": schedule}, schedules=[schedule], _orbits={"LASARSAT": orbit},
        config=None, tuning=lambda run: tuned,
    )  # fmt: skip
    events = {}
    manager = SimpleNamespace(
        settings=SimpleNamespace(
            data_dir=tmp_path, demo=False, sdrdsp_python=sys.executable, sdrdsp_dir=str(ROOT)
        ),
        subscribe=lambda event, fn: events.setdefault(event, fn), scheduler=sch,
    )  # fmt: skip
    ext = satpictures.make_extension(None, None, manager)
    ext.decoder.gr_satellites = lambda: None
    ext.attach(manager)
    record(tmp_path / "recordings" / "lasarsat", samples, start, tuned.freq, "lasarsat")
    run = Run("amateur", "amsat", "airspy", start - timedelta(seconds=1),
              start + timedelta(seconds=SECONDS), satellite="LASARSAT", max_elevation=61.0,
              label="lasarsat", worth=0.5)  # fmt: skip
    events["run_finished"](run=run)
    ext.worker.do(*ext.worker.queue.popleft())
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as web:
        got = web.get("/api/satpictures").json()
        assert got["schedules"] == ["amateur"]
        (one,) = got["passes"]
        assert one["satellite"] == sat.name and one["packets"] == 3 and one["max_elevation"] == 61
        # Decoding again needs no SatDump.
        ext.decoder.program = lambda: None
        assert web.post(f"/api/satpictures/{one['id']}/decode").json() == {"ok": True}


def test_the_doppler_curves_of_a_pass(decoder, heard, orbit, tmp_path):
    """Measured with the decoding, kept with the orbits of its day, and served."""
    _, tuned, middle, _ = heard
    start = middle - timedelta(seconds=30)
    burst = g3ruh.modulate(FRAMES, 48_000)
    parts = [(at, 436.0252e6, "fm", burst) for at in range(2, 82, 8)]
    samples = sky(orbit, start, tuned.freq, parts, length=84)
    meta = record(tmp_path / "recordings" / "lasarsat", samples, start, tuned.freq, "lasarsat")
    elements = tmp_path / "sky.json"
    elements.write_text(json.dumps([orbit_elements("LASARSAT", 62391, 3, EPOCH)]))
    section = {"add": [{"name": "LASARSAT", "norad": 62391,
                        "downlinks": [{"freq": "436.025M", "modes": ["fsk", "cw"]}]}]}  # fmt: skip
    conf = SimpleNamespace(sections={"location": {"lat": 46.5, "lon": 7.0}, "satellites": section})
    decoder.sky = satsignals.sky(conf, satpass.ElementSource(file=elements))
    got = decoder.decode(satsignals.add(decoder, meta, job(heard, orbit)))
    (track,) = got["doppler"]
    assert track["satellite"] == "LASARSAT" and track["expected"]
    assert track["freq"] == pytest.approx(436.0252e6, abs=400)
    assert "looks" not in track and "curve" not in track
    folder = decoder.folder(got["id"])
    assert sorted(p.name for p in folder.iterdir()) == [
        "orbits.json", "pass.json", "plan.json", "signals",
    ]  # fmt: skip

    ext = satpictures.make_extension(SimpleNamespace(), conf, SimpleNamespace(
        settings=SimpleNamespace(data_dir=tmp_path, demo=False), subscribe=lambda *a: None,
        scheduler=None))  # fmt: skip
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as web:
        base = f"/api/satpictures/{got['id']}/doppler"
        doc = web.get(base).json()
        assert doc["tracks"][0]["looks"] and doc["tracks"][0]["said"] and doc["compared"] == 1
        image = web.get(f"{base}.png")
        assert image.headers["content-type"] == "image/png" and image.content[:4] == b"\x89PNG"
        for bad in ("nosuch", "..%2f..", "20200101T000000Z_x"):
            assert web.get(f"/api/satpictures/{bad}/doppler").status_code == 404
            assert web.get(f"/api/satpictures/{bad}/doppler.png").status_code == 404
        listed = web.get("/api/satpictures").json()
        assert listed["passes"][0]["doppler"][0]["satellite"] == "LASARSAT"

    # Next week's orbits would not fit this pass: those of its day stay with it.
    decoder.sky = lambda *a: pytest.fail("asked for the orbits again")
    kept = satsignals._orbits(decoder, decoder.note(got["id"]), folder, meta)
    assert kept["known"] == 1 and kept["sky"]
    # A pass from before there were curves has the plan of its own satellite.
    (folder / "orbits.json").unlink()
    decoder.sky = None
    kept = satsignals._orbits(decoder, decoder.note(got["id"]), folder, meta)
    looks = {k: doc[k] for k in ("middle", "seconds")}
    looks["looks"] = [[*look, 4000] for look in doc["tracks"][0]["looks"]]
    (track,) = satdoppler.report(looks, kept)["tracks"]
    assert track["satellite"] == "LASARSAT" and "orbit_km" not in track


def test_no_curve_costs_no_decoding(decoder, heard, orbit, tmp_path):
    _, tuned, start, samples = heard
    meta = record(tmp_path / "recordings" / "lasarsat", samples, start, tuned.freq, "lasarsat")

    def silent(*_):
        raise satpass.SatError("no orbits today")

    decoder.sky = silent
    got = decoder.decode(satsignals.add(decoder, meta, job(heard, orbit)))
    assert got["packets"] == 3 and got["doppler"] == []


def test_a_satellite_nobody_expected_is_named(decoder):
    note = {"state": "empty", "downlinks": [{"signal_s": 0}], "satellite": "RS90S"}
    note["doppler"] = [
        {"satellite": "RS90S", "expected": True},
        {"satellite": "OTHER", "expected": False},
        {"satellite": None, "expected": False},
    ]
    assert "also OTHER" in satsignals.summary(note)


def test_pictures_of_an_amateur_satellite_are_served(decoder):
    folder = decoder.root / "20261231T200000Z_iss"
    (folder / "signals").mkdir(parents=True)
    note = {"id": folder.name, "kind": "signals", "state": "done",
            "pictures": [{"file": "sstv-1.png"}, {"file": "../pass.png"}]}  # fmt: skip
    (folder / "pass.json").write_text(json.dumps(note))
    (folder / "pass.png").write_bytes(b"x")
    (folder / "signals" / "sstv-1.png").write_bytes(b"x")
    assert decoder.picture(folder.name, 0).name == "sstv-1.png"
    with pytest.raises(PictureError):
        decoder.picture(folder.name, 1)


def test_the_note_stays_small(tmp_path):
    """The longest pass with everything in it still fits what is read of a pass.json."""
    link = {
        "freq": 437.5e6, "modes": ["sstv", "afsk", "fsk", "cw"], "signal_s": 1200.0, "peak_db": 20,
        "offset_hz": 100, "levels": [12.5] * 1350, "levels_step": 2.0,
        "beacons": [{"at": "2026-12-31T20:00:00.000+00:00", "wpm": 20, "db": 9, "text": "X" * 900}] * 60,
    }  # fmt: skip
    small = satsignals._downlink(link)
    assert len(small["levels"]) <= satsignals.MAX_LEVELS
    assert len(small["levels"]) * small["levels_step"] >= 2700
    with open(tmp_path / "p.jsonl", "w") as f:
        for k in range(5000):
            f.write(
                json.dumps({"src": f"C{k % 40}", "text": f"{k} " + "y" * 200, "at": "x" * 29})
                + "\n"
            )
        f.write('{"src": "cut')
    senders, texts = satsignals._packets(tmp_path / "p.jsonl")
    assert len(senders) == 10 and len(texts) == satsignals.MAX_TEXTS
    note = {
        "downlinks": [small] * 4, "texts": texts, "senders": senders,
        "beacons": [satsignals._beacon(b) for b in link["beacons"][: satsignals.MAX_BEACONS]],
        "pictures": [{"file": "sstv-437550k-200000.png", "title": "Robot 36 at 20:00:00 UTC, 239 of 240 lines",
                      "width": 320, "height": 240, "bytes": 200000, "share": 0.99}] * satpictures.MAX_PICTURES,
    }  # fmt: skip
    assert len(json.dumps(note, indent=1)) < 0.8 * MAX_NOTE


def test_words_about_a_pass():
    link = {"signal_s": 312.0}
    note = {"state": "empty", "heard": True, "downlinks": [link], "needs_gr": True}
    assert (
        satsignals.summary(note) == "signal for 312 s, nothing decoded: only gr-satellites reads it"
    )
    assert satsignals.summary({"state": "failed", "error": "why"}) == "why"
    assert satsignals.summary({"state": "waiting"}) == "waiting"
    assert satsignals.summary({"state": "done", "pictures": [1]}) == "1 picture"


def test_the_recording_of_sdrdsp_is_found(tmp_path):
    """`sdrdsp record` puts it into a folder with the name of the run."""
    start = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    folder = tmp_path / "recordings" / "iss"
    folder.mkdir(parents=True)
    base = folder / "20261231T200002Z_airspy_437.6875MHz_iss"
    Path(f"{base}.sigmf-data").write_bytes(b"1234")
    Path(f"{base}.sigmf-meta").write_text("{}")
    got = satpictures.find_recordings(tmp_path, "amsat", "iss", start, start + timedelta(minutes=9))
    assert [one.name for one in got] == [f"{base.name}.sigmf-meta"]


def test_command_line(heard, orbit, tmp_path, monkeypatch, capsys):
    import yaml

    _, tuned, start, samples = heard
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
    monkeypatch.setattr(satpictures, "default_python", lambda: sys.executable)
    monkeypatch.setattr(satpictures, "gr_satellites", lambda: None)
    elements = tmp_path / "sky.json"
    elements.write_text(json.dumps([orbit_elements("LASARSAT", 62391, 3, EPOCH)]))
    stations = tmp_path / "stations.yaml"
    mine = {"name": "LASARSAT", "norad": 62391,
            "downlinks": [{"freq": "436.025M", "modes": ["fsk", "cw"]}]}  # fmt: skip
    doc = {"location": {"lat": 46.5, "lon": 7.0}, "satellites": {"add": [mine]}}
    stations.write_text(yaml.safe_dump(doc))
    meta = record(tmp_path / "mine", samples, start, tuned.freq, "lasarsat")
    data = tmp_path / "data"
    # Paths from the folder somebody is in; the helper programs run in another one.
    monkeypatch.chdir(meta.parent)
    argv = ["--config", str(stations), "satpictures", "decode", meta.name, "--data", "../data"]
    assert main([*argv, "--tle-file", str(elements)]) == 0, capsys.readouterr().out
    assert "3 packets, 1 Morse text" in capsys.readouterr().out
    assert main(["satpictures", "list", "--data", str(data)]) == 0
    assert "LASARSAT" in capsys.readouterr().out
    os.environ.pop("SDR_DATA", None)
    stations.write_text(yaml.safe_dump({"satellites": {"add": [mine]}}))
    assert main([*argv, "--tle-file", str(elements)]) == 2
    assert "location" in capsys.readouterr().out
    # Not of the list: it must be a weather satellite, or have a pipeline.
    assert main([*argv, "--satellite", "NOSUCH"]) == 2
    assert "pipeline" in capsys.readouterr().out


def test_recordings_do_not_fill_the_disk(decoder, tmp_path, monkeypatch):
    """After IQ_RETENTION_DAYS they go, as the ones that record-iq.sh made do."""
    monkeypatch.setattr(satpictures, "_keep_days", lambda: 14)
    now = datetime.now(UTC).replace(microsecond=0)

    def add(days, name, failed=False, **more):
        start = now - timedelta(days=days)
        silence = np.zeros(1000, np.complex64)
        meta = record(tmp_path / "recordings" / name, silence, start, 437.6e6, name)
        old = start.timestamp()
        for path in (meta, meta.with_suffix(".sigmf-data")):
            os.utime(path, (old, old))
        note = decoder.add(meta, {"keep": "heard"}, name, kind="signals", **more)
        state = {"state": "failed"} if failed else {"state": "done", "drop": False}
        satpictures._write(decoder.folder(note["id"]), {**note, **state})
        return meta

    fresh = add(13, "rs40s", schedule="amateur")
    old = add(15, "rs57s", schedule="amateur")
    failed = [add(days, "co-57", failed=True, schedule="amateur") for days in (12, 18)]
    by_hand = add(16, "iss")  # somebody's own recording
    marked = add(17, "xi-v", schedule="amateur")
    doc = json.loads(marked.read_text())
    doc["annotations"] = [{"core:sample_start": 0, "core:label": "mine"}]
    marked.write_text(json.dumps(doc))
    os.utime(marked, (time.time() - 9e5, time.time() - 9e5))
    decoder.tidy()
    assert [m.is_file() for m in (fresh, old, by_hand, marked)] == [True, False, True, True]
    assert [m.is_file() for m in failed] == [True, False]
    notes = {n["satellite"]: n for n in decoder.passes()}
    assert notes["rs57s"]["saved"] and notes["xi-v"]["stays"]


def test_recovered_amateur_pass_uses_its_saved_orbit(decoder, heard, orbit, tmp_path, monkeypatch):
    from sdrbox import satrecovery

    monkeypatch.setattr(satpictures, "PART_S", 10)
    sat, tuned, start, samples = heard
    schedule = Schedule(
        name="amateur",
        station="amsat",
        device="airspy",
        satellites=("LASARSAT",),
        location=PLACE,
        tune=True,
        per_day=12,
    )
    sch = SimpleNamespace(
        by_name={"amateur": schedule},
        _orbits={"LASARSAT": orbit},
        config=None,
        tuning=lambda run: tuned,
    )
    manager = SimpleNamespace(scheduler=sch)
    label = "p" + "a" * 24 + "_lasarsat"
    run = Run(
        "amateur",
        "amsat",
        "airspy",
        start - timedelta(seconds=1),
        start + timedelta(seconds=SECONDS),
        satellite="LASARSAT",
        max_elevation=61.0,
        label=label,
        worth=0.5,
    )
    satrecovery.Pending(tmp_path, manager).started(run)
    meta = record(tmp_path / "recordings" / "lasarsat", samples, start, tuned.freq, label)
    doc = json.loads(meta.read_text())
    doc["global"]["core:description"] = label
    meta.write_text(json.dumps(doc))
    sch._orbits = None  # no network and no new elements
    worker = satpictures.Worker(decoder)
    worker.pending = satrecovery.Pending(tmp_path, manager)
    worker._recover()
    [note] = decoder.passes()
    assert note["satellite"] == sat.name and note["packets"] == 3
    assert note["schedule"] == "amateur" and note["max_elevation"] == 61.0
    assert not satrecovery.Pending(tmp_path, manager).previous
