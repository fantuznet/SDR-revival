"""Made-up TETRA base-station carriers, for tests and demos without a radio.

The generator builds real downlink timing (slots, frames, multiframes),
synchronisation bursts with the network identity and SYSINFO, and normal
bursts carrying either signalling (MAC-RESOURCE PDUs, a chosen share of
them flagged encrypted, plus null PDUs) or random bits marked as traffic.
A cell with neighbours announces them once per multiframe, and one with
`assigns` sends its (made-up) radios to those carriers.
Its bit stream can also be written one byte per bit, the input format of
osmo-tetra's `tetra-rx`, which CI uses to check this encoder against an
independent decoder.

It never transmits: the output is a file. Encrypted-looking PDUs carry
random bytes; there is no cipher anywhere in this package.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import coding, mac, mle, phy

MAX_SECONDS = 60.0
MAX_RATE = 10e6
MAX_SAMPLES = 40_000_000  # one synthesised recording, ~320 MB as complex64


@dataclass
class Cell:
    """One base station's main carrier as the generator should invent it."""

    mcc: int = 901  # 901 is the ITU's shared (non-country) code: obviously made up
    mnc: int = 9999
    colour: int = 1
    dl_hz: float = 392_512_500.0
    la: int = 1001
    duplex: int = 0
    reverse: int = 0
    services: list[str] = field(
        default_factory=lambda: [
            "registration mandatory",
            "system-wide services",
            "voice service",
            "packet data (SNDCP)",
        ]
    )
    encrypted_share: float = 0.0  # of MAC-RESOURCE PDUs
    traffic_share: float = 0.0  # of slots in frames 1-17
    busy_share: float = 0.5  # control slots with a PDU rather than a null PDU
    security: mac.Security | None = None  # of a cell that offers encryption
    neighbours: list[mle.Neighbour] = field(default_factory=list)
    main_hz: float | None = None  # the cell's main carrier, if this is another of its carriers
    assigns: tuple[float, ...] = ()  # carriers it sends radios to, in turn

    def sysinfo(self, hyperframe: int = 0, extended: bool = False) -> mac.SysInfo:
        band, carrier, offset = mac.carrier_fields(self.main_hz or self.dl_hz)
        services = list(self.services)
        if (self.encrypted_share > 0 or self.security) and mac.AIR_ENCRYPTION not in services:
            services.append(mac.AIR_ENCRYPTION)
        option = {}
        if extended and self.security:
            option = {"option": mac.EXTENDED_SERVICES, "option_value": self.security.raw()}
        return mac.SysInfo(
            main_carrier=carrier,
            band=band,
            offset=offset,
            duplex=self.duplex,
            reverse=self.reverse,
            ms_txpwr=4,
            rxlev_min=3,
            hyperframe=hyperframe,
            la=self.la,
            services=mac.services_mask(services),
            **option,
        )


def _resource_pdu(r: np.random.Generator, enc: int, to_hz: float | None = None) -> list[int]:
    n = coding.SCH_F.n_type1
    body = mac.resource_header(enc, length_ind=33, address_type=1)
    body[2] = 1  # fill bits follow the 33 octets
    body += [int(b) for b in r.integers(0, 2, 24)]  # made-up address
    body += [0, 0]  # no power control, no slot grant
    if to_hz and not enc:
        band, carrier, offset = mac.carrier_fields(to_hz)
        body += [1, *mle.allocation(carrier, band, offset)]
    else:
        body += [0]  # no channel allocation
    body += [int(b) for b in r.integers(0, 2, 33 * 8 - len(body))]
    body += [1]
    return body + [0] * (n - len(body))


