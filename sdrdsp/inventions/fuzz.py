"""Fuzzer: feed the box's own parsers and experiments broken input until something breaks.

Real recordings and decoder logs are messy: a recording stopped after one
sample, a log cut in the middle of a line, a NaN where a number should be,
a JSON field that is a string today and a list tomorrow, a Flipper file
edited by hand. This module makes thousands of such inputs from valid
seeds (each experiment's own simulated input, Flipper .sub, Mayhem .C16,
SigMF, APRS, POCSAG bits) by flipping bytes, cutting lines, swapping
JSON types, and by writing edge-case IQ (silence, NaN, infinity, a
single sample, clipping, absurd sample rates). Each input goes through
the same path as `sdrdsp invent run`: the input check, then the analysis.

A clean refusal (ValueError, KeyError, a missing file: the CLI turns those
into a sentence) is fine. Anything else is a crash and is reported with
where it happened and how to reproduce it: a TypeError, an IndexError, a
division by zero, a result that is not JSON, or a case that takes too
long. The box's software is the only target: nothing here touches a radio
or anyone else's device or network.
"""

from __future__ import annotations

import json
import math
import os
import random
import signal
import tempfile
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ._common import rounded

META = {
    "name": "fuzz",
    "title": "Fuzzer for the box's own parsers and experiments",
    "hardware": "none: it makes its own inputs (runs on the box, a Pi or a laptop)",
    "input": "a target: all, invent, parsers, iq, an invention name, or a parser (sub, mayhem, sigmf, aprs, pocsag)",
    "inventiveness": 3,
    "usefulness": 5,
    "difficulty": 1,
    "summary": "Thousands of broken recordings and logs, to find crashes before your real data does",
    "references": [
        ("Fuzzing (Wikipedia)", "https://en.wikipedia.org/wiki/Fuzzing"),
        ("Hypothesis (property-based testing)", "https://hypothesis.readthedocs.io/"),
    ],
}

CLEAN = (ValueError, KeyError, OSError, SystemExit)  # refusals the CLI explains
PARSERS = ("sub", "mayhem", "sigmf", "aprs", "pocsag", "sweep")


class Hang(Exception):
    """A case ran past its time limit."""


# -- mutations -------------------------------------------------------------------------

WEIRD_NUMBERS = (
    "nan",
    "inf",
    "-inf",
    "0",
    "-0",
    "-1",
    "1e309",
    "1e-320",
    "",
    "null",
    "0x10",
    "١٢٣",
    "9" * 40,
)
WEIRD_VALUES = (
    None,
    "",
    [],
    {},
    -1,
    0,
    1e308,
    -1e308,
    "x" * 300,
    True,
    "nan",
    [1, "a", None],
    {"a": {}},
)


def _json_mutate(r: random.Random, line: str) -> str:
    try:
        obj = json.loads(line)
    except ValueError:
        return line
    path: list = []
    cur = obj
    for _ in range(6):  # walk to a random leaf
        if isinstance(cur, dict) and cur:
            k = r.choice(list(cur))
            path.append(k)
            if not isinstance(cur[k], dict | list) or r.random() < 0.3:
                break
            cur = cur[k]
        elif isinstance(cur, list) and cur:
            k = r.randrange(len(cur))
            path.append(k)
            if not isinstance(cur[k], dict | list) or r.random() < 0.3:
                break
            cur = cur[k]
        else:
            break
    if not path:
        return json.dumps(r.choice(WEIRD_VALUES))
    parent = obj
    for k in path[:-1]:
        parent = parent[k]
    if isinstance(parent, dict) and r.random() < 0.3:
        parent.pop(path[-1], None)
    else:
        parent[path[-1]] = r.choice(WEIRD_VALUES)
    return json.dumps(obj, allow_nan=True)


