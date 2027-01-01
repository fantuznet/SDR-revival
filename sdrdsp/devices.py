"""The receivers sdrdsp knows, as SoapySDR sees them.

A device spec is what you type on the command line or in receivers.toml:

    rtlsdr                    first RTL-SDR found
    rtlsdr:serial=00000001    one RTL stick by serial (set with rtl_eeprom)
    airspy                    Airspy R2 or Mini
    airspyhf                  Airspy HF+ Discovery or Dual Port
    hackrf                    HackRF One (PortaPack in HackRF mode)
    bladerf                   bladeRF x115
    sdrplay                   SDRplay RSP (needs the maker's API service)
    file:/path/rec.sigmf-meta a SigMF recording instead of hardware

Everything after the colon is passed to SoapySDR as extra device arguments.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from string import hexdigits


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
    tx_ppm: float = 0  # how far off its clock may be, uncorrected
    notes: str = ""
    settings: dict = field(default_factory=dict)  # Soapy write_setting defaults
    gaps: tuple = ()  # (from, to) in rx_range that it cannot tune, Hz
    own_agc: bool = False  # its automatic gain is the one to use when nobody names a gain


# For --clock-ppm of tx-test and the gadgets (Device.tx_ppm is what counts without it).
CLOCK_PPM_HELP = (
    "how far the radio's clock may be off, when you know it to be better than a plain "
    "HackRF's 20 or a bladeRF's 2: with a TCXO or a reference clock"
)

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
        "Bias tee (Blog V3/V4 only, 4.5 V): --setting biastee=true.",
    ),
    "airspy": Device(
        driver="airspy",
        label="Airspy R2",
        rx_range=(24e6, 1800e6),
        rates=(2.5e6, 10e6),
        default_rate=2.5e6,
        default_gain=15,
        gain_range=(0, 21),
        notes="Gain is a step of libairspy's linearity preset, not dB. "
        "SpyVerter R2 for HF: --upconverter 120M --setting biastee=true.",
    ),
    "airspyhf": Device(
        driver="airspyhf",
        label="Airspy HF+",
        rx_range=(9e3, 260e6),
        gaps=((31e6, 64e6),),
        rates=(192e3, 384e3, 768e3),
        default_rate=768e3,
        default_gain=0,
        gain_range=(-48, 6),
        own_agc=True,
        notes="Two ranges, 9 kHz-31 MHz and 64-260 MHz. The gain is automatic. A number from "
        "-48 to 6 switches that off: attenuator in 6 dB steps, +6 dB preamplifier. "
        "No bias tee and no clock input.",
    ),
    "hackrf": Device(
        driver="hackrf",
        label="HackRF One + PortaPack (Mayhem, HackRF mode)",
        rx_range=(1e6, 6000e6),
        rates=(2e6, 4e6, 8e6, 10e6, 16e6, 20e6),
        default_rate=8e6,
        default_gain=68,  # LNA 40, VGA 28 (gainenv.py); less on the FM band: start_gain()
        gain_range=(0, 102),  # LNA and VGA; the amplifier only by name
        tx=True,
        tx_gain_range=(0, 47),  # VGA only; the amp (about 11 dB) needs --allow-amp
        tx_default_gain=0,
        tx_ppm=20,  # a plain crystal; boards with a TCXO or a clock at CLKIN do better
        notes="An overall gain fills the LNA (40 dB), then the VGA (62 dB). The RF amplifier "
        "is on only with AMP=14 in $SDRDSP_GAIN_ELEMENTS. "
        "Antenna power is independent (3.0-3.3 V, 50 mA max): --setting bias_tx=true.",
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
        tx_ppm=2,  # VCTCXO, 1 ppm when it left the factory
        notes="Below 300 MHz needs the XB-200: --setting xb200=auto (6 m, 2 m, 1.25 m). "
        "No bias tee on the bladeRF 1: power an active antenna externally.",
    ),
    "sdrplay": Device(
        driver="sdrplay",
        label="SDRplay RSP",
        rx_range=(1e3, 2000e6),  # the RSP1 from 10 kHz
        rates=(250e3, 500e3, 1e6, 2e6, 3e6, 4e6, 5e6, 6e6, 8e6, 10e6),
        default_rate=2e6,
        default_gain=20,
        gain_range=(0, 39),
        own_agc=True,
        notes="The gain is automatic. A number from 0 to 39 dB switches that off and sets the "
        "IF gain. The RF stage (RFGR, 0 = most gain) stays as it is. An input: "
        "sdrplay:serial=..,antenna=Antenna B. Bias tee, not on the RSP1: "
        "--setting biasT_ctrl=true.",
    ),
}


# These mix straight down to zero, and their own constant (DC offset) lies on the
# frequency they are tuned to, 25 to 46 dB over the noise of a narrow channel.
CONSTANT_IN_THE_MIDDLE = ("hackrf", "bladerf", "sdrplay")
# These have no such spike: the Airspy samples beside zero, libairspyhf takes it out.
CLEAN_MIDDLE = ("airspy", "airspyhf")
BESIDE_HZ = 200e3  # between a channel and the tuned frequency, where there is room


def beside(kind: str, freq: float, rate: float, width: float) -> float:
    """Where to tune for one channel of `width` around `freq`: beside it, when the radio's own
    constant would lie in it, and the channel then still fits the flat part of the stream."""
    if kind not in CONSTANT_IN_THE_MIDDLE:
        return freq
    away = min(max(BESIDE_HZ, width), 0.4 * rate - width / 2)
    return freq + away if away >= width / 2 + 10e3 else freq


# What each driver accepts as a sample rate, which is not the same as what it
# does well (`rates`). Outside these the driver refuses the rate, and two of
# them do it silently: libairspy keeps its previous rate (10 MS/s on an R2)
# and the RTL keeps 2.048 MS/s, so a spectrum or a demodulator labelled with
# the asked rate is off by that factor. Refuse here, with the rates that work.
AIRSPY_RATES = (2.5e6, 3e6, 6e6, 10e6)  # R2: 2.5 and 10; Mini: 3 and 6
# Of every firmware of the HF+ (Airspy's change log): only 768, 384 and 192 are in all but
# R6.0.0, which left out 384. The radio lists its own, SoapyAirspyHF keeps the old rate
# without a word when asked for another.
AIRSPYHF_RATES = (192e3, 228e3, 256e3, 384e3, 456e3, 512e3, 650e3, 768e3, 912e3, 1024e3, 1475e3)
# What SoapySDRPlay3 has (Settings.cpp). An RSPduo that shares its two tuners has fewer.
SDRPLAY_RATES = (
    *(62.5e3, 96e3, 125e3, 192e3, 250e3, 384e3, 500e3, 768e3, 1e6, 2e6, 2.048e6),
    *(3e6, 4e6, 5e6, 6e6, 7e6, 8e6, 9e6, 10e6),
)
OWN_RATES = {"airspy": AIRSPY_RATES, "airspyhf": AIRSPYHF_RATES, "sdrplay": SDRPLAY_RATES}
OWN_NAMES = {"airspy": "Airspy", "airspyhf": "Airspy HF+", "sdrplay": "SDRplay RSP"}
RATE_LIMITS = {
    "rtlsdr": ((225_001, 300_000), (900_001, 3_200_000)),
    "hackrf": ((1e6, 20e6),),
    "bladerf": ((160e3, 40e6),),
}


def airspy_native_rate(radio, rx: int, requested: float | None = None) -> float:
    """native_rate() of an Airspy R2 or Mini."""
    return native_rate("airspy", radio, rx, requested)


def native_rate(kind: str, radio, rx: int, requested: float | None = None) -> float:
    """Choose or verify a native rate on the open Airspy before applying settings.

    SoapyAirspy can echo the requested rate before libairspy has tried to
    set it. An unsupported rate can silently leave the previous rate active.
    """
    from itertools import islice

    name = OWN_NAMES[kind]

    try:
        # Newer modules can implement only getSampleRateRange. Accept only
        # discrete rates. A broad range cannot identify which model is attached.
        rates = []
        if hasattr(radio, "listSampleRates"):
            rates = [float(r) for r in islice(radio.listSampleRates(rx, 0), 64)]
        if not rates and hasattr(radio, "getSampleRateRange"):
            for span in islice(radio.getSampleRateRange(rx, 0), 64):
                if span.minimum() == span.maximum():
                    rates.append(float(span.minimum()))
    except (ImportError, AttributeError, RuntimeError, OSError, TypeError, ValueError) as exc:
        raise ValueError(f"Could not query {name} sample rates: {exc}") from None
    offered = [rate for rate in OWN_RATES[kind] if any(abs(r - rate) < 1 for r in rates)]
    if not offered and kind != "airspy":
        raise ValueError(f"The {name} driver did not advertise a sample rate known here.")
    if not offered:
        raise ValueError("The Airspy driver did not advertise a supported R2 or Mini sample rate.")
    if requested is None:
        usual = DEVICES[kind].default_rate
        return usual if kind != "airspy" and usual in offered else offered[0]
    if requested not in offered:
        choices = " or ".join(f"{r / 1e6:g}" for r in offered)
        raise ValueError(f"this {name} samples at {choices} MS/s, not {requested / 1e6:g}")
    return requested


def airspy_rate(soapy_args: str) -> float:
    """Choose the lowest native receive rate advertised by this R2 or Mini."""
    try:
        import SoapySDR as soapy

        radio = soapy.Device(soapy_args)
        rx = soapy.SOAPY_SDR_RX
    except (ImportError, AttributeError, RuntimeError, OSError, TypeError, ValueError) as exc:
        raise ValueError(f"Could not query Airspy sample rates: {exc}") from None
    return airspy_native_rate(radio, rx)


def rate_problem(kind: str, rate: float) -> str:
    """'' when the radio's driver takes this sample rate, else why not."""
    if kind == "airspy":
        if any(abs(rate - r) < 1 for r in AIRSPY_RATES):
            return ""
        return (
            f"an Airspy samples at 2.5 or 10 MS/s (R2) or 3 or 6 MS/s (Mini), "
            f"not {rate / 1e6:g} MS/s"
        )
    if kind == "airspyhf":
        if any(abs(rate - r) < 1 for r in AIRSPYHF_RATES):
            return ""
        return (
            "an Airspy HF+ samples at 0.192, 0.384 or 0.768 MS/s (some firmware also at "
            f"others up to 1.475), not {rate / 1e6:g} MS/s"
        )
    if kind == "sdrplay":
        if any(abs(rate - r) < 1 for r in SDRPLAY_RATES):
            return ""
        return (
            "an SDRplay RSP samples at 2, 2.048 or whole numbers from 3 to 10 MS/s, and at some "
            f"rates below 1 MS/s, not {rate / 1e6:g} MS/s"
        )
    spans = RATE_LIMITS.get(kind)
    if not spans or any(lo <= rate <= hi for lo, hi in spans):
        return ""
    words = " or ".join(f"{lo / 1e6:g}-{hi / 1e6:g}" for lo, hi in spans)
    return f"{DEVICES[kind].label} samples at {words} MS/s, not {rate / 1e6:g} MS/s"