def slot_bits(cell: Cell, seconds: float, seed: int | None = 1, start_mn: int = 1) -> np.ndarray:
    """The 510-bit slots of `seconds` of continuous downlink, concatenated."""
    r = np.random.default_rng(seed)
    n_slots = max(4, round(seconds * phy.SYMBOL_RATE / phy.SLOT_SYMBOLS))
    net = coding.scramble_seed(cell.mcc, cell.mnc, cell.colour)
    out = np.empty(n_slots * phy.SLOT_BITS, np.uint8)
    tn, fn, mn = 1, 1, start_mn
    pdus = 0
    near = []  # the neighbour cells, on timeslot 1 from frame 1 on
    if cell.neighbours:
        near = mle.fragments(mle.sdu(mle.Broadcast(neighbours=cell.neighbours)), 268)
    for i in range(n_slots):
        if fn == 18 and tn in (4 - ((mn + 1) % 4), 4 - ((mn + 3) % 4)):
            sync = mac.Sync(
                cell.mcc, cell.mnc, cell.colour, tn=tn, fn=fn, mn=mn, nwrk_broadcast=2 * bool(near)
            )
            info = cell.sysinfo(extended=mn % 3 == 2)  # the other options are sent more often
            blk1 = coding.BSCH.encode(np.array(sync.bits(), np.uint8), coding.BSCH_SEED)
            blk2 = coding.SCH_HD.encode(np.array(info.bits(), np.uint8), net)
            bb = coding.scramble(coding.rm3014_encode(mac.AccessAssign().bits()), net)
            burst = phy.sync_burst(blk1, bb, blk2)
        elif fn == 18:
            half = np.array(mac.null_pdu_bits(coding.SCH_HD.n_type1), np.uint8)
            blk = coding.SCH_HD.encode(half, net)
            bb = coding.scramble(coding.rm3014_encode(mac.AccessAssign().bits()), net)
            burst = phy.normal_burst(blk, bb, blk, split=True)
        elif tn == 1 and fn <= len(near):
            blk = coding.SCH_F.encode(np.array(near[fn - 1], np.uint8), net)
            bb = coding.scramble(coding.rm3014_encode(mac.AccessAssign().bits()), net)
            burst = phy.normal_burst(blk[:216], bb, blk[216:], split=False)
        elif r.random() < cell.traffic_share:
            aach = mac.AccessAssign(header=1, field1=int(r.integers(4, 64)), field2=0)
            bb = coding.scramble(coding.rm3014_encode(aach.bits()), net)
            data = r.integers(0, 2, 432).astype(np.uint8)  # stands in for coded speech
            burst = phy.normal_burst(data[:216], bb, data[216:], split=False)
        else:
            if r.random() < cell.busy_share:
                enc = int(r.integers(1, 4)) if r.random() < cell.encrypted_share else 0
                to_hz = cell.assigns[pdus % len(cell.assigns)] if cell.assigns else None
                pdu = _resource_pdu(r, enc, to_hz)
                pdus += 1
            else:
                pdu = mac.null_pdu_bits(coding.SCH_F.n_type1)
            blk = coding.SCH_F.encode(np.array(pdu, np.uint8), net)
            bb = coding.scramble(coding.rm3014_encode(mac.AccessAssign().bits()), net)
            burst = phy.normal_burst(blk[:216], bb, blk[216:], split=False)
        out[i * phy.SLOT_BITS : (i + 1) * phy.SLOT_BITS] = burst
        tn += 1
        if tn > 4:
            tn, fn = 1, fn + 1
            if fn > 18:
                fn, mn = 1, mn % 60 + 1
    return out


def iq(
    bits: np.ndarray,
    rate: float = 144_000.0,
    offset_hz: float = 0.0,
    snr_db: float | None = 30.0,
    seed: int | None = 1,
    power: float = 0.05,
) -> np.ndarray:
    """Baseband samples at `rate` with the carrier at offset_hz and noise for snr_db.

    SNR is measured in the 18 kHz symbol-rate bandwidth.
    """
    if not 36_000 <= rate <= MAX_RATE:
        raise ValueError("rate must be between 36 kS/s and 10 MS/s")
    if abs(offset_hz) > rate / 2 - 15_000:
        raise ValueError("the carrier must sit inside the recording's bandwidth")
    sps = 8
    base = phy.modulate(bits, sps) * math.sqrt(power)
    base_rate = phy.SYMBOL_RATE * sps
    n_out = round(len(base) * rate / base_rate)
    if n_out > MAX_SAMPLES:
        raise ValueError("too many samples: shorten the recording or lower the rate")
    spec = np.fft.fft(base)
    out_spec = np.zeros(n_out, complex)
    half = min(len(base), n_out) // 2
    out_spec[:half] = spec[:half]
    out_spec[-half:] = spec[-half:]
    x = np.fft.ifft(out_spec) * (n_out / len(base))
    if offset_hz:
        x *= np.exp(2j * math.pi * offset_hz * np.arange(n_out) / rate)
    if snr_db is None:
        return x.astype(np.complex64)
    r = np.random.default_rng(seed)
    noise_density = power / 10 ** (snr_db / 10) / phy.SYMBOL_RATE  # W/Hz
    sigma = math.sqrt(noise_density * rate / 2)
    x += r.normal(0, sigma, n_out) + 1j * r.normal(0, sigma, n_out)
    return x.astype(np.complex64)


def scene(
    cells: list[tuple[Cell, float]],
    centre_hz: float,
    rate: float = 2.048e6,
    seconds: float = 3.0,
    snr_db: float = 25.0,
    seed: int = 1,
) -> np.ndarray:
    """Several carriers in one wideband recording: [(cell, level dB)], noise once.

    snr_db is that of a 0 dB carrier; a cell at -10 dB is 10 dB weaker.
    Every carrier sends sync bursts, a traffic carrier (`main_hz` set) too.
    """
    if not cells:
        raise ValueError("a scene needs at least one cell")
    total = None
    power = 0.02
    for i, (cell, level) in enumerate(cells):
        bits = slot_bits(cell, seconds, seed=seed + i, start_mn=1 + 7 * i)
        x = iq(
            bits,
            rate,
            cell.dl_hz - centre_hz,
            snr_db=None,
            power=power * 10 ** (level / 10),
        )
        total = x if total is None else total[: len(x)] + x[: len(total)]
    r = np.random.default_rng(seed)
    sigma = math.sqrt(power / 10 ** (snr_db / 10) / phy.SYMBOL_RATE * rate / 2)
    n = len(total)
    return (total + r.normal(0, sigma, n) + 1j * r.normal(0, sigma, n)).astype(np.complex64)