def mutate(r: random.Random, text: str) -> tuple[str, str]:
    """One random damage to a text input, and what it was."""
    lines = text.splitlines()
    op = r.choice(
        ["flip", "insert", "truncate", "drop-line", "dup-line", "swap", "number", "json",
         "json", "empty", "long-line", "crlf", "fields", "unicode", "only-header"]
    )  # fmt: skip
    if op == "flip" and text:
        b = bytearray(text.encode("utf-8", "replace"))
        for _ in range(r.randint(1, 8)):
            b[r.randrange(len(b))] = r.randrange(32, 127)
        return b.decode("utf-8", "replace"), op
    if op == "insert" and text:
        i = r.randrange(len(text))
        return text[:i] + r.choice(
            [",", ":", " ", "\t", "{", "]", "\n", '"', "-", "."]
        ) * r.randint(1, 3) + text[i:], op
    if op == "truncate" and text:
        return text[: r.randrange(len(text))], op
    if op == "drop-line" and len(lines) > 1:
        del lines[r.randrange(len(lines))]
        return "\n".join(lines), op
    if op == "dup-line" and lines:
        i = r.randrange(len(lines))
        lines[i:i] = [lines[i]] * r.randint(1, 50)
        return "\n".join(lines), op
    if op == "swap" and len(lines) > 2:
        i, j = r.randrange(len(lines)), r.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
        return "\n".join(lines), op
    if op == "number" and lines:
        import re

        i = r.randrange(len(lines))
        nums = list(re.finditer(r"-?\d+(\.\d+)?(e-?\d+)?", lines[i]))
        if nums:
            m = r.choice(nums)
            lines[i] = lines[i][: m.start()] + r.choice(WEIRD_NUMBERS) + lines[i][m.end() :]
            return "\n".join(lines), op
    if op == "json" and lines:
        idx = [k for k, ln in enumerate(lines) if ln.lstrip().startswith("{")]
        if idx:
            i = r.choice(idx)
            lines[i] = _json_mutate(r, lines[i])
            return "\n".join(lines), op
    if op == "empty":
        return r.choice(["", "\n", " ", "\n\n\n", "#\n"]), op
    if op == "long-line":
        return text + "\n" + r.choice(["9", "a", ",", "{"]) * 100_000, op
    if op == "crlf":
        return "﻿" + text.replace("\n", "\r\n"), op
    if op == "fields" and lines:
        i = r.randrange(len(lines))
        sep = "," if "," in lines[i] else (" " if " " in lines[i] else "\t")
        parts = lines[i].split(sep)
        parts = parts[: r.randrange(len(parts) + 1)] if r.random() < 0.5 else parts + parts
        lines[i] = sep.join(parts)
        return "\n".join(lines), op
    if op == "unicode" and lines:
        i = r.randrange(len(lines))
        lines[i] = lines[i] + r.choice(["‮", "é", "\x00", "\udcff", "🛰", " "])
        return "\n".join(lines), op
    if op == "only-header" and lines:
        return lines[0], op
    return text[::-1], "reverse"


# -- seeds: a valid input for each text experiment -------------------------------------


def _lines(rows) -> str:
    return "\n".join(rows)


def _jl(rows) -> str:
    return "\n".join(json.dumps(x) for x in rows)


def _csv(*cols, header="") -> str:
    rows = [",".join(f"{v:.6g}" for v in vals) for vals in zip(*cols, strict=False)]
    return "\n".join(([header] if header else []) + rows)


def _snaps(ac, per=40) -> str:
    return _jl(
        {"now": 1_765_670_400 + i, "aircraft": ac[i : i + per]} for i in range(0, len(ac), per)
    )


