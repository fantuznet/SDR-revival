"""Capture files of other tools, to and from SigMF.

Flipper Zero .sub (Flipper SubGhz RAW/Key File, version 1)
    Text. `Frequency:` in Hz, `Preset:` (OOK or 2-FSK on the CC1101) and,
    for RAW files, `RAW_Data:` lines of signed durations in microseconds:
    positive = carrier on (or the upper FSK tone), negative = off; up to
    512 values per line. BinRAW files hold `Bit_RAW`/`Data_RAW` blocks at
    one `TE` per bit. Key files only name a decoded protocol (no timings).

PortaPack Mayhem .C16 / .C8 (+ .TXT)
    Interleaved signed I/Q, 16 bit little-endian or 8 bit, with a .TXT of the
    same name holding `center_frequency=` and `sample_rate=` lines (and
    `latitude=`/`longitude=` when the PortaPack had a GPS fix).

A .sub becomes IQ by keying a carrier (OOK) or switching between two tones
(FSK) with the durations; IQ becomes a .sub through the envelope (OOK) or
the sign of the instantaneous frequency (FSK) with hysteresis, see
iq_to_pulses(). Converting with sdrdsp only changes the file: playing a
.sub back over the air is not part of this tool.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from .. import sigmf_io
from .common import GadgetError, fm_demod, lowpass, mix, smooth, strongest_offset

SUB_MAX_PER_LINE = 512
FSK_PRESETS = {
    "FuriHalSubGhzPreset2FSKDev238Async": 2.38e3,
    "FuriHalSubGhzPreset2FSKDev12KAsync": 12e3,
    "FuriHalSubGhzPreset2FSKDev476Async": 47.6e3,
}
OOK_PRESETS = ("FuriHalSubGhzPresetOok270Async", "FuriHalSubGhzPresetOok650Async")
DEFAULT_PRESET = "FuriHalSubGhzPresetOok650Async"


# -- pulse lists --------------------------------------------------------------------


def normalise(durations) -> list[int]:
    """Merge neighbours of the same sign, drop zeros, start with a mark."""
    out: list[int] = []
    for d in durations:
        d = round(d)
        if d == 0:
            continue
        if out and (out[-1] > 0) == (d > 0):
            out[-1] += d
        else:
            out.append(d)
    while out and out[0] < 0:
        out.pop(0)
    return out


# -- Flipper .sub ----------------------------------------------------------------------


def parse_sub(text: str) -> dict:
    """A .sub file as a dict: header fields plus 'durations' (µs) when it has timings."""
    fields: dict[str, str] = {}
    raw: list[int] = []
    bin_blocks: list[tuple[int, list[int]]] = []
    pending_bits = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "RAW_Data":
            raw += [int(v) for v in value.split()]
        elif key == "Bit_RAW":
            pending_bits = int(value)
        elif key == "Data_RAW":
            data = [int(b, 16) for b in value.split()]
            bin_blocks.append((pending_bits, data))
        else:
            fields[key] = value
    if not fields.get("Filetype", "").startswith("Flipper SubGhz"):
        raise GadgetError("not a Flipper Sub-GHz file (Filetype: Flipper SubGhz ...)")
    out: dict = {
        "filetype": fields.get("Filetype"),
        "version": int(fields.get("Version", "1")),
        "frequency": float(fields.get("Frequency", "0")),
        "preset": fields.get("Preset", ""),
        "protocol": fields.get("Protocol", ""),
        "fields": fields,
    }
    if raw:
        out["durations"] = normalise(raw)
    elif bin_blocks:
        te = int(fields.get("TE", "0"))
        if te <= 0:
            raise GadgetError("BinRAW file without a TE")
        out["durations"] = binraw_to_durations(bin_blocks, te)
    return out


def binraw_to_durations(blocks, te: int) -> list[int]:
    """Bit_RAW/Data_RAW blocks (1 = carrier for one TE) to signed durations,
    with a 10 TE gap between blocks."""
    out: list[int] = []
    for nbits, data in blocks:
        for i in range(nbits):
            bit = (data[i // 8] >> (7 - i % 8)) & 1
            out.append(te if bit else -te)
        out.append(-10 * te)
    return normalise(out)


def write_sub(durations, frequency: float, preset: str = DEFAULT_PRESET, comment: str = "") -> str:
    d = normalise(durations)
    if not d:
        raise GadgetError("no pulses to write")
    lines = ["Filetype: Flipper SubGhz RAW File", "Version: 1"]
    if comment:
        lines.append(f"# {comment}")
    lines += [f"Frequency: {round(frequency)}", f"Preset: {preset}", "Protocol: RAW"]
    for i in range(0, len(d), SUB_MAX_PER_LINE):
        lines.append("RAW_Data: " + " ".join(str(v) for v in d[i : i + SUB_MAX_PER_LINE]))
    return "\n".join(lines) + "\n"


# -- pulses <-> IQ ---------------------------------------------------------------------


def pulses_to_iq(
    durations,
    rate: float,
    fsk_dev: float | None = None,
    offset: float = 0.0,
    max_gap_us: float = 100_000,
    lead_us: float = 2000,
    fsk_gap_us: float = 2000,
    noise: float = 0.0,
    seed: int = 1,
) -> np.ndarray:
    """Key a carrier (OOK) or switch two tones +-fsk_dev (FSK) with the durations.

    Gaps longer than max_gap_us are shortened (a .sub often starts with
    seconds of silence); lead_us of silence goes before and after. In FSK,
    spaces of fsk_gap_us or more switch the carrier off.
    """
    levels = []  # (state, samples, carrier on)
    lead = int(lead_us * 1e-6 * rate)
    if lead:
        levels.append((0, lead, 0))
    for d in normalise(durations):
        us = min(abs(d), max_gap_us) if d < 0 else d
        # FSK: a long space is the transmitter resting, not the lower tone.
        keyed = 1 if (d > 0 or (fsk_dev and -d < fsk_gap_us)) else 0
        levels.append((1 if d > 0 else 0, max(1, round(us * 1e-6 * rate)), keyed))
    if lead:
        levels.append((0, lead, 0))
    if not levels:
        return np.zeros(0, np.complex64)
    state = np.concatenate([np.full(n, s, np.int8) for s, n, _ in levels])
    keyed = np.concatenate([np.full(n, k, np.int8) for _, n, k in levels])
    n = np.arange(state.size)
    if fsk_dev:
        f = offset + np.where(state > 0, fsk_dev, -fsk_dev)
        iq = keyed * np.exp(2j * np.pi * np.cumsum(f) / rate)
    else:
        iq = state * np.exp(2j * np.pi * offset * n / rate)
    iq = (0.7 * iq).astype(np.complex64)
    if noise:
        rng = np.random.default_rng(seed)
        iq += (noise * (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size))).astype(
            np.complex64
        )
    return iq


def iq_to_pulses(
    iq: np.ndarray,
    rate: float,
    mode: str = "ook",
    offset: float | None = None,
    bw: float = 200e3,
    min_us: float = 20.0,
) -> list[int]:
    """Signed durations (µs) of a recording: envelope (OOK) or tone (FSK).

    offset: where the signal sits (Hz from centre); None finds the strongest
    peak. The level threshold sits halfway (in dB) between the noise floor and
    the bursts (at most 12 dB under the bursts), with a little hysteresis, so weak
    and strong signals both work.
    Marks or spaces shorter than min_us are glitches and are merged away.
    """
    if iq.size < 64:
        return []
    if offset is None:
        offset = strongest_offset(iq, rate)
    y = lowpass(mix(iq, rate, offset), rate, min(bw, rate * 0.9))
    win = max(1, int(rate * min_us * 0.5e-6))
    env = smooth(np.abs(y), win)
    edb = 20 * np.log10(env + 1e-9)
    floor, peak = np.percentile(edb, 20), np.percentile(edb, 99.5)
    if peak - floor < 10:  # noise alone spreads about 7 dB here
        return []
    # Halfway in dB, but never more than 12 dB under the peak: on a clean
    # signal the filter's ringing would otherwise stretch every mark.
    mid = max((floor + peak) / 2, peak - 12)
    hyst = min(peak - floor, 24) * 0.08
    on = _hysteresis(edb, mid + hyst, mid - hyst)
    if mode == "fsk":
        inst = smooth(fm_demod(y), win)
        active = inst[on]
        centre = np.median(active) if active.size else 0.0
        state = np.where(on, (inst > centre).astype(np.int8), 0)
        # Outside a burst nothing is sent: those samples count as spaces.
        lvl = state
    else:
        lvl = on.astype(np.int8)
    return _runs_to_durations(lvl, rate, min_us)


def _hysteresis(x: np.ndarray, hi: float, lo: float) -> np.ndarray:
    out = np.zeros(x.size, bool)
    up = x > hi
    down = x < lo
    # State changes only where x leaves the dead band; carry the last decision.
    idx = np.where(up | down)[0]
    if idx.size == 0:
        return out
    decisions = up[idx]
    filled = np.zeros(x.size, np.int64)
    filled[idx] = np.arange(1, idx.size + 1)
    filled = np.maximum.accumulate(filled)
    has = filled > 0
    out[has] = decisions[filled[has] - 1]
    return out


def _runs_to_durations(lvl: np.ndarray, rate: float, min_us: float) -> list[int]:
    change = np.flatnonzero(np.diff(lvl)) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [lvl.size]))
    out: list[int] = []
    min_n = min_us * 1e-6 * rate
    for s, e in zip(starts, ends, strict=True):
        n = e - s
        us = n / rate * 1e6
        sign = 1 if lvl[s] else -1
        if n < min_n and out:
            out[-1] += int(np.sign(out[-1])) * round(us)  # glitch: give it to the neighbour
            continue
        out.append(sign * round(us))
    return normalise(out)


# -- Mayhem .C16 / .C8 -----------------------------------------------------------------


def mayhem_meta_path(path: Path) -> Path:
    for cand in (path.with_suffix(".TXT"), path.with_suffix(".txt")):
        if cand.exists():
            return cand
    return path.with_suffix(".TXT")


def read_mayhem(path) -> tuple[np.ndarray, float, float, dict]:
    """(iq, sample_rate, centre frequency, extra metadata) of a .C16/.C8 capture."""
    path = Path(path)
    ext = path.suffix.upper()
    if ext not in (".C16", ".C8"):
        raise GadgetError(f"{path}: expected .C16 or .C8")
    meta_path = mayhem_meta_path(path)
    meta: dict[str, str] = {}
    try:
        for line in meta_path.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep:
                meta[k.strip()] = v.strip()
    except OSError:
        raise GadgetError(
            f"{meta_path} missing: it holds sample_rate and center_frequency"
        ) from None
    try:
        rate = float(meta["sample_rate"])
        freq = float(meta["center_frequency"])
    except (KeyError, ValueError):
        raise GadgetError(f"{meta_path}: needs center_frequency= and sample_rate= lines") from None
    if ext == ".C16":
        raw = np.fromfile(path, "<i2").astype(np.float32) / 32768.0
    else:
        raw = np.fromfile(path, "i1").astype(np.float32) / 128.0
    raw = raw[: raw.size // 2 * 2]
    extra = {k: v for k, v in meta.items() if k not in ("sample_rate", "center_frequency")}
    return (raw[0::2] + 1j * raw[1::2]).astype(np.complex64), rate, freq, extra


def write_mayhem(path, iq: np.ndarray, rate: float, freq: float) -> Path:
    path = Path(path)
    ext = path.suffix.upper()
    if ext not in (".C16", ".C8"):
        raise GadgetError(f"{path}: expected .C16 or .C8")
    full, dtype = (32767, "<i2") if ext == ".C16" else (127, "i1")
    inter = np.empty(2 * iq.size, np.float32)
    inter[0::2], inter[1::2] = iq.real, iq.imag
    np.clip(np.rint(inter * full), -full, full).astype(dtype).tofile(path)
    path.with_suffix(".TXT").write_text(
        f"center_frequency={round(freq)}\nsample_rate={round(rate)}\n"
    )
    return path


# -- convert ---------------------------------------------------------------------------


def kind_of(path: str) -> str:
    p = path.lower()
    if p.endswith(".sub"):
        return "sub"
    if p.endswith((".c16", ".c8")):
        return "mayhem"
    if re.search(r"\.sigmf(-meta|-data)?$", p) or not Path(p).suffix:
        return "sigmf"
    raise GadgetError(f"{path}: use .sub, .C16, .C8 or .sigmf-meta")


def load(path: str, rate: float = 1e6, offset: float = 0.0) -> dict:
    """Any supported file as {'iq', 'rate', 'freq', 'durations'?, 'preset'?, 'source'}."""
    kind = kind_of(path)
    if kind == "sub":
        sub = parse_sub(Path(path).read_text())
        if "durations" not in sub:
            raise GadgetError(
                f"{path}: a '{sub['protocol']}' key file has no timings (only RAW and BinRAW do)"
            )
        dev = FSK_PRESETS.get(sub["preset"])
        iq = pulses_to_iq(sub["durations"], rate, fsk_dev=dev, offset=offset)
        return {
            "iq": iq,
            "rate": rate,
            "freq": sub["frequency"],
            "durations": sub["durations"],
            "preset": sub["preset"],
            "fsk": dev is not None,
            "source": "flipper-sub",
        }
    if kind == "mayhem":
        iq, r, f, extra = read_mayhem(path)
        return {"iq": iq, "rate": r, "freq": f, "source": "mayhem", "extra": extra}
    meta = sigmf_io.read_meta(path)
    return {
        "iq": sigmf_io.read_samples(path),
        "rate": meta["sample_rate"],
        "freq": meta["frequency"],
        "source": "sigmf",
    }


def convert(
    src: str,
    dst: str,
    rate: float = 1e6,
    mode: str | None = None,
    offset: float | None = None,
    preset: str | None = None,
    datatype: str = "ci16_le",
) -> str:
    """Convert between .sub, .C16/.C8 and SigMF; returns a one-line summary."""
    got = load(src, rate=rate, offset=offset or 0.0)
    out_kind = kind_of(dst)
    if out_kind == "sub":
        durations = got.get("durations")
        fsk = (mode == "fsk") if mode else got.get("fsk", False)
        if durations is None:
            durations = iq_to_pulses(got["iq"], got["rate"], "fsk" if fsk else "ook", offset)
        if not durations:
            raise GadgetError(f"{src}: no bursts found (signal too weak or not OOK/FSK?)")
        use = (
            preset
            or got.get("preset")
            or ("FuriHalSubGhzPreset2FSKDev476Async" if fsk else DEFAULT_PRESET)
        )
        Path(dst).write_text(
            write_sub(durations, got["freq"], use, f"from {Path(src).name} by sdrdsp")
        )
        return f"{dst}: {len(durations)} durations at {got['freq'] / 1e6:.3f} MHz ({use})"
    if out_kind == "mayhem":
        write_mayhem(dst, got["iq"], got["rate"], got["freq"])
        return f"{dst}: {got['iq'].size} samples at {got['rate'] / 1e3:g} kS/s"
    sigmf_io.write_samples(
        dst,
        got["iq"],
        got["rate"],
        got["freq"],
        datatype=datatype,
        description=f"converted from {Path(src).name} ({got['source']})",
        recorder="sdrdsp gadget convert",
        extra=sigmf_io.namespaced({"converted_from": got["source"], **got.get("extra", {})}),
    )
    return f"{dst}: {got['iq'].size} samples at {got['rate'] / 1e3:g} kS/s ({datatype})"
