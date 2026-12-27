"""Made-up DMR, TETRA and TETRAPOL networks for `sdrdsp netwatch`, without a radio.

One scene, seen by as many made-up radios as you like. `sim` is a perfect one,
`sim:ppm=1.5,rate=2.4M` has a clock 1.5 ppm fast. A radio hears only what fits
in the slice it is tuned to, so a network has to be put together from several.

TETRA 901-9999 has two cells. The first one's control channel names the
other cell and sends radios to three carriers, one of them far from the rest.
TETRA 901-8888 is encrypted. The DMR Tier III network 31 has a control channel
that names itself by number, names a second site and hands out a channel 4 MHz
further up, whose frequency it announces. Then there is an amateur repeater of
its own. The TETRAPOL network 99-1 has two cells. The first one names the other
and sends radios to three traffic channels, all by number only.

901 is the shared code no country uses, 99 a made-up one. Nothing is transmitted.
"""

from __future__ import annotations

import time

import numpy as np

from .dmr import synth as dmr_synth
from .dmr.link import ControlChannel, SystemCode
from .netwatch import BLOCK_S, WANTED_RATE, Slice, WatchError, watch
from .tetra import mac, mle
from .tetra import synth as tetra_synth
from .tetrapol import link
from .tetrapol import synth as tetrapol_synth
from .units import parse_hz

MAIN, TRAFFIC, FAR, NEXT = 420.1125e6, 420.5125e6, 426.7375e6, 424.0125e6
CLOSED = 413.4e6
CONTROL, GRANTED, SITE_6, REPEATER = 456.2e6, 460.4e6, 458.9e6, 438.7e6
POL_CELL, POL_NEXT = 391.055e6, 393.455e6
POL_TRAFFIC = {391.355e6: 41, 390.705e6: 42, 393.855e6: 43}  # carrier -> scrambling code
POL_DATA = 391.205e6, 44  # the same of a channel that the cell keeps for data
EDGE_HZ = 20_000


def tetra_cells() -> list[tetra_synth.Cell]:
    near = mle.Neighbour(3, mac.carrier_fields(NEXT)[1], band=4, offset=3, la=8, load=1)
    one = {"mcc": 901, "mnc": 9999, "colour": 3, "la": 7}
    return [
        tetra_synth.Cell(**one, dl_hz=MAIN, neighbours=[near], assigns=(MAIN, TRAFFIC, FAR)),
        tetra_synth.Cell(**one, dl_hz=TRAFFIC, main_hz=MAIN, traffic_share=0.6),
        tetra_synth.Cell(**one, dl_hz=FAR, main_hz=MAIN, traffic_share=0.3),
        tetra_synth.Cell(mcc=901, mnc=9999, colour=4, la=8, dl_hz=NEXT, traffic_share=0.2),
        tetra_synth.Cell(mcc=901, mnc=8888, colour=9, la=70, dl_hz=CLOSED, encrypted_share=1.0),
    ]


def dmr_channels() -> list[dmr_synth.Channel]:
    five, six = SystemCode(1, 31, 5), SystemCode(1, 31, 6)
    return [
        dmr_synth.Channel(
            CONTROL,
            3,
            ("control", "idle"),
            system=five,
            neighbours=((six, 44),),
            plan=((206, int(GRANTED)), (44, int(SITE_6))),
            grants=(206,),
            own_control=(ControlChannel(12, 3, True),),
        ),
        dmr_synth.Channel(GRANTED, 3, ("encrypted", "idle"), system=five, fid=0x10),
        dmr_synth.Channel(SITE_6, 4, ("control", "idle"), system=six),
        dmr_synth.Channel(REPEATER, 1, ("voice", "idle")),
    ]


def tetrapol_carriers() -> list[tetrapol_synth.Carrier]:
    number = tetrapol_synth.channel_number
    one = {"country": 99, "network": 1, "version": 1, "base_network": 3, "switch": 2}
    grants = [link.Grant(number(hz), code, True) for hz, code in POL_TRAFFIC.items()]
    return [
        tetrapol_synth.Carrier(
            POL_CELL,
            21,
            link.SystemInfo(False, **one, location_area=7, station=5),
            neighbours=(link.Neighbour(number(POL_NEXT)),),
            grants=tuple(grants),
            own=(link.OwnChannel(number(POL_DATA[0]), POL_DATA[1], "data"),),
            busy=0.6,
        ),
        tetrapol_synth.Carrier(
            POL_NEXT, 22, link.SystemInfo(False, **one, location_area=8, station=6), busy=0.2
        ),
        *(tetrapol_synth.Carrier(hz, code) for hz, code in POL_TRAFFIC.items()),
        tetrapol_synth.Carrier(*POL_DATA, data=True),
    ]


def scene(centre_hz: float, rate: float, seconds: float, seed: int = 1) -> np.ndarray:
    """What a radio tuned to centre_hz receives, noise included."""
    half = rate / 2 - EDGE_HZ
    cells = [c for c in tetra_cells() if abs(c.dl_hz - centre_hz) < half]
    channels = [c for c in dmr_channels() if abs(c.freq_hz - centre_hz) < half]
    carriers = [c for c in tetrapol_carriers() if abs(c.hz - centre_hz) < half]
    n = round(seconds * rate)
    r = np.random.default_rng(seed)
    x = 0.01 * (r.normal(size=n) + 1j * r.normal(size=n))
    if cells:
        part = tetra_synth.scene([(c, 0.0) for c in cells], centre_hz, rate, seconds, seed=seed)
        x[: len(part)] += part[:n]
    if channels:
        part = dmr_synth.scene(channels, centre_hz, rate, seconds, seed=seed)
        x[: len(part)] += 0.3 * part[:n]
    if carriers:
        x += tetrapol_synth.scene(carriers, centre_hz, rate, seconds, seed=seed)[:n]
    return x.astype(np.complex64)


