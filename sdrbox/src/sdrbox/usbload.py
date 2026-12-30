"""Which radios share one USB 2 link, and whether it carries what they stream.

A USB 2 link moves 480 Mbit/s, about 40 MB/s of samples in practice. An Airspy R2 at
10 MS/s fills one alone, so two of them need two links. What counts as one link depends
on the USB controller:

- xHCI (any computer with USB 3): each port of the computer has its own. Everything
  behind one hub shares the port the hub is on.
- EHCI (USB 2 only): all ports of the controller share one.

Linux keeps its books the same way (drivers/usb/host/xhci-mem.c, `rh_bw` per port). A
few add-in cards have fewer links than ports, which nothing in sysfs says:
`sdrbox bench --together` measures it.

Read from sysfs, so on Linux only. A radio on USB 3 (bladeRF) has room of its own there.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import board, commands, doctor, firmware, openwebrx

if TYPE_CHECKING:
    from .config import Config, Resolved, Station

SYSFS_USB = firmware.SYSFS_USB
LINK = 40e6  # bytes/s one USB 2 link carries in practice
PACKED = 3 / 4  # `bitpack: true`: an Airspy's 12 bits without the 4 empty ones
LOW_RATE = 2_500_000  # the lower rate of an R2
IDS = {
    **firmware.REPORT_USB_IDS,
    ("0bda", "2838"): "rtlsdr",
    ("0bda", "2832"): "rtlsdr",
    **{ids: "sdrplay" for ids in doctor.SDR_USB if ids[0] == "1df7"},
}

# What a job streams at when neither the station nor the table of its decoder says.
USUAL_RATE = {
    "rtlsdr": 2_400_000,
    "airspy": 2_500_000,
    "airspyhf": 768_000,
    "sdrplay": 2_000_000,
    "hackrf": 8_000_000,
    "bladerf": 5_000_000,
}


@dataclass(frozen=True)
class Stream:
    device: str
    driver: str
    load: float  # bytes/s
    packed: bool = False


def packs(options: Mapping[str, str]) -> bool:
    return str(options.get("bitpack", "")).lower() == "true"


def stream_rate(conf: Config, st: Station, driver: str) -> float:
    """Samples per second station `st` may ask of its radio; 0 for a free radio."""
    if st.run == "free":
        return 0
    if st.run == "openwebrx":
        try:
            entry, _ = openwebrx.render_device(
                st, conf.devices[st.device], None, openwebrx.section_for(conf)
            )
        except openwebrx.RenderError:
            return 0  # it does not run either
        return max((p.get("samp_rate", 0) for p in entry["profiles"].values()), default=0)
    if driver == "airspy" and st.run == "decoder" and commands.runs_airspy_adsb(st):
        # airspy_adsb takes real samples, two bytes each: half an I/Q sample.
        return commands.airspy_adsb_mhz(st) * 1e6 / 2
    if st.rate:
        return st.rate
    if driver == "rtlsdr" and st.run == "decoder" and st.decoder in board.DEFAULT_RATE:
        return board.DEFAULT_RATE[st.decoder]
    return USUAL_RATE.get(driver, 0)


def _link(usb: dict, sysfs: Path) -> tuple[str, bool] | None:
    """The link a device is on, and whether another port of the computer is another
    link. None for one on USB 3."""
    try:
        if float(usb["speed"] or 0) >= 5000:
            return None
    except ValueError:
        return None
    bus = usb["busnum"] or usb["port"].partition("-")[0]
    name = firmware._read(sysfs / f"usb{bus}" / "product").lower()
    if "xhci" in name:
        return usb["port"].partition(".")[0], True
    return f"bus {bus}", False


def _streams(
    conf: Config, resolved: Mapping[str, Resolved], running: Mapping[str, Station]
) -> list[tuple[Stream, str]]:
    out = []
    for name, r in resolved.items():
        dev = r.device
        if dev is None or dev.remote or dev.driver not in board.BYTES_PER_SAMPLE:
            continue
        st = running.get(name) or conf.autostart_station(name)
        rate = stream_rate(conf, st, dev.driver) if st else 0
        packed = dev.driver == "airspy" and packs(r.spec.options)
        load = rate * board.BYTES_PER_SAMPLE[dev.driver] * (PACKED if packed else 1)
        out.append((Stream(name, dev.driver, load, packed), dev.serial))
    return out


def _advice(streams: list[Stream], own_ports: bool) -> str:
    ways = [
        "plug one into a port of its own on the computer, not behind the same hub"
        if own_ports
        else "plug one into a port of another USB controller"
    ]
    airspys = [s for s in streams if s.driver == "airspy"]
    small = sum(s.load * (1 if s.packed or s not in airspys else PACKED) for s in streams)
    if small <= LINK:
        ways.append("set `options: {bitpack: true}` on the Airspy")
    if any(s.load > LOW_RATE * 4 for s in airspys):
        ways.append("set `rate: 2.5M` on an Airspy's station")
    return ", or ".join(ways)


def check(
    conf: Config,
    resolved: Mapping[str, Resolved],
    sysfs: Path | None = None,
    running: Mapping[str, Station] | None = None,
) -> list[board.Finding]:
    """The USB 2 links that several radios are on, at the rates of their stations.

    `running`: the station each radio has now. Otherwise the one that starts by itself
    counts. Nothing is reported for a single radio, or where sysfs does not tell."""
    sysfs = SYSFS_USB if sysfs is None else sysfs
    plugged = firmware.usb_devices(sysfs, IDS)
    links: dict[str, list[Stream]] = {}
    own: dict[str, bool] = {}
    count = 0
    for stream, serial in _streams(conf, resolved, running or {}):
        radio = firmware.Radio(kind=stream.driver, serial=serial)
        usb = firmware._match_usb(radio, plugged)
        link = _link(usb, sysfs) if usb else None
        if link is None:
            continue
        count += 1
        links.setdefault(link[0], []).append(stream)
        own[link[0]] = link[1]
    if count < 2:
        return []
    out = []
    most = 0.0
    for link, streams in sorted(links.items()):
        total = sum(s.load for s in streams)
        most = max(most, total)
        if len(streams) > 1 and total > LINK:
            names = " and ".join(s.device for s in streams)
            out.append(
                board.Finding(
                    "usb link",
                    "WARN",
                    f"{names} share one USB 2 link ({link}) and may stream "
                    f"{total / 1e6:.3g} MB/s, it carries about {LINK / 1e6:g}: expect lost "
                    f"samples. To avoid that, {_advice(streams, own[link])}",
                )
            )
    return out or [
        board.Finding(
            "usb link",
            "PASS",
            f"{count} radios on {len(links)} USB 2 link{'s' if len(links) > 1 else ''}, "
            f"at most {most / 1e6:.3g} MB/s on one",
        )
    ]
