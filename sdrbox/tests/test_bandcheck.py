"""Signal counts in saved survey exports, including different boxes."""

import io
import json
import os

import pytest

from sdrbox import bandcheck, cli, survey

BAND = {
    "band": [144e6, 146e6],
    "gain": 48.0,
    "driver": "hackrf",
    "floor_db": -82.0,
    "peak_db": -48.0,
    "signals": 7,
    "clip_pct": 0.0,
    "rate": 2.4e6,
    "bias_tee": False,
    "bins": 1024,
    "adc_limited": False,
    "gain_stages": "LNA=32,VGA=16,AMP=0",
}


def write(path, rows, **changes):
    survey_data = {"noise": {"rx": rows}, "state": "done", "demo": False, "home": [42.3, 7.9]}
    path.write_text(json.dumps(survey_data | changes), encoding="utf-8")
    return str(path)


def run(*words, status=0):
    out = io.StringIO()
    assert cli.main(["survey", *words], out) == status, out.getvalue()
    return out.getvalue()


def test_fixed_gain_sweeps_match_by_exact_band_across_boxes(tmp_path):
    first = write(tmp_path / "a.json", [BAND, BAND | {"band": [88e6, 108e6], "signals": 0}])
    second = write(
        tmp_path / "b.json",
        [
            {"error": "private device serial"},
            BAND | {"band": [88e6, 107e6]},
            BAND | {"floor_db": -83.4, "signals": 9},
        ],
    )
    pair = ["bands", first, "--against", second]
    text = run(*pair)
    assert "144-146 | 7 / -82.0 | 9 / -83.4 | +2 / -1.40" in text
    assert "skipped" in text and "private" not in text
    result = run(*pair, "--json")
    assert "private" not in result and "42.3" not in result
    out = json.loads(result)
    assert out["omitted_rows"] == [0, 1]
    b_only, a_only, both = out["bands"]
    assert b_only["a"] is None and a_only["b"] is None
    assert a_only["a"]["signals"] == 0 and a_only["withheld"] == "missing band"
    assert both["signals_change"] == 2 and both["floor_change_db"] == -1.4


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("bias_tee", True, "bias_tee"),
        ("driver", "airspy", "driver"),
        ("gain", 30, "gain"),
        ("rate", 2e6, "rate"),
        ("gain_stages", "LNA=24,VGA=24,AMP=0", "gain_stages"),
        ("bins", 2048, "bins"),
        ("adc_limited", True, "ADC floor"),
        ("clip_pct", 0.01, "clipping"),
        ("bias_tee", None, "incomplete settings"),
    ],
)
def test_no_delta_for_unmatched_or_unreliable_rows(tmp_path, field, value, reason):
    name = write(tmp_path / "same.json", [], noise={"one": [BAND], "two": [BAND | {field: value}]})
    text = run("bands", name, "--radio", "one", "--against", name, "--other-radio", "two", "--json")
    [band] = json.loads(text)["bands"]
    assert band["withheld"] == reason
    assert band["signals_change"] is None and band["floor_change_db"] is None
    assert band["a"]["signals"] == band["b"]["signals"] == 7


@pytest.mark.parametrize("key", ["driver", "adc_limited", "rate", "bias_tee"])
def test_missing_context_does_not_count_as_matching_for_eight_bit_radios(tmp_path, key):
    incomplete = BAND.copy()
    del incomplete[key]
    name = write(tmp_path / "unverified", [incomplete])
    assert "incomplete settings" in run("bands", name, "--against", name)


def test_manual_receive_paths_gate_deltas_and_keep_labels_private(tmp_path):
    def save(name, path):
        rx = {"device": "rx", "antenna": {"receive_path": path}}
        return write(tmp_path / name, [BAND], setup={"receivers": [rx]})

    first = save("a", {"filter": "private", "gain_db": 0})
    second = save("b", {"filter": "other", "gain_db": "0"})
    text = run("bands", first, "--against", second, "--json")
    assert "private" not in text and json.loads(text)["path_changed"] == ["filter"]
    assert json.loads(text)["bands"][0]["signals_change"] is None
    assert "receive path: filter" in run("bands", first, "--against", second)
    assert "+0 / +0.00" in run("bands", first, "--against", first)
    old = write(tmp_path / "old", [BAND])
    assert "receive path" in run("bands", first, "--against", old)
    assert "receive path" in run("bands", save("bad", {"input": "bad\x1b"}), status=2)


def test_survey_reader_keeps_resolution_and_old_results_stay_visible(tmp_path):
    row = survey.noise_row(json.dumps(BAND | {"event": "noisemap"}))
    assert row["bins"] == 1024
    old = BAND.copy()
    del old["bins"]
    sid = "20261227-183000"
    write(tmp_path / (sid + ".json"), [old])
    assert "7 / -82.0" in run("bands", sid, "--survey-dir", str(tmp_path))
    second = write(tmp_path / "b.json", [BAND])
    assert "incomplete settings" in run(
        "bands", sid, "--survey-dir", str(tmp_path), "--against", second
    )


def test_bad_arguments_are_not_ignored(tmp_path):
    first = write(tmp_path / "a.json", [BAND], demo=True)
    second = write(tmp_path / "b.json", [BAND])
    assert "Simulated survey" in run("bands", first)
    assert "separate" in run("bands", first, "--against", second, status=2)
    assert "require survey bands" in run("list", "--radio", "foo", status=2)
    assert "survey bands" in run("bands", status=2)
    assert "survey bands" in run("bands", first, "--other-radio", "rx", status=2)
    both = write(tmp_path / "c.json", [], noise={"one": [BAND], "two": [BAND]})
    assert "choose one" in run("bands", both, status=2)
    assert "selected receiver" in run("bands", both, "--radio", "missing", status=2)


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [BAND, BAND],
        [None],
        [{"error": "not measured"}],
        [BAND] * 66,
        [BAND | {"signals": 1.5}],
        [BAND | {"signals": 10**400}],
        [BAND | {"gain_stages": "oops"}],
        [BAND | {"clip_pct": float("nan")}],
    ],
)
def test_invalid_measurements_are_not_zero_signals(tmp_path, rows):
    assert run("bands", write(tmp_path / "a", rows), status=2).startswith("error:")


def test_unfinished_oversized_and_nonregular_inputs(tmp_path):
    path = tmp_path / "export"
    assert "finished" in run("bands", write(path, [BAND], state="listening"), status=2)
    with path.open("wb") as f:
        f.truncate(bandcheck.MAX_EXPORT + 1)
    assert "8 MiB" in run("bands", str(path), status=2)
    if hasattr(os, "mkfifo"):
        pipe = tmp_path / "fifo"
        os.mkfifo(pipe)
        assert "regular" in run("bands", str(pipe), status=2)
