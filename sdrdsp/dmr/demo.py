"""Made-up downlinks, kept in memory. No transmitter or real traffic."""

from io import BytesIO

import numpy as np

from .receiver import SYMBOL_RATE, _matched_filter, analyse


def _levels(word: int, symbols: int) -> list[int]:
    mapping = (1, 3, -1, -3)
    return [mapping[(word >> (2 * i)) & 3] for i in reversed(range(symbols))]


def fixture() -> tuple[np.ndarray, int]:
    """Alternate slots with idle data sync and a periodic voice sync marker."""
    rng = np.random.default_rng(443)
    symbols = rng.choice([-3, -1, 1, 3], size=(24, 144))
    # 12 symbols of announcement, 54 payload symbols, 24 sync symbols.
    # Only these sync and adjacent slot types carry structured test data.
    slot_type = _levels(0x79D1E, 10)  # colour 7, idle, shortened Golay parity
    symbols[::2, 61:95] = slot_type[:5] + _levels(0xDFF57D75DF5D, 24) + slot_type[5:]
    symbols[1::12, 66:90] = _levels(0x755FD7DF75F7, 24)
    sps = 10
    rate = SYMBOL_RATE * sps
    impulses = np.zeros(symbols.size * sps)
    impulses[::sps] = symbols.ravel()
    hz = np.convolve(impulses, _matched_filter(rate), mode="same") * (648 * sps)
    iq = np.exp((2j * np.pi / rate) * np.cumsum(hz + 600))
    return iq + 0.04 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size)), rate


def demo() -> dict:
    iq, rate = fixture()
    return analyse(iq, rate, 438_500_000, "synthetic")


def networks_demo(seed: int = 1) -> dict:
    """Six channels of four operators in one 2 MHz recording, found from scratch."""
    from . import networks, synth
    from .link import SystemCode

    home = SystemCode(1, 31, 5)  # a small Tier III network, number 31, site 5
    near = ((SystemCode(1, 31, 6), 206), (SystemCode(1, 31, 7), 44))
    centre, rate = 438_800_000.0, 2_048_000
    made_up = [
        synth.Channel(
            438.2e6,
            3,
            ("control", "idle"),
            system=home,
            neighbours=near,
            plan=((206, 439_400_000),),
        ),
        synth.Channel(438.225e6, 3, ("encrypted", "voice"), system=home, fid=0x10, level_db=-4),
        synth.Channel(438.7e6, 7, ("voice", "idle")),
        synth.Channel(438.7125e6, 4, ("idle", "data"), level_db=-8),
        synth.Channel(439.1e6, 12, ("control", "idle"), trunking="XPT", level_db=-12),
        synth.Channel(439.5e6, 1, ("voice", "idle"), mode="mobile", level_db=-6),
    ]
    x = synth.scene(made_up, centre, rate, 2.0, snr_db=25, seed=seed)
    x *= np.exp((2j * np.pi * 900 / rate) * np.arange(len(x)))  # a radio 2 ppm off
    raw = np.rint(x.view(np.float32) * 30_000).astype("<i2").tobytes()
    out = networks._survey(BytesIO(raw), len(x), 4, "ci16_le", rate, centre, 32)

    def field(hz, name):
        near = [c for c in out["channels"] if abs(c["frequency_hz"] - hz) < 3_000]
        return near[0][name] if near else None

    out["source"] = "synthetic"
    out["checks"] = {
        "six_channels": len(out["channels"]) == len(made_up),
        "colour_codes": [c["colour_code"] for c in out["channels"]] == [c.colour for c in made_up],
        "one_tier3_network": [(n["net"], n["sites"]) for n in out["networks"]] == [(31, [5])],
        "encrypted_call_seen": field(438.225e6, "encryption") == "mixed",
        "clear_call_seen": field(438.7e6, "encryption") == "clear",
        "neighbour_sites": [
            (n["site"], n["frequency_hz"]) for net in out["networks"] for n in net["neighbours"]
        ]
        == [(6, 439_400_000), (7, None)],
        "vendor_system_named": field(439.1e6, "makers") == ["Hytera"]
        and field(439.1e6, "trunking") == "XPT",
        "simplex_seen": field(439.5e6, "type") == "simplex",
    }
    out["ok"] = all(out["checks"].values())
    return out
