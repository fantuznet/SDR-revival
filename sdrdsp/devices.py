"""The five receivers in the box, as SoapySDR sees them.

A device spec is what you type on the command line or in receivers.toml:

    rtlsdr                    first RTL-SDR found
    rtlsdr:serial=00000001    one RTL stick by serial (set with rtl_eeprom)
    airspy                    Airspy R2
    hackrf                    HackRF One (PortaPack in HackRF mode)
    bladerf                   bladeRF x115
    file:/path/rec.sigmf-meta a SigMF recording instead of hardware

Everything after the colon is passed to SoapySDR as extra device arguments.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Device:
    driver: str
    label: str
    rx_range: tuple  # Hz, without converters
    rates: tuple  # sample rates that work well (S/s)
    default_rate: float
    default_gain: float
    gain_range: tuple
    tx: bool = False
    tx_gain_range: tuple = (0, 0)
    tx_default_gain: float = 0
    notes: str = ""
    settings: dict = field(default_factory=dict)  # Soapy write_setting defaults


DEVICES = {
    "rtlsdr": Device(
        driver="rtlsdr",
        label="RTL-SDR (Blog V3 or NooElec NESDR)",
        rx_range=(24e6, 1766e6),
        rates=(1.024e6, 1.4e6, 1.8e6, 2.048e6, 2.4e6),
        default_rate=2.4e6,
        default_gain=30,
        gain_range=(0, 49.6),
        notes="Blog V3 HF: add --setting direct_samp=2 and tune 0.5-28.8 MHz. "
        "Bias tee (V3 only): --setting biastee=true.",
    ),
    "airspy": Device(
        driver="airspy",
        label="Airspy R2",
        rx_range=(24e6, 1800e6),
        rates=(2.5e6, 10e6),
        default_rate=2.5e6,
        default_gain=15,
        gain_range=(0, 21),
        notes="SpyVerter R2 for HF: --upconverter 120M --setting biastee=true.",
    ),
    "hackrf": Device(
        driver="hackrf",
        label="HackRF One + PortaPack (Mayhem, HackRF mode)",
        rx_range=(1e6, 6000e6),
        rates=(2e6, 4e6, 8e6, 10e6, 16e6, 20e6),
        default_rate=8e6,
        default_gain=30,
        gain_range=(0, 116),  # Soapy sums LNA, VGA and AMP
        tx=True,
        tx_gain_range=(0, 47),  # VGA only; the 14 dB amp needs --allow-amp
        tx_default_gain=0,
        notes="RX amp stays off unless you add --setting amp=1; it is easy to overload.",
    ),
    "bladerf": Device(
        driver="bladerf",
        label="bladeRF x115 (bladeRF 1)",
        rx_range=(300e6, 3800e6),
        rates=(2e6, 5e6, 10e6, 20e6, 40e6),
        default_rate=5e6,
        default_gain=30,
        gain_range=(-6, 60),
        tx=True,
        tx_gain_range=(-35, 25),  # Soapy overall TX gain (VGA1 + VGA2)
        tx_default_gain=-20,
        notes="Below 300 MHz needs the XB-200: --setting xb200=auto (6 m, 2 m, 1.25 m).",
    ),
}


@dataclass
class DeviceSpec:
    kind: str  # key in DEVICES, or "file"
    args: str = ""  # extra Soapy args, or the file path

    @property
    def device(self) -> Device:
        return DEVICES[self.kind]

    def soapy_args(self) -> str:
        # 'remote=tcp://host:55132' among the args: the radio is on an edge
        # node, reached through SoapyRemote with the real driver as remote:driver.
        remote = any(a.strip().startswith("remote=") for a in self.args.split(","))
        if remote:
            base = f"driver=remote,remote:driver={self.device.driver}"
        else:
            base = f"driver={self.device.driver}"
        return f"{base},{self.args}" if self.args else base

    def __str__(self):
        return f"{self.kind}:{self.args}" if self.args else self.kind


def parse_spec(text: str) -> DeviceSpec:
    kind, _, args = text.strip().partition(":")
    kind = kind.lower()
    if kind == "file":
        if not args:
            raise ValueError("file: needs a path, e.g. file:rec.sigmf-meta")
        return DeviceSpec("file", args)
    if kind not in DEVICES:
        raise ValueError(f"unknown device {kind!r}; use one of {', '.join(DEVICES)} or file:<path>")
    return DeviceSpec(kind, args)
