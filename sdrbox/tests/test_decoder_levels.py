"""Level diagnostics alongside live decoder text, with no radio needed."""

import dataclasses
import time

import pytest
from sdrbox.commands import build
from sdrbox.config import Config, DeviceSpec, Station
from sdrbox.inventory import Device, SimulatedBackend
from sdrbox.manager import Manager
from sdrbox.supervisor import Job

from sdrbox import pagers, store, tracks

PAGE = "POCSAG1200: Address: 1234567  Function: 3  Alpha:   TEST"
LEVEL = "  level  -31.5 dBFS"
PAGER = Station("pager@air", "air", "decoder", decoder="multimon", freq=439_987_500)


def test_live_meter_keeps_audio_separate_and_leaves_local_rtl_and_files_alone():
    air = Device("airspy", "a7")
    spec = DeviceSpec("air", {})
    command = build(PAGER, air, spec)[-1]
    assert "nbfm --meter --out fd:" in command
    assert ":22050" in command and "| dd " in command and "| multimon-ng -t raw " in command
    assert "--meter" not in build(PAGER, Device("rtlsdr", "00000001"), spec)[-1]
    replay = dataclasses.replace(PAGER, extra={"source": "file:test.sigmf-meta"})
    assert "--meter" not in build(replay, air, spec)[-1]
    aprs = dataclasses.replace(PAGER, decoder="direwolf", freq=144_800_000)
    assert "--meter" not in build(aprs, air, spec)[-1]


def test_live_pages_share_only_recent_channel_readings():
    now = 30.0
    lines = store.MultimonLines(clock=lambda: now)
    assert lines(PAGE)["channel_dbfs"] is None
    assert lines(LEVEL) is None
    assert lines("multimon-ng 1.3.0") is None
    now += 0.125
    assert lines(PAGE) == {
        **store.parse_multimon(PAGE),
        "channel_dbfs": -31.5,
        "channel_age_s": 0.125,
    }
    assert lines("ZVEI1: 12345")["channel_dbfs"] == -31.5
    now += store.CHANNEL_LEVEL_TTL_S
    assert lines(PAGE)["channel_dbfs"] is None
    assert lines("  level    0.0 dBFS") is None
    assert lines(PAGE)["channel_dbfs"] == 0.0
    assert store.parse_multimon(PAGE + " " + LEVEL)["message"] == "TEST " + LEVEL


@pytest.mark.parametrize(
    "reading", ["unavailable", "nan dBFS", "inf dBFS", "-200.0 dBFS", "9" * 5000, "-8.0 dB"]
)
def test_bad_reading_invalidates_previous_value(reading):
    lines = store.line_parser("multimon", live=True)
    lines(LEVEL)
    assert lines("  level " + reading) is None
    assert lines(PAGE)["channel_dbfs"] is None


def test_quick_and_configured_pages_keep_separate_state_across_restarts(tmp_path, monkeypatch):
    st = dataclasses.replace(PAGER, name="second", device="rtl")
    cfg = Config(devices={}, stations={st.name: st})
    manager = Manager(cfg, SimulatedBackend([]))
    manager.quick[PAGER.name] = PAGER
    jobs = {s.name: Job(s.name, s.device, None) for s in (st, PAGER)}
    monkeypatch.setattr(manager.supervisor, "get", jobs.get)
    manager.annotators.append(tracks.make_extension(None, cfg, manager).annotate)
    db = store.Store(tmp_path / "test.db")
    ext = store.StoreExtension(db)
    ext.attach(manager)

    def send(name, line):
        manager._on_line(jobs[name], line)

    send(PAGER.name, LEVEL)
    assert not manager.feed and db.count() == 0
    send(st.name, PAGE)
    assert manager.feed[-1]["meta"]["level"] is None
    send(PAGER.name, PAGE)
    reading = {"value": -31.5, "unit": "dBFS (channel)"}
    assert manager.feed[-1]["meta"]["level"] == reading
    item = db.search(station=PAGER.name)["items"][0]
    assert item["kind"] == "pager" and item["data"]["channel_dbfs"] == -31.5
    assert pagers.page_row(item)["level"] == reading
    send(st.name, PAGE)
    assert manager.feed[-1]["meta"]["also"][PAGER.name]["unit"] == "dBFS (channel)"

    jobs[PAGER.name].restarts += 1
    send(PAGER.name, PAGE)
    assert manager.feed[-1]["data"]["channel_dbfs"] is None
    send(st.name, PAGE)
    assert "level" not in manager.feed[-1]["meta"]["also"][PAGER.name]
    send(PAGER.name, LEVEL)
    jobs[PAGER.name] = Job(PAGER.name, "new-radio", None)
    send(PAGER.name, PAGE)
    assert manager.feed[-1]["meta"]["level"] is None

    monkeypatch.setattr(store, "MAX_LIVE_PARSERS", 2)
    third = dataclasses.replace(PAGER, name="third")
    manager.quick[third.name] = third
    jobs[third.name] = Job(third.name, "third-radio", None)
    send(third.name, PAGE)
    assert len(ext._parsers) == 2 and st.name not in ext._parsers
    ext.stop()
    assert not ext._parsers
    db.close()


