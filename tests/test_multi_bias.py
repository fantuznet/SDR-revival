"""Serial-bound receiver power, with no GNU Radio or physical radios required."""

import pytest

from sdrdsp import __main__ as cli
from sdrdsp import multi


def test_multiple_receivers_resolve_bias_before_build(tmp_path, monkeypatch):
    path = tmp_path / "receivers.toml"
    path.write_text(
        """
[[receiver]]
device = "airspy:serial=7"
settings = {bias_tee = false, other = 2}
[[receiver]]
device = "hackrf:remote=tcp://pi:55132,serial=7"
[[receiver]]
device = "hackrf:serial=7"
[[receiver]]
device = "rtlsdr:serial=007"
settings = {biastee = true}
[[receiver]]
device = "file:recording.sigmf-meta"
[[receiver]]
device = "airspy"
enabled = false
"""
    )
    seen = []

    def build(cfg, **kwargs):
        seen.extend(r.get("settings") for r in cfg["receiver"])
        raise StopIteration

    monkeypatch.setattr(multi, "build", build)
    args = cli.build_parser().parse_args([
        "multi", str(path),
        "--receiver-bias", "airspy:serial=7", "off",
        "--receiver-bias", "hackrf:serial=7,remote=tcp://pi:55132", "on",
        "--receiver-bias", "rtlsdr:serial=7", "off",
    ])  # fmt: skip
    with pytest.raises(StopIteration):
        cli.cmd_multi(args)
    assert seen == [
        {"other": 2, "biastee": "false"},
        {"bias_tx": "true"},
        None,
        {"biastee": True},
        None,
        None,
    ]


@pytest.mark.parametrize(
    "device",
    ["airspy", "airspy:serial=", "airspy:serial=a,serial=b", "airspy:serial=a,driver=hackrf"],
)
def test_multiradio_bias_requires_unambiguous_identity(device):
    cfg = {"receiver": [{"device": device}]}
    multi.apply_bias(cfg, [])  # standalone TOML behaviour is unchanged
    with pytest.raises(ValueError, match="serial"):
        multi.apply_bias(cfg, [("airspy:serial=a", "on")])


def test_multiradio_bias_rejects_conflicting_policy_and_invalid_rules():
    dev = "airspy:serial=a"
    cfg = {"receiver": [{"device": dev, "settings": {"biastee": False}}]}
    with pytest.raises(ValueError, match="conflicting"):
        multi.apply_bias(cfg, [(dev, "on")])
    for invalid in (
        [(dev, "on"), (dev, "off")],
        [(dev, "on")] * (multi.MAX_MULTI_BIAS + 1),
        [(dev * 40, "on")],
        [(dev, "invalid")],
        [("file:saved", "on")],
    ):
        with pytest.raises(ValueError):
            multi.apply_bias(cfg, invalid)


def test_default_rule_switches_off_only_receivers_without_their_own_setting():
    cfg = {
        "receiver": [
            {"device": "airspy:serial=a"},
            {"device": "hackrf:serial=h", "settings": {"bias_tx": True}},
            {"device": "airspy"},  # no serial: left alone, not refused
            {"device": "bladerf:serial=b"},
            {"device": "rtlsdr:serial=r", "settings": {"gain": 3}},
        ]
    }
    multi.apply_bias(
        cfg,
        [
            ("airspy:serial=a", "default"),
            ("hackrf:serial=h", "default"),
            ("bladerf:serial=b", "default"),
            ("rtlsdr:serial=r", "default"),
        ],
    )
    assert [r.get("settings") for r in cfg["receiver"]] == [
        {"biastee": "false"},
        {"bias_tx": True},
        None,
        None,  # the bladeRF x115 has no switch to turn off
        {"gain": 3, "biastee": "false"},
    ]


def test_explicit_rule_still_needs_every_receiver_of_its_driver_named():
    cfg = {"receiver": [{"device": "airspy:serial=a"}, {"device": "airspy"}]}
    with pytest.raises(ValueError, match="serial"):
        multi.apply_bias(cfg, [("airspy:serial=a", "off"), ("hackrf:serial=h", "default")])
    with pytest.raises(ValueError, match="default"):
        multi.apply_bias(cfg, [("airspy:serial=a", "auto")])
