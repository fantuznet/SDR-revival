"""How each radio records GPS L1 (1575.42 MHz).

GPS sits 20 dB under the noise and needs an active antenna (an LNA in the
antenna, 3-5 V on the coax). The Airspy, HackRF and RTL-SDR Blog V3 power
it from their bias tee; the bladeRF x115 has none, so it needs a powered
splitter or an external bias tee (docs/gps.md).

`ppm_spread` is how far an uncalibrated radio's clock may be off: the
acquisition searches that much wider (20 ppm is 31.5 kHz at L1). With
a known `ppm:`, snapshots centre a narrower search on the expected shift
while retaining the full clock error in the recorded signal.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

L1 = 1575.42e6
SNAPSHOT_S = 1.0  # clock and satellites: one second is plenty
FIX_S = 60.0  # a position fix needs ~40 s; 60 s leaves margin
BASE_SEARCH_HZ = 6000.0  # satellite motion (+-4.9 kHz) and the receiver's own


@dataclass(frozen=True)
class Plan:
    driver: str
    rate: float  # radio sample rate (S/s)
    channel: float | None  # keep this bandwidth (S/s) around L1, None = all
    gain: float
    bias: dict = field(default_factory=dict)  # Soapy settings that power the antenna
    ppm_spread: float = 2.0
    note: str = ""

    def out_rate(self) -> float:
        return self.channel or self.rate

    def search_hz(self, calibrated: bool = False) -> float:
        spread = 1.0 if calibrated else self.ppm_spread
        return BASE_SEARCH_HZ + spread * L1 / 1e6

    def as_dict(self) -> dict:
        return {**asdict(self), "out_rate": self.out_rate()}


PLANS: dict[str, Plan] = {
    "airspy": Plan(
        "airspy",
        2.5e6,
        None,
        18,
        {"biastee": "true"},
        1.0,
        "Airspy R2 at 2.5 MS/s (an Airspy Mini needs --rate 3M); bias tee 4.5 V",
    ),
    "hackrf": Plan(
        "hackrf",
        4e6,
        2.5e6,
        40,
        {"bias_tx": "true"},
        20.0,
        "HackRF One: antenna power 3.3 V (bias_tx); no TCXO on older boards, up to 20 ppm",
    ),
    "bladerf": Plan(
        "bladerf",
        4e6,
        2.5e6,
        40,
        {},
        2.0,
        "bladeRF x115 has no bias tee: power the antenna with a powered splitter or bias tee",
    ),
    "rtlsdr": Plan(
        "rtlsdr",
        2.048e6,
        None,
        40,
        {},
        2.0,
        "Use --setting biastee=true only with a serial-selected RTL-SDR Blog V3/V4. "
        "Other sticks need external power.",
    ),
}
CAPABLE = tuple(PLANS)


def plan_for(driver: str) -> Plan:
    try:
        return PLANS[driver]
    except KeyError:
        raise ValueError(
            f"{driver} cannot receive GPS L1 here; use one of {', '.join(PLANS)}"
        ) from None