def test_aprs_audio_level_uses_only_matching_frame_and_path():
    lines = store.DirewolfLines()
    frame = "[0.4] HB9AAA>APRS,WIDE1-1:>hello"
    lines("HB9AAA audio level = 55(12/10)   [NONE]")
    packet = lines(frame)
    meta = tracks.Live().add("aprs", time.time(), packet)
    assert meta["level"] == {"value": 55.0, "unit": "audio"}
    assert ["path", "WIDE1-1"] in meta["facts"]
    lines("HB9BBB audio level = 44")
    assert "audio_level" not in lines(frame)
    for text in ["N/A", "55.3", "0(bad)", "5" * 5000]:
        lines("HB9AAA audio level = 55")
        lines("HB9AAA audio level = " + text)
        assert "audio_level" not in lines(frame)


def test_tracks_do_not_mix_bursts_and_channel_snapshots_or_guess_a_best_radio():
    rows = [
        (1, "live", "pager", "1", "", {"channel_dbfs": -23.5}),
        (2, "live", "pager", "1", "", {"channel_dbfs": None}),
        (3, "file", "pager", "1", "", {"level_db": -5.5}),
        (4, "rtl", "pager", "1", "", {}),
    ]
    result = tracks.build(rows, now=5)
    stations = result["tracks"][0]["stations"]
    assert stations["rtl"]["level"] is None
    assert stations["live"]["level"] == -23.5 and stations["live"]["unit"] == "dBFS (channel)"
    assert stations["file"]["unit"] == "dBFS"
    assert result["links"][0]["best"] is None
    timeline = tracks.one(rows, "pager", "1", now=5, window=3600)
    assert timeline["level_units"] == {"live": "dBFS (channel)", "file": "dBFS"}
    assert timeline["levels"]["live"] == [[1, -23.5]]
    rows.append((5, "live", "pager", "1", "", {"level_db": -10}))
    assert tracks.build(rows, now=6)["tracks"][0]["stations"]["live"]["level"] is None
    assert "live" not in tracks.one(rows, "pager", "1", now=6, window=3600)["levels"]


def test_radio_ranking_requires_comparable_readings_from_every_station():
    rows = [
        (1, "a", "pager", "123", "", {"level_db": -19}),
        (2, "b", "pager", "123", "", {"channel_dbfs": None}),
    ]
    assert tracks.build(rows, now=3)["links"][0]["best"] is None
    rows.append((3, "c", "pager", "123", "", {"level_db": -15}))
    assert tracks.build(rows, now=4)["links"][0]["best"] is None
    rows.append((4, "b", "pager", "123", "", {"level_db": -9}))
    assert tracks.build(rows, now=5)["links"][0]["best"] == "b"
    rows.append((5, "b", "pager", "123", "", {"channel_dbfs": -12}))
    assert tracks.build(rows, now=6)["links"][0]["best"] is None
