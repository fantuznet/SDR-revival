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


def test_multi_bias_accepts_buffer_tuning_and_case_while_preserving_exact_host_and_padding():
    cfg = {
        "receiver": [
            {"device": "airspy:buflen=32768,serial=00Ab"},
            {"device": "airspy:serial=ab"},
            {"device": "airspy:serial=00ab,remote=tcp://other:55132"},
        ]
    }
    multi.apply_bias(cfg, [("airspy:serial=00ab", "on")])
    assert [r.get("settings") for r in cfg["receiver"]] == [{"biastee": "true"}, None, None]
    with pytest.raises(ValueError, match="duplicate"):
        multi.apply_bias(cfg, [("airspy:serial=00ab", "off"), ("airspy:serial=00AB", "on")])


@pytest.mark.parametrize(
    "extra",
    [
        "serial=b",
        "remote:driver=hackrf",
        "biastee=true",
        "index=1",
        "buflen=xyz",
        "buflen=1,buflen=2",
    ],
)
def test_bias_refuses_untrusted_or_duplicate_selector_options(extra):
    cfg = {"receiver": [{"device": "airspy:serial=a," + extra}]}
    with pytest.raises(ValueError, match="serial"):
        multi.apply_bias(cfg, [("airspy:serial=a", "off")])


def test_unresolved_rule_only_blocks_matching_enabled_driver_and_node():
    cfg = {
        "receiver": [
            {"device": "airspy"},
            {"device": "hackrf"},
            {"device": "hackrf:serial=h1"},
            {"device": "hackrf:serial=h1,remote=tcp://pi:55132", "enabled": False},
        ]
    }
    rules = [("hackrf:remote=tcp://pi:55132", "unresolved")]
    multi.apply_bias(cfg, rules)
    assert all("settings" not in r for r in cfg["receiver"])
    cfg["receiver"][-1]["enabled"] = True
    with pytest.raises(ValueError, match="serial"):
        multi.apply_bias(cfg, rules)
    with pytest.raises(ValueError, match="serial"):
        multi.apply_bias(cfg, [("hackrf", "unresolved")])


def test_multi_rejects_ambiguous_case_duplicates_and_invalid_unresolved_scopes():
    receivers = {"receiver": [{"device": "airspy:serial=AA"}, {"device": "airspy:serial=aa"}]}
    with pytest.raises(ValueError, match="duplicate"):
        multi.apply_bias(receivers, [("airspy:serial=AA", "on")])
    for bad_scope in [
        "hackrf:serial=a",
        "hackrf:remote=",
        "hackrf:remote=a,remote=b",
        "hackrf:buflen=1",
    ]:
        with pytest.raises(ValueError):
            multi.apply_bias({"receiver": []}, [(bad_scope, "unresolved")])


@pytest.mark.parametrize(
    "driver,serial",
    [
        ("rtlsdr", "AbCd01"),
        ("rtlsdr", "Roof-East"),
        ("airspy", "Roof-East"),
        ("hackrf", "Hack-A"),
        ("bladerf", "AbCd01"),
    ],
)
def test_non_numeric_or_programmable_serial_cannot_inherit_another_ports_power(driver, serial):
    device = f"{driver}:serial={serial}"
    receiver = {"device": device}
    cfg = {"receiver": [receiver]}
    multi.apply_bias(cfg, [(device.lower(), "on")])
    assert "settings" not in receiver
    multi.apply_bias(cfg, [(device, "on")])
    assert receiver["settings"] == {multi.BIAS_KEYS[driver]: "true"}
    assert receiver["device"] == device


def test_hackrf_hex_serial_matches_case_without_rewriting_selector():
    receiver = {"device": "hackrf:serial=000AbC1"}
    multi.apply_bias({"receiver": [receiver]}, [("hackrf:serial=000abc1", "on")])
    assert receiver["settings"] == {"bias_tx": "true"}
    assert receiver["device"] == "hackrf:serial=000AbC1"
