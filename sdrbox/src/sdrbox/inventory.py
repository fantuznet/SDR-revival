"""Find SDRs on the USB bus.

Real devices come from SoapySDR, which covers RTL-SDR, Airspy, HackRF and
bladeRF through one API. The simulated backend returns fake devices so the
rest of sdrbox can be developed and tested without hardware.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Device:
    driver: str
    serial: str
    label: str = ""
    extra: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    @property
    def key(self) -> str:
        """Stable identity: driver plus serial number (plus '@node' on an edge node)."""
        node = dict(self.extra).get("node")
        return f"{self.driver}:{self.serial}@{node}" if node else f"{self.driver}:{self.serial}"

    def get(self, name: str) -> str | None:
        if name == "driver":
            return self.driver
        if name == "serial":
            return self.serial
        if name == "label":
            return self.label
        return dict(self.extra).get(name)

    @property
    def remote(self) -> str:
        """SoapyRemote URL of the node the radio is on, or '' for a local radio."""
        return dict(self.extra).get("remote", "")

    def soapy_args(self) -> str:
        """Device string for SoapySDR-based tools: 'driver=rtlsdr,serial=...'.

        A radio on an edge node goes through SoapyRemote:
        'driver=remote,remote=tcp://pi:55132,remote:driver=rtlsdr,serial=...'.
        """
        if self.remote:
            return (
                f"driver=remote,remote={self.remote},remote:driver={self.driver},"
                f"serial={self.serial}"
            )
        return f"driver={self.driver},serial={self.serial}"

    @classmethod
    def from_kwargs(cls, kwargs: dict[str, str]) -> Device:
        kw = {str(k): str(v) for k, v in kwargs.items()}
        driver = kw.pop("driver", "unknown")
        serial = kw.pop("serial", "") or kw.get("device_id", "") or kw.get("label", "")
        label = kw.pop("label", "")
        return cls(driver=driver, serial=serial, label=label, extra=tuple(sorted(kw.items())))


class Backend(Protocol):
    def enumerate(self) -> list[Device]: ...


class SimulatedBackend:
    """Fake devices, given as dicts like {'driver': 'rtlsdr', 'serial': '1'}."""

    def __init__(self, devices: Iterable[dict[str, str]] = ()):
        self._devices = [Device.from_kwargs(d) for d in devices]

    def enumerate(self) -> list[Device]:
        return list(self._devices)

    def plug(self, **kwargs: str) -> Device:
        dev = Device.from_kwargs(kwargs)
        self._devices.append(dev)
        return dev

    def unplug(self, key: str) -> None:
        self._devices = [d for d in self._devices if d.key != key]


def from_remote(result: dict[str, str], node: str) -> Device | None:
    """A SoapyRemote find result as a Device of its real driver, tagged with its node.

    SoapyRemote reports the server's driver as 'remote:driver' (and SoapySDR
    sets 'driver' to 'remote'); the URL is in 'remote'.
    """
    kw = {str(k): str(v) for k, v in result.items()}
    real = kw.pop("remote:driver", "")
    if not real or real in {"remote", "audio"} or not kw.get("remote"):
        return None
    kw.pop("remote:type", None)
    kw["driver"] = real
    kw["node"] = node
    return Device.from_kwargs(kw)


class SoapyBackend:
    """Real devices through the SoapySDR Python bindings.

    `remotes` (remotes.Remote) adds the radios of Raspberry Pi edge nodes,
    found through their SoapyRemote servers. A node that does not answer adds
    nothing: its devices show as "not plugged in".
    """

    def __init__(self, remotes=()) -> None:
        import SoapySDR

        self._soapy = SoapySDR
        self._remotes = list(remotes)

    def enumerate(self) -> list[Device]:
        found = []
        for result in self._soapy.Device.enumerate():
            found.append(Device.from_kwargs({k: result[k] for k in result}))
        # Soapy's "remote" and "audio" drivers are not SDR hardware; remote
        # radios come only from the nodes named in the stations file.
        found = [d for d in found if d.driver not in {"remote", "audio"}]
        for r in self._remotes:
            try:
                results = self._soapy.Device.enumerate(
                    {"driver": "remote", "remote": r.url, "remote:timeout": "2000000"}
                )
            except Exception:  # an unreachable node must not hide the local radios
                continue
            for result in results:
                dev = from_remote({k: result[k] for k in result}, r.name)
                if dev is not None:
                    found.append(dev)
        return found


# Typical set for this box, used by `--simulate` with no file.
DEMO_DEVICES = [
    {
        "driver": "rtlsdr",
        "serial": "00000001",
        "label": "Generic RTL2832U OEM :: 00000001",
        "tuner": "R820T",
    },
    {
        "driver": "rtlsdr",
        "serial": "00000002",
        "label": "NooElec NESDR :: 00000002",
        "tuner": "R820T",
    },
    {
        "driver": "rtlsdr",
        "serial": "00000003",
        "label": "Realtek RTL2838UHIDIR :: 00000003",
        "tuner": "R820T",
    },
    {"driver": "airspy", "serial": "a74068c82f531693", "label": "AirSpy R2 [a74068c82f531693]"},
    {
        "driver": "bladerf",
        "serial": "b7f3b2c9a1d0e8f6",
        "label": "bladeRF #0 [b7f3..e8f6]",
        "backend": "libusb",
    },
    {
        "driver": "hackrf",
        "serial": "0000000000000000457863c82f3a2b4f",
        "label": "HackRF One #0 457863c8",
    },
]