# The controller and DSP install independently. Keep this list in sync with
# sdrbox.config and SoapyBladeRF's case-sensitive XB-200 filter names.
XB200_FILTERS = ("disabled", "50M", "144M", "222M", "auto1db", "auto3db", "auto", "custom")


def xb200_filter(options: dict) -> str:
    """Return the driver spelling. Absence does not request a hardware change."""
    value = options.get("xb200", "disabled")
    if value == "bypass":
        return "disabled"
    if value not in XB200_FILTERS:
        raise ValueError(f"unknown xb200 filter {value!r}, choose {', '.join(XB200_FILTERS)}")
    return value


def driver_settings(settings: dict) -> dict:
    """Validate before opening a device. Leave omitted settings untouched."""
    if "xb200" not in settings:
        return settings
    return {**settings, "xb200": xb200_filter(settings)}


# Models that a driver serves with a plainer one, and that tune lower: what SoapySDR lists
# for them, and their lowest frequency. The V4 has a converter that librtlsdr 2.0.0 and later
# switches by itself. A HackRF Pro has its name from libhackrf 2026.01 on.
WIDER = {
    "rtlsdr": ({"manufacturer": "RTLSDRBlog", "product": "Blog V4"}, 0.5e6),
    "hackrf": ({"device": "HackRF Pro"}, 0.1e6),
}


