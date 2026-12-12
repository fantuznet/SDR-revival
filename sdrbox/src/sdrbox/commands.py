"""Turn a station into the command line of the program that does the job.

sdrbox does no DSP: each job is an existing tool started with the right
device and frequency. Stations can add arguments with `args: [...]`.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from .config import DeviceSpec, Station
from .inventory import Device


class CommandError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    scripts_dir: Path = Path(__file__).resolve().parents[3] / "scripts"
    data_dir: Path = Path("/srv/sdr")


def _rtl_only(station: Station, device: Device) -> None:
    if device.driver != "rtlsdr":
        raise CommandError(
            f"station {station.name!r}: {station.decoder} needs an RTL-SDR, "
            f"device is {device.driver}"
        )


def _gain(station: Station, flag: str) -> list[str]:
    return [flag, f"{station.gain:g}"] if station.gain is not None else []


def _readsb(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    _rtl_only(st, dev)
    return ["readsb", "--device-type", "rtlsdr", "--device", dev.serial, *_gain(st, "--gain"),
            "--net", "--write-json", str(s.data_dir / "decoded" / st.name)]


def _dump1090(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    _rtl_only(st, dev)
    return ["dump1090-fa", "--device-index", dev.serial, *_gain(st, "--gain"), "--net", "--quiet",
            "--write-json", str(s.data_dir / "decoded" / st.name)]


def _rtl_433(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    # rtl_433 opens RTL sticks by ":serial" and anything else through SoapySDR.
    target = f":{dev.serial}" if dev.driver == "rtlsdr" else dev.soapy_args()
    cmd = ["rtl_433", "-d", target, "-f", str(st.freq), "-M", "time:iso", "-F", "json"]
    if st.rate:
        cmd += ["-s", str(st.rate)]
    return cmd + _gain(st, "-g")


def _fm_pipe(st: Station, dev: Device, consumer: str) -> list[str]:
    _rtl_only(st, dev)
    rate = st.rate or 22050
    gain = f" -g {st.gain:g}" if st.gain is not None else ""
    fm = f"rtl_fm -d {shlex.quote(dev.serial)} -f {st.freq} -s {rate}{gain} -"
    return ["sh", "-c", f"{fm} | {consumer.format(rate=rate)}"]


def _direwolf(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    return _fm_pipe(st, dev, "direwolf -r {rate} -D 1 -t 0 -")


def _multimon(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    modes = st.extra.get("modes", ["POCSAG512", "POCSAG1200", "POCSAG2400"])
    flags = " ".join(f"-a {shlex.quote(m)}" for m in modes)
    return _fm_pipe(st, dev, f"multimon-ng -t raw {flags} -")


DECODERS = {
    "readsb": _readsb,
    "dump1090": _dump1090,
    "rtl_433": _rtl_433,
    "direwolf": _direwolf,
    "multimon": _multimon,
}


def recorder(st: Station, dev: Device, s: Settings) -> list[str]:
    seconds = int(st.extra.get("seconds", 60))
    gain = f"{st.gain:g}" if st.gain is not None else ""
    return [str(s.scripts_dir / "record-iq.sh"), f"{dev.driver}:{dev.serial}", str(st.freq),
            str(st.rate or 2_400_000), str(seconds), gain, st.name]


def build(st: Station, dev: Device, spec: DeviceSpec, s: Settings | None = None) -> list[str] | None:
    """Command for the station, or None when sdrbox only holds the device."""
    s = s or Settings()
    extra = [str(a) for a in st.extra.get("args", [])]
    if st.run in ("free", "openwebrx"):
        return None
    if st.run == "recorder":
        return recorder(st, dev, s) + extra
    try:
        builder = DECODERS[st.decoder or ""]
    except KeyError:
        raise CommandError(
            f"station {st.name!r}: unknown decoder {st.decoder!r} "
            f"(known: {', '.join(sorted(DECODERS))})"
        ) from None
    return builder(st, dev, spec, s) + extra
