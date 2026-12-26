"""Read one TETRA downlink carrier from IQ samples: who runs it and how it is used.

The receiver finds the slot grid from the training sequences, reads every
synchronisation burst's BSCH (network identity, no key needed), then uses
that identity to descramble the rest: SYSINFO, the access-assignment field
of every slot (control or traffic), the header of each signalling PDU
(clear or encrypted), the neighbour cells the network announces to
everybody and the carriers it sends radios to (mle.py). Traffic slots are counted and skipped; nothing of a
call's content is decoded, and MAC addresses are never read out.

Budgets: at most MAX_SECONDS of a recording are read, in chunks of
CHUNK_SLOTS slots, so memory stays bounded whatever the file size.
"""

from __future__ import annotations

import json
import math
from collections import Counter

import numpy as np

from . import coding, mac, mle, phy

SPS = 8
WORK_RATE = phy.SYMBOL_RATE * SPS  # 144 kS/s
CHUNK_SLOTS = 24
MARGIN_SLOTS = 2
MAX_SECONDS = 120.0
TS_THRESHOLD = 0.55  # normalised training-sequence match needed to accept a slot
RM_BATCH = 256

COUNTRIES = {  # mobile country codes heard in and around the box's region
    208: "France",
    222: "Italy",
    228: "Switzerland",
    232: "Austria",
    262: "Germany",
    270: "Luxembourg",
    295: "Liechtenstein",
    901: "international / test",
}


def _ts_corr(soft: np.ndarray, ts: np.ndarray, offset: int) -> np.ndarray:
    """Normalised match of training sequence ts at bit offset+p for every slot start p."""
    ref = 2.0 * ts - 1.0
    n = len(soft) - phy.SLOT_BITS + 1
    if n <= 0:
        return np.zeros(0)
    c = np.correlate(soft[offset:], ref, mode="valid")[:n]
    return c / len(ts)


def find_slots(soft: np.ndarray) -> tuple[int, list[tuple[int, str, float]]]:
    """Grid phase and [(bit start, 'sb'|'n'|'p', score)] of the slots in a soft-bit run."""
    cy = _ts_corr(soft, phy.Y_TS, phy.SB_Y.start)
    cn = _ts_corr(soft, phy.N_TS, phy.ND_TS.start)
    cp = _ts_corr(soft, phy.P_TS, phy.ND_TS.start)
    if not len(cy):
        return 0, []
    best = np.maximum(np.maximum(cy, cn), cp)
    best[1::2] = -1  # bursts start on a symbol boundary: even bit positions
    folded = np.full(phy.SLOT_BITS, -1e9)
    for phase in range(0, phy.SLOT_BITS, 2):
        vals = best[phase :: phy.SLOT_BITS]
        if len(vals):
            folded[phase] = float(np.sum(np.clip(vals, 0, None)))
    phase = int(np.argmax(folded))
    slots = []
    for p in range(phase, len(best), phy.SLOT_BITS):
        scores = {"sb": cy[p], "n": cn[p], "p": cp[p]}
        kind = max(scores, key=scores.get)
        if scores[kind] >= TS_THRESHOLD:
            slots.append((p, kind, float(scores[kind])))
    return phase, slots


class _Slots:
    """Soft bits of every accepted slot, keyed by absolute slot time."""

    def __init__(self):
        self.items: dict[int, tuple[str, np.ndarray]] = {}
        self.freq: list[float] = []
        self.quality: list[float] = []