@functools.lru_cache(maxsize=16)
def lowest(kind: str, soapy_args: str) -> float | None:
    """The lowest frequency of the radio that these arguments name, None for the plain model.
    Looks at the USB bus, so only for a frequency that the plain model does not have."""
    if kind not in WIDER:
        return None
    marks, low = WIDER[kind]
    try:
        import SoapySDR as soapy

        found = [dict(d) for d in soapy.Device.enumerate(soapy_args)]
    except (ImportError, AttributeError, RuntimeError, OSError, TypeError, ValueError):
        return None
    ours = [all(d.get(key) == value for key, value in marks.items()) for d in found]
    return low if ours and all(ours) else None


def rx_ranges(
    kind: str, settings: dict | None = None, low: float | None = None
) -> list[tuple[float, float]]:
    """RF ranges the radio tunes with the converter settings given (XB-200,
    RTL direct sampling); the radio's own range first. `low`: from lowest()."""
    dev = DEVICES[kind]
    merged = {**dev.settings, **(settings or {})}
    lo, hi = dev.rx_range
    lo = lo if low is None else min(lo, low)
    out = []
    for start, end in dev.gaps:
        out.append((lo, start))
        lo = end
    out.append((lo, hi))
    if kind == "bladerf" and xb200_filter(merged) != "disabled":
        out = [(60e3, hi)]  # XB-200 transverter: down to 60 kHz
    if kind == "rtlsdr" and str(merged.get("direct_samp", "0")) in ("1", "2"):
        out.append((0.5e6, 28.8e6))  # direct sampling (Blog V3 HF input)
    return out