def seed_text(name: str) -> tuple[str, str, dict]:
    """(text, file suffix, options) of a valid input for a text experiment."""
    from . import load
    from .spectrum_watch import sweep_csv

    mods = {
        "aircraft-weather": "aircraft_weather", "remote-id": "remote_id", "ism-census": "ism_census",
        "spectrum-watch": "spectrum_watch", "wifi-census": "wifi_census", "wspr": "wspr", "aprs": "aprs",
        "inmarsat": "inmarsat", "coax-light": "coax_light", "crystal-tempco": "crystal_tempco",
        "trunk-stats": "trunk_stats", "pmr446": "pmr446", "sidereal": "sidereal", "refraction": "refraction",
        "johnson-noise": "johnson_noise", "gain-linearity": "gain_linearity", "sky-bingo": "sky_bingo",
        "band-music": "band_music", "faraday": "faraday", "clocks": "clocks", "sid": "sid",
        "doppler-pass": "doppler_pass", "presence": "presence", "gps-watch": "gps_watch",
    }  # fmt: skip
    m = load(mods[name])
    home = {"home": "46.5:7.0"}
    if name == "aircraft-weather":
        ac, _ = m.simulate(1, count=80)
        return _snaps(ac), ".jsonl", home
    if name == "remote-id":
        return _lines(m.simulate()[0]), ".txt", home
    if name == "ism-census":
        recs, nodes, _ = m.simulate(1, hours=0.05)
        return (
            _jl(recs[:300]),
            ".jsonl",
            {"nodes": ";".join(f"{k}={v[0]}:{v[1]}" for k, v in nodes.items())},
        )
    if name in ("spectrum-watch",):
        return m.simulate(1, sweeps=12), ".csv", {}
    if name == "coax-light":
        return m.simulate(1, bin_hz=5e6), ".csv", {"length": "1.0", "vf": "0.66"}
    if name == "band-music":
        return m.simulate(1, sweeps=12), ".csv", {"out": os.devnull}
    if name == "wifi-census":
        return _lines(f"{t}\t{mac}\t{d:.0f}" for t, mac, d in m.simulate(1, minutes=3)), ".txt", {}
    if name == "wspr":
        return _lines(m.simulate(1, hours=1)[0][:200]), ".txt", {}
    if name == "aprs":
        return _lines(m.simulate()[0]), ".txt", home
    if name == "inmarsat":
        return _jl(m.simulate_egc()), ".jsonl", {}
    if name == "crystal-tempco":
        t, ppm, temp = m.simulate(1, minutes=20)
        return _csv(t, ppm, temp, header="t,ppm,temp"), ".csv", {}
    if name == "trunk-stats":
        return _jl(m.simulate(1, hours=1)[:150]), ".jsonl", {}
    if name == "pmr446":
        freqs, grid, _ = m.simulate(1, sweeps=20)
        return sweep_csv(freqs, grid, float(freqs[1] - freqs[0])), ".csv", {}
    if name == "sidereal":
        t, pw = m.simulate(1, days=2, step=120.0)
        return _csv(t, pw, header="t,power"), ".csv", {}
    if name == "refraction":
        ac, h, alt, mast = m.simulate(1, per_hour=40)
        snaps: dict[int, list] = {}
        for a in ac[:600]:
            snaps.setdefault(int(a["now"]) // 60, []).append(
                {k: v for k, v in a.items() if k != "now"}
            )
        text = _jl({"now": k * 60, "aircraft": v} for k, v in snaps.items())
        return text, ".jsonl", {"home": f"{h[0]}:{h[1]}", "alt": str(alt), "mast": str(mast)}
    if name == "johnson-noise":
        return "temp_c,power_db\n0,-60.2\n22,-60.0\n60,-59.6\n98,-59.3", ".csv", {}
    if name == "gain-linearity":
        rows, _ = m.simulate(1)
        return _lines(f"{a},{b:.2f},{g}" for a, b, g in rows), ".csv", {}
    if name == "gps-watch":
        return _jl(m.simulate(1, planes=20)[0][::8]), ".jsonl", home
    if name == "sky-bingo":
        snaps, *_ = m.simulate(1)
        return _jl(snaps), ".jsonl", {"card": "20261216"}
    if name == "faraday":
        t, lvl, _ = m.simulate(1, seconds=120)
        return _csv(t, lvl, header="t,level_db"), ".csv", {"freq": "145.9e6"}
    if name == "clocks":
        y = m.simulate(1, seconds=300)
        return _csv(np.arange(len(y)), 10e6 * (1 + y), header="t,freq"), ".csv", {"nominal": "10e6"}
    if name == "sid":
        t, lvl, _ = m.simulate(1)
        return _csv(t[:400], lvl[:400], header="t,level"), ".csv", {}
    if name == "doppler-pass":
        t = np.arange(0, 600, 1.0)
        return (
            _csv(t, 437.8e6 + 9000 * np.tanh((300 - t) / 60), header="t,f"),
            ".csv",
            {"nominal": "437.8e6"},
        )
    if name == "presence":
        x = m.simulate(1, seconds=60)
        return _csv(np.arange(len(x)) / 10.0, np.abs(x[: len(x)]), header="t,level"), ".csv", {}
    raise KeyError(name)


