"""USP profiles and pass summaries use synthetic input only."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from sdrbox import satcatalog, satsignals

FREQ = 437_180_000


def channel(work, freq=FREQ):
    meta = work / f"chan-{freq}.sigmf-meta"
    meta.write_text(
        json.dumps(
            {
                "captures": [{"core:frequency": freq}],
                "global": {"core:sample_rate": 48000, "core:datatype": "ci16_le"},
            }
        )
    )
    meta.with_suffix(".sigmf-data").write_bytes(bytes(400))
    return meta.name


def test_decoders_share_the_exact_time_budget(tmp_path, monkeypatch):
    # Two identical ticks on Windows can make (start + 900) - start exceed 900.
    start = 1400.3
    readings = iter((start, start, start + 1, start + satsignals.GR_S))
    monkeypatch.setattr(satsignals, "time", SimpleNamespace(monotonic=lambda: next(readings)))
    budgets = []

    def run(argv, timeout, stdout_limit):
        budgets.append(timeout)
        return SimpleNamespace(returncode=0, stdout=""), ""

    result = {"channels": [channel(tmp_path, FREQ + i) for i in range(3)]}
    satsignals._telemetry(SimpleNamespace(_run=run), "gr_satellites", 67287, tmp_path, result)
    assert budgets == [satsignals.GR_S, satsignals.GR_S - 1]


def test_only_marked_links_use_usp():
    marked = {s.name for s in satcatalog.builtin().satellites if any(d.usp for d in s.downlinks)}
    assert marked == {"RS40S", "RS18S", "RS90S"}
    with pytest.raises(satcatalog.CatalogError, match="usp"):
        satcatalog._downlink({"freq": FREQ, "modes": ["fsk"], "usp": "false"})


def test_usp_schedule_can_use_a_catalogue_unknown_to_gr(tmp_path):
    sat = satcatalog.builtin().find("RS90S")
    job = satsignals.Job(sat, sat.downlinks, SimpleNamespace(doppler=lambda *_: 0), None)
    meta = tmp_path / channel(tmp_path)
    decoder = SimpleNamespace(add=lambda meta, how, *args, **kwargs: how)
    how = satsignals.add(decoder, meta, job)
    assert how["gr"] and how["usp"] == [FREQ] and not how["only_gr"]
    calls = []

    def run(argv, timeout, stdout_limit):
        assert 0 < timeout <= satsignals.GR_S
        calls.append(argv[1])
        if argv[1].endswith(".yml"):
            doc = yaml.safe_load(Path(argv[1]).read_text())
            assert doc["norad"] == 67287 and "telemetry_servers" not in doc
            links = list(doc["transmitters"].values())
            assert sorted(t["baudrate"] for t in links) == [2400, 4800, 9600]
            for t in links:
                assert t["framing"] == "USP" and t["frequency"] == FREQ and t["modulation"] == "FSK"
                assert all(name in doc["data"] for name in t["data"])
        Path(argv[argv.index("--kiss_out") + 1]).write_bytes(b"\xc0\x00frame\xc0")
        return SimpleNamespace(returncode=0, stdout="ok"), ""

    decoder._run = run
    result = {"channels": [meta.name, channel(tmp_path, FREQ + 50000)]}
    assert (
        satsignals._telemetry(decoder, "gr_satellites", how["norad"], tmp_path, result, how["usp"])
        == 2
    )
    assert calls[0].endswith(".yml") and calls[1] == "67287"
    assert not list(tmp_path.glob(".gr*"))


@pytest.mark.parametrize("error", ["stopped", "oversized", "nonzero"])
def test_bad_decoder_output_is_never_reported_as_a_frame(tmp_path, monkeypatch, error):
    monkeypatch.setattr(satsignals, "MAX_PACKETS", 12)

    def run(argv, *_args, **_kwargs):
        if error == "stopped":
            raise satsignals.PictureError("stopped")
        data = b"\xc0\x00frame\xc0" * (2 if error == "oversized" else 1)
        Path(argv[-1]).write_bytes(data)
        return SimpleNamespace(returncode=int(error == "nonzero"), stdout=""), ""

    args = (
        SimpleNamespace(_run=run),
        "gr_satellites",
        67287,
        tmp_path,
        {"channels": [channel(tmp_path)]},
        [FREQ],
    )
    if error == "stopped":
        with pytest.raises(satsignals.PictureError, match="stopped"):
            satsignals._telemetry(*args)
    else:
        assert not satsignals._telemetry(*args)
    assert not list(tmp_path.glob(".gr*"))
    assert not (tmp_path / "telemetry.kss").exists()


def test_periodic_evidence_is_separate_from_decoding():
    note = {
        "state": "empty",
        "heard": True,
        "usp": True,
        "usp_missing": True,
        "doppler": [{"expected": False, "every_s": 4}, {"expected": True, "every_s": 30}],
    }
    summary = satsignals.summary(note)
    assert "USP telemetry expected" in summary and "unavailable" in summary
    assert "every 30 s" in summary and "every 4 s" not in summary
    assert "nothing decoded" in summary


@pytest.mark.parametrize(
    "blob, count",
    [
        (b"\x00noise\xc0", 0),
        (b"\xc0\x00partial", 0),
        (b"\xc0\x00\xc0\x09stamp\xc0", 0),
        (b"\xc0\x00frame\xc0\x00partial", 1),
        (b"\xc0\x00frame\xc0\x10second\xc0", 2),
    ],
)
def test_count_only_delimited_kiss_data(blob, count):
    assert satsignals.kiss_frames(blob) == count