def ranges_for(
    radio: str | DeviceSpec, freq: float, settings: dict | None = None
) -> list[tuple[float, float]]:
    """rx_ranges() of a kind of radio, or of the very radio when a spec names it."""
    kind = radio if isinstance(radio, str) else radio.kind
    rs = rx_ranges(kind, settings)
    if isinstance(radio, str) or any(lo <= freq <= hi for lo, hi in rs):
        return rs
    return rx_ranges(kind, settings, lowest(kind, radio.soapy_args()))


def check_tuning(
    radio: str | DeviceSpec, tuned: float, rate: float, settings: dict | None = None
) -> None:
    """Raise ValueError when the radio cannot tune `tuned` (the frequency the
    radio itself is set to, after any upconverter) or sample at `rate`."""
    kind = radio if isinstance(radio, str) else radio.kind
    rs = ranges_for(radio, tuned, settings)
    if not any(lo <= tuned <= hi for lo, hi in rs):
        spans = rs if DEVICES[kind].gaps else [(min(r[0] for r in rs), max(r[1] for r in rs))]
        words = " or ".join(f"{lo / 1e6:g}-{hi / 1e6:g}" for lo, hi in spans)
        raise ValueError(
            f"{DEVICES[kind].label} tunes {words} MHz; "
            f"{tuned / 1e6:.3f} MHz is outside (converter or direct sampling needed?)"
        )
    why = rate_problem(kind, rate)
    if why:
        raise ValueError(why)


