"""What a DAB+ measurement says about the reference a radio runs from (no radio needed)."""

import pytest

from sdrbox import clockproof

NOW = 1_800_000_000.0


def dab(ppm=0.0, err=0.002, *, ago=60, device="airspy", **over):
    return {
        "kind": "ppm",
        "time": NOW - ago,
        "device": device,
        "method": "dab",
        "reference": "10B",
        "ppm": ppm,
        "detail": {"ppm_timing": ppm, "ppm_timing_err": err, "ppm_carrier": ppm + 0.01},
    } | over


def judge(*entries, clock="external", state="external", plugged=None):
    return clockproof.evidence(entries, "airspy", clock, state, plugged, NOW)


def test_no_measurement_of_this_radio():
    assert judge() is None
    assert judge(dab(device="hackrf"), {"kind": "noise", "device": "airspy", "time": NOW}) is None


def test_close_to_zero_on_the_reference_is_a_match():
    got = judge(dab(0.001))
    assert got["verdict"] == "match"
    assert (got["ppm"], got["err"], got["reference"]) == (0.001, 0.002, "DAB+ 10B")
    assert got["age_s"] == 60 and got["time"] == NOW - 60


@pytest.mark.parametrize(
    ("entry", "clock", "state", "verdict"),
    [
        (dab(0.15), "external", "external", "weak"),  # a good crystal reaches this too
        (dab(0.03, 0.03), "external", "external", "weak"),  # 0.03 + 0.03 is over the limit
        (dab(0.001), "external", "crystal", "weak"),  # near zero by chance
        (dab(0.001), "external", "unknown", "weak"),  # clock input never read
        (dab(5.4), "external", "external", "mismatch"),
        (dab(5.4), "internal", "external", "mismatch"),
        (dab(0.001, 0.5), "external", "external", "unsure"),
        (dab(0.001, None), "external", "external", "unsure"),
        (dab(-0.25), "internal", "crystal", "crystal"),
        (dab(0.001), "external", "present", "match"),  # HackRF: a signal on CLKIN
    ],
)
def test_verdicts(entry, clock, state, verdict):
    got = judge(entry, clock=clock, state=state)
    assert got["verdict"] == verdict and got["text"]


def test_a_measurement_from_before_the_replug_says_nothing_about_now():
    got = judge(dab(ago=600), plugged=NOW - 300)
    assert got["verdict"] == "old" and "plugged in again" in got["text"]
    assert judge(dab(ago=200), plugged=NOW - 300)["verdict"] == "match"


def test_a_day_old_measurement_is_not_proof():
    got = judge(dab(ago=clockproof.MAX_AGE + 1))
    assert got["verdict"] == "old" and "again" in got["text"]


def test_a_later_miss_replaces_an_earlier_match():
    miss = dab(5.4, ago=10, kind=clockproof.MISS)
    assert judge(miss, dab(0.001))["verdict"] == "mismatch"


def test_repeated_measurements_count_only_since_the_replug():
    got = judge(
        dab(0.9, ago=900), dab(0.001, ago=200), dab(-0.002, ago=100), dab(0.0), plugged=NOW - 300
    )
    assert (got["runs"], got["low"], got["high"]) == (3, -0.002, 0.001)


@pytest.mark.parametrize(
    "bad",
    [
        dab(simulated=True),
        dab() | {"ppm": "0"},
        dab() | {"ppm": float("nan")},
        dab(ago=-3600),  # the clock was set back since
        dab(ago=-1),
        dab(time=10**400),
        None,
        dab(time=None),
        dab(method="guess"),
    ],
)
def test_ignores_simulated_and_damaged_entries(bad):
    assert judge(bad) is None


def test_missing_dab_channel_preserves_measurement_but_cannot_back_a_match():
    entry = dab()
    del entry["reference"]
    got = judge(entry)
    assert got["channel"] is None and got["ppm"] == 0 and got["verdict"] == "unsure"


def test_carrier_has_no_uncertainty_and_never_proves_alone():
    got = judge(dab(0.0, method="carrier", reference=145_000_000, detail={"carrier_snr_db": 30}))
    assert got["verdict"] == "weak" and got["reference"] == "145 MHz"


def test_gps_satellites_as_the_reference():
    got = judge(dab(0.001, method="gps", reference="GPS L1", detail={"sigma_ppm": 0.004}))
    assert got["verdict"] == "match" and got["err"] == 0.004


def test_command_shows_the_measurement():
    text = clockproof.line("airspy", judge(dab(0.001)))
    assert "airspy" in text and "+0.001 ± 0.002 ppm" in text and "DAB+ 10B" in text
    assert "not measured" in clockproof.line("hackrf", None)