class Radio:
    """A made-up radio. It is as fast as the computer unless `realtime` is set."""

    def __init__(self, rate: float = WANTED_RATE, ppm: float = 0.0, realtime: bool = False):
        self.rate, self.ppm, self.realtime = rate, ppm, realtime
        self.hz = 0.0
        self.blocks: dict[float, np.ndarray] = {}
        self.description = f"made-up radio, {rate / 1e6:g} MS/s, clock {ppm:+g} ppm"

    @classmethod
    def parse(cls, text: str) -> Radio:
        """sim, or sim:ppm=1.5,rate=2.4M,realtime=1"""
        given = dict(p.partition("=")[::2] for p in text.partition(":")[2].split(",") if p)
        if extra := given.keys() - {"ppm", "rate", "realtime"}:
            raise WatchError(f"sim takes ppm, rate and realtime, not {', '.join(sorted(extra))}")
        rate = parse_hz(given.get("rate", WANTED_RATE))
        if not 1e6 <= rate <= 5e6:
            raise WatchError("a made-up radio samples at 1 to 5 MS/s")
        return cls(rate, float(given.get("ppm", 0)), given.get("realtime") == "1")

    def tune(self, hz: float) -> None:
        self.hz = hz

    def read(self, n: int) -> np.ndarray:
        if self.hz not in self.blocks:
            x = scene(self.hz, self.rate, n / self.rate)
            if self.ppm:  # a fast clock tunes too low, so everything appears higher
                x = x * np.exp(2j * np.pi * self.ppm * 1e-6 * self.hz * np.arange(n) / self.rate)
            self.blocks[self.hz] = x.astype(np.complex64)
        self.skip(n)
        return self.blocks[self.hz]

    def skip(self, n: int) -> None:
        time.sleep(n / self.rate if self.realtime else 0.001)

    def close(self) -> None:
        self.blocks.clear()


def demo() -> dict:
    """Two made-up radios share the scene: one stays on the control channels' slices."""
    heard: dict[str, dict[int, dict]] = {"tetra": {}, "dmr": {}, "tetrapol": {}}
    errors = []

    def listen(radio: Radio, slices: list[str]) -> None:
        def keep(line: dict) -> None:
            rows = line["result"]["channels" if line["name"] == "dmr" else "carriers"]
            if line["name"] == "dmr":
                errors.append(line["result"].get("radio_error_ppm"))
            step = 5000 if line["name"] == "tetrapol" else 6250
            for row in rows:
                heard[line["name"]][round(row["frequency_hz"] / step) * step] = row

        def captures():
            for s in map(Slice.parse, slices):
                radio.tune(s.hz)
                yield s, False, radio.read(int(BLOCK_S * radio.rate)), time.time()

        watch(captures(), radio.rate, emit=keep)

    listen(Radio(1.024e6), ["tetra:420.3M", "dmr:456.4M", "tetrapol:391M"])
    listen(
        Radio(1.024e6, ppm=2.0), ["tetra:426.6M", "tetra:424.2M", "dmr:460.5M", "tetrapol:393.6M"]
    )
    tetra, dmr, tetrapol = heard["tetra"], heard["dmr"], heard["tetrapol"]
    cell = tetrapol.get(int(POL_CELL), {})
    main, control = tetra.get(int(MAIN), {}), dmr.get(int(CONTROL), {})
    checks = {
        "control_channel_names_the_next_cell": [
            n["main_carrier_hz"] for n in main.get("neighbours", [])
        ]
        == [NEXT],
        "control_channel_names_its_traffic_carriers": [
            g["carrier_hz"] for g in main.get("granted", [])
        ]
        == [MAIN, TRAFFIC, FAR],
        "second_radio_hears_what_the_first_was_told": tetra.get(int(FAR), {}).get("cell_hz") == MAIN
        and int(NEXT) in tetra,
        "dmr_grant_has_a_frequency": [g["channel"] for g in control.get("granted", [])] == [206]
        and {"channel": 206, "frequency_hz": int(GRANTED)} in control.get("channel_plan", []),
        "second_radio_hears_the_granted_channel": dmr.get(int(GRANTED), {}).get("system")
        == {"model": "small", "net": 31, "site": 5},
        "radio_error_from_tetra_corrects_dmr": errors[-1] is not None
        and abs(errors[-1] - 2.0) < 0.3
        and abs(dmr.get(int(GRANTED), {}).get("frequency_hz", 0) - GRANTED) < 150,
        "tetrapol_cell_names_the_next_one_by_number": cell.get("site") == "3-2-5"
        and cell.get("neighbours") == [tetrapol_synth.channel_number(POL_NEXT)]
        and tetrapol.get(int(POL_NEXT), {}).get("site") == "3-2-6",
        "tetrapol_calls_are_marked_as_encrypted": [closed > 0 for *_, closed, _ in cell["granted"]]
        == [True] * 3
        if cell
        else False,
        "tetrapol_data_channel_is_named_and_heard": [o[1] for o in cell.get("own", [])]
        == [tetrapol.get(int(POL_DATA[0]), {}).get("scrambling_code")]
        == [POL_DATA[1]],
        "tetrapol_traffic_is_heard": all(
            tetrapol.get(int(hz), {}).get("scrambling_code") == code
            for hz, code in POL_TRAFFIC.items()
        ),
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "heard": {k: sorted(v) for k, v in heard.items()},
    }