# The direction libbladeRF gives the expansion pins when it enables an XB-200.
XB200_PINS = 0x3C00383E


def bypass_unused_xb200(radio, kind: str, tuned: float, settings: dict) -> bool:
    """Take a bladeRF's antenna off an XB-200 that an earlier program left in use.

    The FPGA keeps the XB-200's switches until the radio loses power. After
    reception below 300 MHz the antenna stays on the transverter, so a program
    that does not ask for the board hears next to nothing at 300 MHz and up.
    The pin direction tells that the board was enabled since power-up. Asking
    for it again before tuning to 300 MHz or more selects its bypass.
    Works on a SoapySDR device and on GNU Radio's soapy source.
    """
    asked = str(settings.get("xb200", "disabled")).lower() not in ("disabled", "bypass", "")
    if kind != "bladerf" or asked or tuned < DEVICES["bladerf"].rx_range[0]:
        return False
    read = getattr(radio, "readGPIODir", None) or getattr(radio, "read_gpio_dir", None)
    write = getattr(radio, "writeSetting", None) or getattr(radio, "write_setting", None)
    if read is None or write is None:
        return False
    try:
        if int(read("EXPANSION")) & 0xFFFFFFFF != XB200_PINS:
            return False
        write("xb200", "auto")
    except (RuntimeError, TypeError, ValueError):  # a driver or remote without these pins
        return False
    return True


def soapy_driver(args: str) -> str:
    """The radio's driver in a Soapy argument string, also behind SoapyRemote."""
    fields = dict(part.strip().partition("=")[::2] for part in args.split(","))
    return fields.get("remote:driver") or fields.get("driver", "")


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


# On the FM band a HackRF's 68 dB is at the edge of its range and 56 (VGA 16) hears only
# 1 dB less, measured on a real one (issue 645). The same as sdrbox/gainmodel.py.
HACKRF_FM_GAIN = 56
HACKRF_FM_HZ = (76e6, 108e6)  # Japan's too


def start_gain(kind: str, low: float, high: float) -> float:
    """The gain when nobody names one, for a radio that looks at low to high Hz."""
    if kind == "hackrf" and low < HACKRF_FM_HZ[1] and high > HACKRF_FM_HZ[0]:
        return HACKRF_FM_GAIN
    return DEVICES[kind].default_gain


MAX_SELECTOR_BYTES = 256


def power_identity(spec: DeviceSpec, *, require_serial: bool = True) -> tuple[str, str, str | None]:
    """Identify one receiver for antenna power. Permit only inert buffer tuning."""
    fields = {}
    if len(str(spec).encode()) > MAX_SELECTOR_BYTES:
        raise ValueError("antenna power requires a bounded serial selector")
    for pair in spec.args.split(",") if spec.args else ():
        key, _, value = pair.partition("=")
        if (
            key in fields
            or not value
            or "=" in value
            or value != value.strip()
            or not value.isprintable()
            or (
                key not in ("serial", "remote")
                and not (
                    key in ("buflen", "bufflen", "buffers", "asyncBuffs")
                    and value.isascii()
                    and value.isdecimal()
                )
            )
        ):
            raise ValueError("antenna power requires an unambiguous driver:serial=ID selector")
        fields[key] = value
    if require_serial and "serial" not in fields:
        raise ValueError("antenna power requires a serial number")
    # Only numeric Airspy and HackRF IDs are hexadecimal. Programmable RTL
    # names can identify distinct ports even when they look like hex.
    serial = fields.get("serial", "")
    if spec.kind in ("airspy", "airspyhf", "hackrf") and all(c in hexdigits for c in serial):
        serial = serial.lower()
    return spec.kind, serial, fields.get("remote")