TEXT_SEEDS = (
    "aircraft-weather", "remote-id", "ism-census", "spectrum-watch", "coax-light", "band-music",
    "wifi-census", "wspr", "aprs", "inmarsat", "crystal-tempco", "trunk-stats", "pmr446",
    "sidereal", "refraction", "johnson-noise", "gain-linearity", "sky-bingo", "faraday",
    "clocks", "sid", "doppler-pass", "gps-watch",
)  # fmt: skip


# -- edge-case IQ ------------------------------------------------------------------------


def iq_cases(
    r: random.Random, centre: float, rate: float
) -> tuple[np.ndarray, float, float, str, str]:
    """(samples, rate, centre, datatype, what) of one awkward recording."""
    n = r.choice([0, 1, 2, 17, 1000, 4096, 20000, 60000])
    kind = r.choice(
        ["zeros", "nan", "inf", "dc", "clip", "noise", "tone", "huge", "tiny", "impulse"]
    )
    g = np.random.default_rng(r.randrange(1 << 30))
    if kind == "zeros":
        x = np.zeros(n, np.complex64)
    elif kind == "nan":
        x = (g.normal(size=n) + 1j * g.normal(size=n)).astype(np.complex64) * 0.1
        if n:
            x[g.integers(0, n, max(1, n // 10))] = np.nan
    elif kind == "inf":
        x = np.full(n, np.inf + 0j, np.complex64)
    elif kind == "dc":
        x = np.full(n, 0.5 + 0.5j, np.complex64)
    elif kind == "clip":
        x = np.sign(g.normal(size=n)) + 1j * np.sign(g.normal(size=n))
    elif kind == "tone":
        x = np.exp(2j * np.pi * 0.1 * np.arange(n))
    elif kind == "huge":
        x = (g.normal(size=n) + 1j * g.normal(size=n)) * 1e30
    elif kind == "tiny":
        x = (g.normal(size=n) + 1j * g.normal(size=n)) * 1e-30
    elif kind == "impulse":
        x = np.zeros(n, np.complex64)
        if n:
            x[n // 2] = 1
    else:
        x = (g.normal(size=n) + 1j * g.normal(size=n)) * 0.1
    rate = r.choice([rate, rate, 1.0, 0.5, 1e12, 2.5e6, 10e6, 48000.0, -1.0, 0.0])
    centre = r.choice([centre, centre, 0.0, -1e6, 1e15])
    dtype = r.choice(["cf32_le", "cf32_le", "ci16_le", "ci8"])
    return (
        np.asarray(x, np.complex64),
        rate,
        centre,
        dtype,
        f"{kind}, {n} samples, rate {rate:g}, {dtype}",
    )


def write_sigmf(base: Path, x, rate, centre, dtype, meta_damage: str | None = None) -> str:
    from .. import sigmf_io

    with np.errstate(invalid="ignore", over="ignore"):
        sigmf_io.write_samples(
            base, x, max(rate, 1e-9) if rate > 0 else 1.0, centre, datatype=dtype
        )
    meta_path = Path(str(base) + ".sigmf-meta")
    meta = json.loads(meta_path.read_text())
    meta["global"]["core:sample_rate"] = rate  # write_samples refuses <= 0; the file may not
    if meta_damage == "rate-string":
        meta["global"]["core:sample_rate"] = "fast"
    elif meta_damage == "no-captures":
        meta.pop("captures", None)
    elif meta_damage == "freq-null":
        meta["captures"][0]["core:frequency"] = None
    elif meta_damage == "bad-datetime":
        meta["captures"][0]["core:datetime"] = "yesterday"
    elif meta_damage == "odd-bytes":
        data = Path(str(base) + ".sigmf-data")
        with data.open("ab") as fh:
            fh.write(b"\x01")
    meta_path.write_text(json.dumps(meta))
    return str(meta_path)


# -- running one case --------------------------------------------------------------------


def _where(exc: BaseException) -> str:
    frames = traceback.extract_tb(exc.__traceback__)
    mine = [f for f in frames if "sdrdsp" in f.filename.replace("\\", "/")]
    f = (mine or frames or [None])[-1]
    if f is None:
        return "?"
    path = f.filename.replace("\\", "/")
    path = path[path.rfind("sdrdsp/") :] if "sdrdsp/" in path else os.path.basename(path)
    return f"{path}:{f.lineno}"


def _limited(fn: Callable[[], object], seconds: float):
    use_alarm = hasattr(signal, "setitimer") and seconds > 0
    if use_alarm:
        try:
            old = signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(Hang()))
        except ValueError:  # not the main thread
            use_alarm = False
    if use_alarm:
        signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return fn()
    finally:
        if use_alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)


def run_case(fn: Callable[[], object], timeout: float = 10.0) -> tuple[str, str, str]:
    """('ok' | 'refused' | 'crash' | 'hang', exception name, where)."""
    t = time.monotonic()
    try:
        with np.errstate(all="ignore"):
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                res = _limited(fn, timeout)
        if res is not None:
            json.dumps(rounded(res))  # the CLI prints it
    except Hang:
        return "hang", f"over {timeout:g} s", "?"
    except CLEAN as exc:
        return "refused", type(exc).__name__, _where(exc)
    except Exception as exc:
        return "crash", f"{type(exc).__name__}: {str(exc)[:120]}", _where(exc)
    if time.monotonic() - t > timeout:
        return "hang", f"over {timeout:g} s", "?"
    return "ok", "", ""


# -- targets -------------------------------------------------------------------------------


def _invent_case(
    name: str, r: random.Random, tmp: Path, k: int
) -> tuple[Callable[[], object], str, Path]:
    from . import guide, registry

    mod = registry()[name]
    if guide.iq_input(name) and (name not in TEXT_SEEDS or r.random() < 0.6):
        from .live import plan

        lv = plan(name)
        freqs = guide.FREQS.get(name) or [(100e6, "")]
        centre = lv.freq or freqs[0][0]
        x, rate, centre, dtype, what = iq_cases(r, centre, lv.rate or 48000.0)
        damage = r.choice(
            [None] * 6 + ["rate-string", "no-captures", "freq-null", "bad-datetime", "odd-bytes"]
        )
        path = write_sigmf(tmp / f"case{k}", x, rate, centre, dtype, damage)
        what += f", meta: {damage}" if damage else ""
        opts = {"home": "46.5:7.0"} if name in ("moon-echo",) else {}
        if name == "passive-radar":
            opts["surv"] = path
    else:
        text, suffix, opts = seed_text(name)
        text, what = mutate(r, text)
        if r.random() < 0.3:  # damage it twice
            text, w2 = mutate(r, text)
            what += f" + {w2}"
        path = str(tmp / f"case{k}{suffix}")
        Path(path).write_text(text, errors="surrogatepass")
    opts = dict(opts)
    if r.random() < 0.15:  # a weird option value
        keys = [kk for kk, _ in guide.options(mod)] or ["x"]
        key = r.choice(keys)
        opts[key] = r.choice(WEIRD_NUMBERS)
        what += f", --set {key}={opts[key]!r}"

    def call():
        from .cli import finite_problem

        if bad := finite_problem(opts):  # the CLI refuses these before run()
            raise ValueError(bad)
        guide.check_input(name, path)
        return mod.run(path, opts)

    return call, what, Path(path)


def _parser_case(
    name: str, r: random.Random, tmp: Path, k: int
) -> tuple[Callable[[], object], str, Path]:
    from ..gadgets import captures, pocsag
    from . import aprs, spectrum_watch

    if name == "sub":
        seed = captures.write_sub([350, -1050, 1050, -350] * 12, 433.92e6, comment="fuzz")
        text, what = mutate(r, seed)
        return (lambda: captures.parse_sub(text)), what, tmp / "x.sub"
    if name == "aprs":
        lines, _ = aprs.simulate()
        line, what = mutate(r, r.choice(lines))
        return (lambda: [aprs.decode(ln) for ln in line.splitlines()]), what, tmp / "x.txt"
    if name == "sweep":
        text, what = mutate(r, spectrum_watch.simulate(1, sweeps=4))
        return (lambda: spectrum_watch.parse(text)), what, tmp / "x.csv"
    if name == "pocsag":
        bits = pocsag.to_bits(pocsag.encode(1234567, "HELLO FUZZ"))
        n = r.choice([0, 1, 31, 32, 64, len(bits)])
        b = list(bits[:n]) if r.random() < 0.3 else list(bits)
        for _ in range(r.randint(0, 40)):
            if b:
                b[r.randrange(len(b))] ^= 1
        if r.random() < 0.2:
            b = b[: r.randrange(len(b) + 1)]
        return (lambda: pocsag.decode_bits(b)), f"{len(b)} bits, flipped", tmp / "x.bits"
    if name == "mayhem":
        path = tmp / f"m{k}.C16"
        x, rate, centre, _, what = iq_cases(r, 433.92e6, 500e3)
        captures.write_mayhem(path, np.nan_to_num(x), max(rate, 1.0), centre)
        txt = path.with_suffix(".TXT")
        meta, w2 = mutate(r, txt.read_text())
        txt.write_text(meta, errors="surrogatepass")
        return (lambda: captures.load(str(path))), f"{what}; TXT {w2}", path
    if name == "sigmf":
        x, rate, centre, dtype, what = iq_cases(r, 100e6, 1e6)
        damage = r.choice([None, "rate-string", "no-captures", "freq-null", "odd-bytes"])
        path = write_sigmf(tmp / f"s{k}", x, rate, centre, dtype, damage)
        if r.random() < 0.3:
            text, w2 = mutate(r, Path(path).read_text())
            Path(path).write_text(text, errors="surrogatepass")
            what += f"; meta {w2}"
        from .. import sigmf_io

        return (lambda: sigmf_io.read_samples(path, 0, 1000).tolist()[:4]), what, Path(path)
    raise KeyError(name)


def targets(selector: str) -> list[str]:
    from . import guide, registry

    names = [n for n in registry() if n != "fuzz"]
    iq = [n for n in names if guide.iq_input(n)]
    text = [n for n in names if n in TEXT_SEEDS]
    groups = {
        "all": [f"invent:{n}" for n in iq + [t for t in text if t not in iq]]
        + [f"parser:{p}" for p in PARSERS],
        "invent": [f"invent:{n}" for n in iq + [t for t in text if t not in iq]],
        "iq": [f"invent:{n}" for n in iq],
        "text": [f"invent:{n}" for n in text],
        "parsers": [f"parser:{p}" for p in PARSERS],
    }
    out: list[str] = []
    for part in str(selector).split(","):
        part = part.strip()
        if part in groups:
            out += groups[part]
        elif part in PARSERS:
            out.append(f"parser:{part}")
        elif part in names and (part in iq or part in text):
            out.append(f"invent:{part}")
        else:
            raise ValueError(
                f"no fuzz target {part!r}: use all, invent, iq, text, parsers, "
                f"{', '.join(PARSERS)} or an invention name"
            )
    return list(dict.fromkeys(out))


def fuzz(
    selector: str = "all",
    cases: int = 50,
    seed: int = 1,
    timeout: float = 10.0,
    out: str | None = None,
    case_fn: Callable | None = None,
) -> dict:
    """Run `cases` damaged inputs per target; crashes grouped by kind and place."""
    found: dict[tuple, dict] = {}
    counts = {"ok": 0, "refused": 0, "crash": 0, "hang": 0}
    per_target: dict[str, dict] = {}
    t0 = time.monotonic()
    names = ["toy"] if case_fn else targets(selector)
    for ti, target in enumerate(names):
        r = random.Random(f"{seed}/{target}")
        mine = {"ok": 0, "refused": 0, "crash": 0, "hang": 0}
        with tempfile.TemporaryDirectory(prefix="sdrdsp-fuzz-") as td:
            tmp = Path(td)
            for k in range(cases):
                if case_fn:
                    call, what, path = case_fn(r, tmp, k)
                else:
                    kind, _, name = target.partition(":")
                    try:
                        make = _invent_case if kind == "invent" else _parser_case
                        with np.errstate(all="ignore"):
                            call, what, path = make(name, r, tmp, k)
                    except Exception as exc:
                        call, what, path = (
                            (lambda e=exc: (_ for _ in ()).throw(e)),
                            "making the case",
                            tmp,
                        )
                status, why, where = run_case(call, timeout)
                counts[status] += 1
                mine[status] += 1
                if status in ("crash", "hang"):
                    key = (target, why.split(":")[0], where)
                    if key not in found:
                        found[key] = {
                            "target": target,
                            "error": why,
                            "where": where,
                            "input": what,
                            "case": k,
                            "reproduce": f"python3 -m sdrdsp invent run fuzz {target.partition(':')[2]} --set seed={seed} --set cases={k + 1}",
                        }
                        if out and path and Path(path).exists():
                            dest = Path(out)
                            dest.mkdir(parents=True, exist_ok=True)
                            for f in Path(path).parent.glob(Path(path).name.split(".")[0] + "*"):
                                (dest / f"{target.replace(':', '-')}-{k}-{f.name}").write_bytes(
                                    f.read_bytes()
                                )
                    else:
                        found[key]["times"] = found[key].get("times", 1) + 1
        per_target[target] = mine
        del ti
    crashes = sorted(found.values(), key=lambda c: (c["target"], c["where"]))
    return {
        "targets": len(names),
        "cases": sum(counts.values()),
        "counts": counts,
        "crashes": crashes,
        "unique_crashes": len(crashes),
        "seconds": time.monotonic() - t0,
        "per_target": per_target,
        "verdict": "no crashes"
        if not crashes
        else f"{len(crashes)} distinct crash(es): see 'crashes'",
    }


# -- demo: a toy parser with two planted bugs ------------------------------------------------


def _toy_parse(text: str) -> float:
    """Reads `rate,count` lines. Bug 1: a line with three fields reads a fourth.
    Bug 2: a rate of 0 divides by zero. Bad numbers are refused (ValueError)."""
    total = 0.0
    for line in text.splitlines():
        parts = line.split(",")
        if len(parts) == 3:
            total += float(parts[3])  # planted: IndexError
        if len(parts) >= 2:
            rate = float(parts[0])
            if not math.isfinite(rate):
                raise ValueError("rate must be a number")
            total += float(parts[1]) / rate  # planted: ZeroDivisionError
    return total


def _toy_case(r: random.Random, tmp: Path, k: int):
    text, what = mutate(r, "48000,10\n2000000,7\n8000,1\n")
    return (lambda: _toy_parse(text)), what, None


def demo(seed: int = 1) -> dict:
    res = fuzz(cases=1500, seed=seed, case_fn=_toy_case)
    kinds = {c["error"].split(":")[0] for c in res["crashes"]}
    res["planted"] = ["IndexError", "ZeroDivisionError"]
    res["ok"] = bool({"IndexError", "ZeroDivisionError"} <= kinds and res["counts"]["refused"] > 0)
    res["verdict"] = (
        "found both bugs planted in a practice parser" if res["ok"] else "missed a planted bug"
    )
    return res


def run(path: str, opts: dict) -> dict:
    return fuzz(
        str(path),
        cases=int(opts.get("cases", 50)),
        seed=int(opts.get("seed", 1)),
        timeout=float(opts.get("timeout", 10)),
        out=opts.get("out") or None,
    )
