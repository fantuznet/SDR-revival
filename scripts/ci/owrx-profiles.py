"""Every band sdrbox writes must be one the pinned OpenWebRX+ accepts.

OpenWebRX+ drops a field, a sample rate or a tuning step it does not know
without a word, and its page stops working on a start_mod it lacks. So the
bridge's own output is checked against OpenWebRX+'s own device descriptions:

    owrx-profiles.py render > sdrs.json      on the host (needs sdrbox)
    owrx-profiles.py check < sdrs.json       inside the container
"""

import json
import sys

DEVICE_KEYS = {"name", "type", "enabled", "profiles"}


def render():
    """Every radio kind, plain and with each option that changes what is written."""
    from sdrbox.config import Config, parse
    from sdrbox.inventory import RTL_V4_USB, Device

    from sdrbox import openwebrx as ow
    from sdrbox import regions

    # The band plan follows the first region, so one bridge per ITU region.
    plans = {1: [], 2: ["ITU2"], 3: ["ITU3"]}
    for region in regions.known([regions.BUILTIN_DIR]).values():
        if region.code not in plans[region.itu_region]:
            plans[region.itu_region].append(region.code)
    kinds = {
        **{driver: ({}, {}) for driver in ow.DEVICE_TYPES},
        "rtlsdr-hf": ({"options": {"direct_sampling": "2"}, "ppm": 1.4, "bias_tee": True}, {}),
        "rtlsdr-v4": ({}, {"rate": "2.4M", "one_rate": True}),
        "airspy-spyverter": ({"upconverter": "spyverter", "ppm": 0.7}, {}),
        "airspy-mini": ({}, {"rate": "6M"}),
        "hackrf-stages": ({"ppm": 4}, {"gain_stages": {"LNA": 32, "VGA": 20, "AMP": 14}}),
        "bladerf-xb200": ({"options": {"xb200": "auto"}, "ppm": -1.2}, {"gain": 42}),
        "remote-rtlsdr": ({"options": {"direct_sampling": "2"}, "ppm": 1.4}, {}),
        "remote-airspy": ({"bias_tee": True}, {}),
        "remote-hackrf": ({}, {}),
        "remote-bladerf": ({"options": {"xb200": "auto"}}, {}),
    }
    devices, stations = {}, {}
    for name, (device, station) in kinds.items():
        driver = name.removeprefix("remote-").split("-")[0]
        devices[name] = {"match": {"driver": driver, "serial": "1234"}, **device}
        stations[name] = {"device": name, "run": "openwebrx", "profiles": ["all"], **station}
    config = parse({"devices": devices, "stations": stations})
    assigned = []
    for name, station in config.stations.items():
        driver = config.devices[name].match["driver"]
        extra = (("remote", "tcp://192.0.2.7:55132"),) if name.startswith("remote-") else ()
        if name == "rtlsdr-v4":
            extra = tuple(RTL_V4_USB.items())
        assigned.append((station, config.devices[name], Device(driver, "1234", extra=extra)))
    sdrs = {}
    for itu, codes in plans.items():
        here = regions.profiles(Config({}, {}, sections={"regions": codes}))
        bridge = ow.parse_section({"login": False}, here)
        got, errors, warnings = ow.render(assigned, bridge)
        if errors or len(got) != len(kinds):
            raise SystemExit(f"cannot render every radio: {errors}")
        for warning in warnings if itu == 1 else ():
            print(f"note: {warning}", file=sys.stderr)
        sdrs |= {f"{radio}-region{itu}": entry for radio, entry in got.items()}
    json.dump(sdrs, sys.stdout)


def check():
    from pathlib import Path

    from owrx.config.core import CoreConfig

    CoreConfig.load(Path("/etc/openwebrx/openwebrx.conf"))
    from owrx.feature import FeatureDetector
    from owrx.modes import Modes
    from owrx.source import SdrDeviceDescription

    sdrs = json.load(sys.stdin)
    features = FeatureDetector()
    modes = {mode.modulation for mode in Modes.getAvailableClientModes()}
    problems, bands = [], 0
    for sdr, entry in sdrs.items():
        if not features.is_available(entry["type"]):
            problems.append(f"{sdr}: type {entry['type']} is not available in this image")
            continue
        kind = SdrDeviceDescription.getByType(entry["type"])
        known = {*kind.getDeviceMandatoryKeys(), *kind.getDeviceOptionalKeys(), *DEVICE_KEYS}
        problems += [f"{sdr}: ignores {key}" for key in sorted(set(entry) - known)]
        known = {*kind.getProfileMandatoryKeys(), *kind.getProfileOptionalKeys()}
        steps = {
            str(option.value)
            for field in kind.getInputs()
            if field.id == "tuning_step"
            for option in field.options
        }
        for band, profile in entry["profiles"].items():
            bands += 1
            where = f"{sdr}/{band}"
            problems += [f"{where}: ignores {key}" for key in sorted(set(profile) - known)]
            rate, step, mode = (profile[k] for k in ("samp_rate", "tuning_step", "start_mod"))
            if not any(limits.isInRange(rate) for limits in kind.getSampleRateRanges()):
                problems.append(f"{where}: refuses {rate} S/s")
            if str(step) not in steps:
                problems.append(f"{where}: has no {step} Hz tuning step")
            if mode not in modes:
                problems.append(f"{where}: has no mode {mode}")
    for problem in problems:
        print(f"FAIL {problem}")
    if problems or not bands:
        raise SystemExit(1)
    print(f"OK: OpenWebRX+ accepts all {bands} bands of {len(sdrs)} radios")


if __name__ == "__main__":
    {"render": render, "check": check}[sys.argv[1]]()
