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
        """Stable identity: driver plus serial number."""
        return f"{self.driver}:{self.serial}"

    def get(self, name: str) -> str | None:
        if name == "driver":
            return self.driver
        if name == "serial":
            return self.serial
        if name == "label":
            return self.label
        return dict(self.extra).get(name)

    def soapy_args(self) -> str:
        """Device string for SoapySDR-based tools: 'driver=rtlsdr,serial=...'."""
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


class SoapyBackend:
    """Real devices through the SoapySDR Python bindings."""

    def __init__(self) -> None:
        import SoapySDR

        self._soapy = SoapySDR

    def enumerate(self) -> list[Device]:
        found = []
        for result in self._soapy.Device.enumerate():
            found.append(Device.from_kwargs({k: result[k] for k in result}))
        # Soapy's "remote" and "audio" drivers are not SDR hardware.
        return [d for d in found if d.driver not in {"remote", "audio"}]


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