def _chunks(x: np.ndarray, rate: float, offset_hz: float, acc: _Slots) -> None:
    slot_s = phy.SLOT_SYMBOLS / phy.SYMBOL_RATE
    step = round(CHUNK_SLOTS * slot_s * rate)
    margin = round(MARGIN_SLOTS * slot_s * rate)
    for start in range(0, max(1, len(x) - margin), step):
        lo = max(0, start - margin)
        seg = x[lo : start + step + margin]
        if len(seg) < 3 * phy.SLOT_SYMBOLS * rate / phy.SYMBOL_RATE:
            break
        y = phy.resample_band(seg, rate, offset_hz, WORK_RATE)
        d, fres, q = phy.demod_symbols(y, SPS)
        acc.freq.append(fres)
        acc.quality.append(q)
        if q < 0.2:
            continue  # not pi/4-DQPSK here, or far too weak
        soft = phy.soft_bits(d)
        _, slots = find_slots(soft)
        for p, kind, _score in slots:
            t = lo / rate + (p // 2 + 1) / phy.SYMBOL_RATE  # time of the burst's start
            if not (start / rate - slot_s / 2 <= t < (start + step) / rate - slot_s / 2):
                continue  # belongs to the neighbouring chunk
            key = round(t / slot_s)
            acc.items.setdefault(key, (kind, soft[p : p + phy.SLOT_BITS].copy()))


def _classify(sysinfo: dict | None, clear: int, encrypted: int) -> str:
    air = bool(sysinfo and sysinfo.get("air_encryption"))
    if clear + encrypted == 0:
        return "unknown: no signalling PDUs decoded"
    if encrypted == 0:
        if air:
            return "air encryption offered by the cell; all signalling seen was clear"
        return "clear: no air-interface encryption offered or seen"
    if clear == 0:
        return "signalling encrypted"
    return "mixed: some signalling encrypted"


def decode_iq(
    x: np.ndarray,
    rate: float,
    centre_hz: float = 0.0,
    offset_hz: float | None = None,
    search_hz: float = 12_000.0,
    refine: bool = True,
) -> dict:
    """Describe the TETRA carrier at offset_hz from the recording's centre.

    offset_hz None means "the strongest carrier within +-search_hz". A
    typed offset is refined by up to 6 kHz (the radio's frequency error)
    unless refine is False (the error is already known and applied).
    """
    if rate < 36_000:
        raise ValueError("TETRA needs at least 36 kS/s (two samples per symbol)")
    x = np.asarray(x)[: int(MAX_SECONDS * rate)]
    probe = x[: int(min(len(x), 0.5 * rate))]
    if offset_hz is None:
        offset_hz = phy.coarse_offset(probe, rate, search_hz)
    elif refine:  # refine a typed channel by the radio's frequency error
        near = phy.resample_band(probe, rate, offset_hz, 4 * 25_000)
        offset_hz += phy.coarse_offset(near, 4 * 25_000, 6_000)
    acc = _Slots()
    _chunks(x, rate, offset_hz, acc)
    report: dict = {
        "frequency_hz": centre_hz + offset_hz + (float(np.median(acc.freq)) if acc.freq else 0),
        "offset_hz": offset_hz,
        "seconds": len(x) / rate,
        "modulation_quality": round(float(np.median(acc.quality)), 3) if acc.quality else 0.0,
        "slots": len(acc.items),
    }
    keys = sorted(acc.items)
    sb = [k for k in keys if acc.items[k][0] == "sb"]
    report["sync_bursts"] = len(sb)
    syncs = []
    if sb:
        res = coding.BSCH.decode(np.array([acc.items[k][1][phy.SB_BLK1] for k in sb]), 3)
        syncs = [mac.Sync.parse(bits) for bits, ok in res if ok]
    report["bsch_ok"] = len(syncs)
    if not syncs:
        report["tetra"] = bool(report["modulation_quality"] > 0.5 and len(keys) > 8)
        report["note"] = (
            "pi/4-DQPSK slots found but no readable sync burst: a traffic carrier, "
            "a weak signal, or too short a recording (sync bursts come once per frame 18)"
            if report["tetra"]
            else "no TETRA downlink found here"
        )
        return report
    ident = Counter((s.mcc, s.mnc, s.colour) for s in syncs).most_common(1)[0][0]
    first = next(s for s in syncs if (s.mcc, s.mnc, s.colour) == ident)
    report["tetra"] = True
    report["network"] = {
        "mcc": first.mcc,
        "mnc": first.mnc,
        "country": COUNTRIES.get(first.mcc),
        "colour_code": first.colour,
        "sharing": mac.SHARING[first.sharing],
        "cell_service_level": mac.SERVICE_LEVEL[first.service_level],
        "neighbour_broadcast": bool(first.nwrk_broadcast & 2),
        "neighbour_enquiry": bool(first.nwrk_broadcast & 1),
        "late_entry": bool(first.late_entry),
    }
    seed = coding.scramble_seed(*ident)
    _signalling(acc, keys, seed, report)
    return report


def _signalling(acc: _Slots, keys: list[int], seed: int, report: dict) -> None:
    usage: Counter = Counter()
    pdus: Counter = Counter()
    enc_modes: Counter = Counter()
    crc_fail = 0
    # Access-assignment field of every slot.
    bbs = []
    for k in keys:
        kind, s = acc.items[k]
        bbs.append(s[phy.SB_BB] if kind == "sb" else np.concatenate([s[phy.ND_BB1], s[phy.ND_BB2]]))
    aach: dict[int, mac.AccessAssign] = {}
    for i in range(0, len(keys), RM_BATCH):
        soft = coding.descramble_soft(bbs[i : i + RM_BATCH], seed)
        decoded = coding.rm3014_decode_many(soft)
        for k, bits, errs in zip(keys[i : i + RM_BATCH], *decoded, strict=True):
            if errs <= 6:
                aach[k] = mac.AccessAssign.parse(bits)
    half: list[tuple[int, np.ndarray]] = []
    full: list[tuple[int, np.ndarray]] = []
    for k in keys:
        kind, s = acc.items[k]
        a = aach.get(k)
        usage[a.downlink if a else "unreadable"] += 1
        if a and a.downlink == "traffic":
            continue  # a call: counted, never decoded
        if kind == "sb":
            half.append((k, s[phy.SB_BLK2]))
        elif kind == "p":
            half += [(k, s[phy.ND_BLK1]), (k, s[phy.ND_BLK2])]
        else:
            full.append((k, np.concatenate([s[phy.ND_BLK1], s[phy.ND_BLK2]])))
    sysinfos = []
    read: list[tuple[int, np.ndarray | None]] = []
    for ch, blocks in ((coding.SCH_HD, half), (coding.SCH_F, full)):
        if not blocks:
            continue
        decoded = ch.decode(np.array([soft for _, soft in blocks]), seed)
        for (k, _), (bits, ok) in zip(blocks, decoded, strict=True):
            read.append((k, bits if ok else None))
            if not ok:
                crc_fail += 1
                continue
            summ = mac.summarise(bits)
            pdus[summ.kind] += 1
            if summ.kind == "resource":
                enc_modes[summ.encryption] += 1
            elif summ.kind == "broadcast" and summ.extra.get("type") == "sysinfo":
                sysinfos.append(mac.SysInfo.parse(bits))
    cell = None
    if sysinfos:
        common = Counter(json.dumps(s.describe(), sort_keys=True) for s in sysinfos)
        cell = json.loads(common.most_common(1)[0][0])
        cell["is_main_carrier"] = abs(cell["main_carrier_hz"] - report["frequency_hz"]) < 5_000
        classes = Counter(json.dumps(sec) for s in sysinfos if (sec := s.security()))
        cell["security"] = json.loads(classes.most_common(1)[0][0]) if classes else None
    report["cell"] = cell
    report["neighbours"], report["granted"] = _layout(read, sysinfos, report["network"])
    clear = enc_modes.get(0, 0)
    encrypted = sum(v for m, v in enc_modes.items() if m)
    report["signalling"] = {
        "pdus": dict(pdus),
        "clear": clear,
        "encrypted": encrypted,
        "encrypted_share": round(encrypted / (clear + encrypted), 3) if clear + encrypted else None,
        "crc_failures": crc_fail,
    }
    total = sum(v for k, v in usage.items() if k != "unreadable")
    report["slot_usage"] = dict(usage)
    report["traffic_share"] = round(usage["traffic"] / total, 3) if total else None
    report["encryption"] = _classify(cell, clear, encrypted)


def _layout(read: list, sysinfos: list[mac.SysInfo], network: dict) -> tuple[list, list]:
    """The neighbour cells the network announced, the newest word of each, and the
    carriers the cell sent radios to, with how often."""
    found: dict[tuple, dict] = {}
    messages = mle.Assembler()
    ident = (network["mcc"], network["mnc"])
    for k, bits in sorted(read, key=lambda b: b[0]):
        for message in messages.push(k % mle.FRAME_SLOTS, k, bits):
            for n in message.neighbours:
                row = n.describe(sysinfos[0] if sysinfos else None, ident)
                found[row["network"], n.cell_id, n.main_carrier] = row
    near = sorted(found.values(), key=lambda r: (r["main_carrier_hz"] or 0, r["cell_id"]))
    sent: Counter = Counter()
    for (carrier, band, offset), times in messages.granted.items():
        if band is None and sysinfos:
            band, offset = sysinfos[0].band, sysinfos[0].offset
        if band is not None:
            sent[mac.downlink_hz(band, carrier, offset)] += times
    return near, [{"carrier_hz": hz, "times": n} for hz, n in sorted(sent.items())]


def decode_recording(meta_path, offset_hz: float | None = None, search_hz: float = 12_000.0):
    from .. import sigmf_io

    meta = sigmf_io.read_meta(meta_path)
    rate = float(meta["sample_rate"])
    x = sigmf_io.read_samples(meta_path, 0, int(MAX_SECONDS * rate))
    out = decode_iq(x, rate, float(meta["frequency"] or 0), offset_hz, search_hz)
    out["recording"] = str(meta_path)
    return out


def describe_freq(hz: float) -> str:
    return f"{hz / 1e6:.4f} MHz" if math.isfinite(hz) else "?"
