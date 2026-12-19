"""`sdrdsp gps`: GPS L1 capture, satellites, clock error and position (receive only).

python3 -m sdrdsp gps radios                                # how each radio records L1
python3 -m sdrdsp gps record hackrf --out /srv/sdr/gps      # 1 s of L1 to SigMF
python3 -m sdrdsp gps record airspy --seconds 60 --out .    # long enough for a fix
python3 -m sdrdsp gps satellites rec.sigmf-meta --nav /var/lib/sdrbox/gps/nav \\
        --lat 46.5 --lon 7.0                                # satellites + radio clock (ppm)
python3 -m sdrdsp gps fix rec.sigmf-meta --workdir /tmp/fix # position with GNSS-SDR
python3 -m sdrdsp gps snap hackrf --out /srv/sdr/gps --fix-seconds 60   # all of it
python3 -m sdrdsp gps simulate /tmp/gps --clock-ppm 4.2     # made-up recording, no radio
python3 -m sdrdsp gps wrap capture.dat --rate 4M --format ci16_le   # raw IQ -> SigMF

Every command prints one JSON document on stdout; progress goes to stderr.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .. import procio, sigmf_io
from ..devices import parse_spec, power_identity
from ..units import parse_hz
from . import acquire, clock, ephemeris, plan, receiver, simulate

SKIP_S = 0.1  # let the radio settle before the snapshot


def _out(doc: dict) -> None:
    print(json.dumps(_clean(doc), indent=None, sort_keys=False))


def _clean(v):
    if isinstance(v, float):
        return None if not math.isfinite(v) else round(v, 6)
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_clean(x) for x in v]
    return v


def _nav_files(items) -> list[Path]:
    out: list[Path] = []
    for item in items or []:
        p = Path(item)
        if p.is_dir():
            out += sorted(
                q
                for q in p.rglob("*")
                if q.is_file()
                and (q.suffix.lower() in (".rnx", ".nav") or q.suffix[-1:].upper() in ("N", "P"))
            )
        elif p.exists():
            out.append(p)
    return out


def recording_time(meta: dict) -> datetime | None:
    caps = meta["raw"].get("captures") or [{}]
    text = caps[0].get("core:datetime")
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _search_centre(hint_ppm) -> float:
    """A fast receiver clock shifts every GPS carrier down by the same amount."""
    try:
        ppm = float(hint_ppm)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Invalid GPS clock estimate") from None
    if not -200 <= ppm <= 200:
        raise ValueError("GPS clock estimate must be within ±200 ppm")
    return -ppm * plan.L1 / 1e6


def satellites(
    meta_path: str | Path,
    nav: list[Path] | None = None,
    lat: float | None = None,
    lon: float | None = None,
    alt: float = 0.0,
    when: datetime | None = None,
    ppm_spread: float | None = None,
    applied_ppm: float | None = None,
    fine_seconds: float = 0.8,
) -> dict:
    """Satellites heard in a recording, their sky position, and the radio's clock."""
    meta = sigmf_io.read_meta(meta_path)
    rate = meta["sample_rate"]
    centre = meta["frequency"]
    if rate < 1.9e6:
        raise ValueError(f"{rate:g} S/s is too slow: GPS C/A needs 2 MS/s or more")
    if centre and abs(centre - plan.L1) > 1e3:
        raise ValueError(f"recording is centred at {centre / 1e6:.4f} MHz, not GPS L1")
    g = meta["raw"]["global"]
    driver = g.get("sdrbox:driver", "")
    if applied_ppm is None:
        try:
            applied_ppm = float(g.get("sdrbox:ppm") or 0.0)
        except (TypeError, ValueError):
            applied_ppm = 0.0
    centre_hz = 0.0 if applied_ppm else _search_centre(g.get("sdrbox:gps_ppm_hint", 0))
    if ppm_spread is None:
        p = plan.PLANS.get(driver)
        ppm_spread = 1.0 if centre_hz or (p and applied_ppm) else (p.ppm_spread if p else 20.0)
    start = int(SKIP_S * rate)
    count = int((fine_seconds + 0.05) * rate)
    iq = sigmf_io.read_samples(meta_path, start, count)
    if len(iq) < 0.05 * rate:
        raise ValueError("the recording is too short: record at least 0.2 s")
    when = when or recording_time(meta)
    ephs = ephemeris.load_nav(nav or [])
    used_s = min(fine_seconds, len(iq) / rate)
    t_mid = when + timedelta(seconds=SKIP_S + used_s / 2) if when else None
    predicted = None
    prns = range(1, 33)
    if ephs and t_mid is not None and lat is not None and lon is not None:
        predicted = ephemeris.predict(ephs, t_mid, lat, lon, alt)
        # Search only satellites that could be up (and a few with no ephemeris).
        known = {p["prn"] for p in predicted}
        prns = sorted(
            {p["prn"] for p in predicted if p["elevation"] > -5} | (set(range(1, 33)) - known)
        )
    search = plan.BASE_SEARCH_HZ + ppm_spread * plan.L1 / 1e6
    found = acquire.satellites(
        iq, rate, prns=prns, search_hz=search, centre_hz=centre_hz, fine_seconds=fine_seconds
    )
    pred = {p["prn"]: p for p in predicted or []}
    for s in found:
        p = pred.get(s["prn"])
        if p:
            s.update(
                elevation=p["elevation"],
                azimuth=p["azimuth"],
                predicted_doppler_hz=p["doppler_hz"],
            )
            if p["elevation"] < -5:
                s["weak"] = True  # below the horizon: a false alarm
    clk = clock.estimate(found, predicted, applied_ppm)
    sky = [
        {k: p[k] for k in ("prn", "azimuth", "elevation", "ephemeris_age_h")}
        | {"heard": p["prn"] in {s["prn"] for s in found if not s["weak"]}}
        for p in predicted or []
        if p["elevation"] > 0
    ]
    return {
        "kind": "satellites",
        "recording": str(meta_path),
        "time": when.strftime("%Y-%m-%dT%H:%M:%SZ") if when else None,
        "driver": driver or None,
        "sample_rate": rate,
        "search_hz": round(search),
        "search_centre_hz": round(centre_hz),
        "satellites": found,
        "heard": len([s for s in found if not s["weak"]]),
        "sky": sky,
        "ephemeris": {
            "satellites": len({e.prn for e in ephs}),
            "files": len(nav or []),
            "oldest_h": max((abs(p["ephemeris_age_h"]) for p in predicted or []), default=None),
        },
        "clock": clk,
    }


def _sdrdsp() -> list[str]:
    return [sys.executable, "-m", "sdrdsp"]


def record(
    radio: str,
    out: Path,
    seconds: float,
    rate: float | None = None,
    gain: float | None = None,
    ppm: float = 0.0,
    bias_tee: bool = True,
    settings: list[str] | None = None,
    label: str = "gps",
    meta: list[str] | None = None,
) -> Path:
    """Record L1 with `sdrdsp record`; returns the SigMF meta path."""
    driver = radio.partition(":")[0].lower()
    p = plan.plan_for(driver)
    argv = [
        *_sdrdsp(),
        "record",
        radio,
        str(int(plan.L1)),
        "--rate",
        f"{rate or p.rate:.0f}",
        "--gain",
        f"{p.gain if gain is None else gain:g}",
        "--seconds",
        f"{seconds:g}",
        "--format",
        "ci16_le",
        "--out",
        str(out),
        "--label",
        label,
        "--events",
    ]
    if p.channel and (rate or p.rate) > p.channel:
        argv += ["--channel", f"{p.channel:.0f}"]
    if ppm:
        argv += ["--ppm", f"{ppm:g}"]
    # A generic RTL has no known switch. Only an explicit request on a
    # serial-selected stick can override the profile's external-power default.
    power = dict(p.bias) if bias_tee else {}
    explicit = False
    for setting in settings or []:
        key, _, value = setting.partition("=")
        if key.strip().lower() not in ("biastee", "biastee_rx", "bias_tx", "bias_tee"):
            argv += ["--setting", setting]
            continue
        expected = "bias_tx" if driver == "hackrf" else "biastee"
        if (
            explicit
            or driver == "bladerf"
            or key != expected
            or value.lower() not in ("true", "false", "0", "1", "on", "off", "yes", "no")
        ):
            raise ValueError("invalid or conflicting GPS bias tee setting")
        on = value.lower() in ("true", "1", "on", "yes")
        if on and not bias_tee:
            raise ValueError("GPS bias tee setting conflicts with --no-bias-tee")
        if driver == "rtlsdr":
            power_identity(parse_spec(radio))
        power = {key: str(on).lower()}
        explicit = True
    for k, v in power.items():
        argv += ["--setting", f"{k}={v}"]
    powered = "true" in power.values()
    for m in [*(meta or []), "purpose=gps", f"bias_tee={str(powered).lower()}"]:
        argv += ["--meta", m]
    env = {**os.environ}
    proc = procio.run_bounded(argv, timeout=seconds + 60, env=env)
    sys.stderr.write(proc.stderr)
    path = None
    for line in proc.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "recording" and ev.get("path"):
            path = ev["path"]
    if proc.returncode != 0 or not path:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"sdrdsp record failed: {tail[0]}")
    _, meta_path = sigmf_io.paths(path)
    return meta_path


def wrap(raw: Path, rate: float, datatype: str, when: datetime | None, freq: float) -> Path:
    """SigMF metadata for a raw IQ file (the data file is linked, not copied)."""
    base = raw.with_suffix("")
    data, _meta = sigmf_io.paths(base)
    if not data.exists():
        try:
            data.symlink_to(raw.resolve())
        except OSError:
            shutil.copyfile(raw, data)
    return sigmf_io.write_meta(
        base, datatype, rate, freq, description=f"wrapped from {raw.name}", start=when
    )


# ------------------------------------------------------------------ commands


def _loc(args) -> tuple[float | None, float | None, float]:
    return args.lat, args.lon, args.alt or 0.0


def cmd_radios(args) -> int:
    _out({"radios": {k: p.as_dict() for k, p in plan.PLANS.items()}, "l1_hz": plan.L1})
    return 0


def cmd_record(args) -> int:
    meta = record(
        args.radio,
        Path(args.out),
        args.seconds,
        parse_hz(args.rate) if args.rate else None,
        args.gain,
        args.ppm,
        not args.no_bias_tee,
        args.setting,
    )
    _out({"kind": "recording", "path": str(meta)})
    return 0


def cmd_satellites(args) -> int:
    lat, lon, alt = _loc(args)
    when = datetime.fromisoformat(args.time.replace("Z", "+00:00")) if args.time else None
    res = satellites(
        args.recording,
        _nav_files(args.nav),
        lat,
        lon,
        alt,
        when,
        args.ppm_spread,
        args.applied_ppm,
        args.fine_seconds,
    )
    _out(res)
    return 0 if res["heard"] else 1


def cmd_fix(args) -> int:
    meta = sigmf_io.read_meta(args.recording)
    g = meta["raw"]["global"]
    spread = plan.PLANS.get(g.get("sdrbox:driver", ""), plan.PLANS["bladerf"]).ppm_spread
    centre = 0.0 if g.get("sdrbox:ppm") else _search_centre(g.get("sdrbox:gps_ppm_hint", 0))
    if centre or g.get("sdrbox:ppm"):
        spread = 1.0
    doppler = args.doppler_max or abs(centre) + plan.BASE_SEARCH_HZ + spread * plan.L1 / 1e6
    work = Path(args.workdir or f"{sigmf_io.paths(args.recording)[1].with_suffix('')}.fix")
    res = receiver.fix(args.recording, work, doppler, args.timeout)
    res["kind"] = "fix"
    _out(res)
    return 0 if res["ok"] else 1


def cmd_snap(args) -> int:
    """Record (or simulate), find satellites and the clock, optionally fix.

    Everything is made in a folder of its own under --out, removed at the
    end (also when sdrbox stops the snapshot: SIGTERM), so a stopped 60 s
    capture leaves no gigabyte behind. --keep-iq moves the recording out first.
    """
    import signal

    out = Path(args.out)
    run = out / f".snap-{os.getpid()}"
    run.mkdir(parents=True, exist_ok=True)

    def stop(*_):
        raise SystemExit(143)

    with contextlib.suppress(ValueError):  # not the main thread (tests)
        signal.signal(signal.SIGTERM, stop)
    try:
        res = _snap(args, run)
        if args.keep_iq and res.get("recording"):
            data, meta = sigmf_io.paths(res["recording"])
            for f in (data, meta):
                if f.exists():
                    shutil.move(str(f), out / f.name)
            res["recording"] = str(out / meta.name)
        else:
            res["recording"] = None
    finally:
        shutil.rmtree(run, ignore_errors=True)
    _out(res)
    return 0


def _snap(args, run: Path) -> dict:
    fix_s = args.fix_seconds or 0.0
    seconds = max(args.seconds, fix_s)
    t0 = time.time()
    lat, lon, alt = _loc(args)
    if args.simulate:
        when = datetime.now(UTC)
        stamp = f"{when:%Y%m%dT%H%M%SZ}_{args.radio.partition(':')[0]}_1575.4200MHz_gps"
        sim_nav = simulate.constellation(when)
        # Never next to real ephemerides: the made-up satellites reuse real PRNs.
        navdir = run / "nav-simulated"
        navdir.mkdir(parents=True, exist_ok=True)
        (navdir / "simulated.rnx").write_text(simulate.rinex_nav(sim_nav))
        meta, _ = simulate.recording(
            run / stamp,
            when,
            lat if lat is not None else 46.5,
            lon if lon is not None else 7.0,
            alt,
            clock_ppm=args.simulate_ppm,
            seconds=min(args.seconds, 1.0),
            seed=int(when.timestamp()) % 1000,
            nav=sim_nav,
        )
        nav = [navdir]
        if lat is None:
            lat, lon = 46.5, 7.0
    else:
        # A driver may ignore or round a requested correction. Keep snapshot
        # IQ uncorrected and use the prior only to centre the Doppler search.
        fields = [f"station={args.station}"] if args.station else []
        if args.ppm:
            _search_centre(args.ppm)  # validate before opening the radio
            fields.append(f"gps_ppm_hint={args.ppm}")
        meta = record(
            args.radio,
            run,
            seconds,
            parse_hz(args.rate) if args.rate else None,
            args.gain,
            0.0,
            not args.no_bias_tee,
            args.setting,
            meta=fields,
        )
        nav = args.nav
    res: dict = {"kind": "snap", "radio": args.radio, "recording": str(meta)}
    try:
        res["snapshot"] = satellites(meta, _nav_files(nav), lat, lon, alt, applied_ppm=0.0)
    except (ValueError, OSError) as exc:
        res["snapshot"] = {"error": str(exc)}
    if fix_s and not args.simulate:
        try:
            # GNSS-SDR uses a symmetric search around zero for the same raw IQ.
            snap = res["snapshot"]
            span = snap.get("search_hz", 30_000) + abs(snap.get("search_centre_hz", 0))
            res["fix"] = receiver.fix(meta, run / "fix", span)
        except (receiver.ReceiverError, OSError, ValueError) as exc:
            res["fix"] = {"ok": False, "why": str(exc)}
        # Keep the ephemeris the fix decoded for later clock snapshots.
        if args.nav and res["fix"].get("nav_files"):
            dest = Path(args.nav[0])
            dest.mkdir(parents=True, exist_ok=True)
            for f in res["fix"]["nav_files"]:
                shutil.copy2(f, dest / f"{time.strftime('%Y%m%dT%H%M%S')}_{Path(f).name}")
        res["fix"].pop("workdir", None)  # removed with the run folder
        res["fix"].pop("nav_files", None)
    elif fix_s:
        res["fix"] = simulated_fix(res["snapshot"], lat, lon, alt, fix_s)
    if args.simulate:
        res["simulated"] = True
    res["seconds"] = round(time.time() - t0, 1)
    return res


def simulated_fix(snap: dict, lat: float, lon: float, alt: float, seconds: float) -> dict:
    """What a fix looks like in demo mode: the given place, metres of scatter."""
    import random

    sats = [s for s in snap.get("sky", []) if s.get("heard")]
    if len(sats) < 4:
        return {"ok": False, "simulated": True, "why": "fewer than 4 satellites heard"}
    r = random.Random(int(time.time()) // 60)
    return {
        "ok": True,
        "simulated": True,
        "seconds": seconds,
        "position": {
            "lat": round(lat + r.gauss(0, 3e-5), 6),
            "lon": round(lon + r.gauss(0, 4e-5), 6),
            "alt": round(alt + r.gauss(0, 6), 1),
            "fixes": int(seconds - 38),
            "sats": len(sats),
            "spread_m": round(abs(r.gauss(6, 2)), 1),
        },
        "tracked": [s["prn"] for s in sats],
        "satellites": [{k: s[k] for k in ("prn", "elevation", "azimuth")} for s in sats],
    }


def cmd_simulate(args) -> int:
    when = (
        datetime.fromisoformat(args.time.replace("Z", "+00:00")) if args.time else datetime.now(UTC)
    )
    nav = simulate.constellation(when)
    meta, truth = simulate.recording(
        args.base,
        when,
        args.lat if args.lat is not None else 46.5,
        args.lon if args.lon is not None else 7.0,
        args.alt or 0.0,
        clock_ppm=args.clock_ppm,
        seconds=args.seconds,
        seed=args.seed,
        nav=nav,
    )
    navfile = Path(str(meta).replace(".sigmf-meta", ".rnx"))
    navfile.write_text(simulate.rinex_nav(nav))
    _out({"kind": "simulated", "path": str(meta), "nav": str(navfile), "truth": truth})
    return 0


def cmd_wrap(args) -> int:
    when = datetime.fromisoformat(args.time.replace("Z", "+00:00")) if args.time else None
    meta = wrap(Path(args.raw), parse_hz(args.rate), args.format, when, parse_hz(args.freq))
    _out({"kind": "wrapped", "path": str(meta)})
    return 0


def _wrapped(fn):
    def go(args):
        try:
            rc = fn(args)
        except (RuntimeError, receiver.ReceiverError, OSError, ValueError) as exc:
            _out({"error": str(exc)})
            raise SystemExit(2) from exc
        if rc:
            raise SystemExit(rc)

    return go


def add_parser(sub) -> None:
    p = sub.add_parser(
        "gps",
        help="GPS L1: record, satellites, radio clock error (ppm), position fix (receive only)",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    s = p.add_subparsers(dest="gps_cmd", required=True)

    def loc(sp):
        sp.add_argument("--lat", type=float, help="antenna latitude (for predicted Doppler)")
        sp.add_argument("--lon", type=float, help="antenna longitude")
        sp.add_argument("--alt", type=float, default=0.0, help="antenna height (m)")
        sp.add_argument(
            "--nav",
            action="append",
            help="RINEX navigation file or folder (GNSS-SDR writes one with every fix)",
        )

    def radio(sp):
        sp.add_argument("radio", help="airspy, hackrf, bladerf, rtlsdr[:serial=..]")
        sp.add_argument("--rate", help="sample rate (default per radio)")
        sp.add_argument("--gain", type=float, help="gain in dB (default per radio)")
        sp.add_argument(
            "--ppm",
            type=float,
            default=0.0,
            help="known clock error (search hint for snap, driver correction request for record)",
        )
        sp.add_argument(
            "--no-bias-tee",
            action="store_true",
            help="omit the default antenna power request. "
            "This alone does not turn off a previously enabled supply.",
        )
        sp.add_argument(
            "--setting",
            action="append",
            help="extra Soapy setting key=value. For a verified "
            "RTL-SDR Blog V3/V4, select by serial and request biastee=true to power the antenna.",
        )

    s.add_parser("radios", help="how each radio records L1").set_defaults(fn=_wrapped(cmd_radios))

    r = s.add_parser("record", help="record L1 to SigMF")
    radio(r)
    r.add_argument("--seconds", type=float, default=plan.SNAPSHOT_S)
    r.add_argument("--out", default=".")
    r.set_defaults(fn=_wrapped(cmd_record))

    sa = s.add_parser("satellites", help="satellites, sky and radio clock error from a recording")
    sa.add_argument("recording")
    loc(sa)
    sa.add_argument("--time", help="UTC start of the recording (default: from its metadata)")
    sa.add_argument("--ppm-spread", type=float, help="how far the clock may be off (search width)")
    sa.add_argument("--applied-ppm", type=float, help="correction the recording was made with")
    sa.add_argument("--fine-seconds", type=float, default=0.8)
    sa.set_defaults(fn=_wrapped(cmd_satellites))

    f = s.add_parser("fix", help="position fix with GNSS-SDR (40 s or more of L1)")
    f.add_argument("recording")
    f.add_argument("--workdir", help="where GNSS-SDR writes (default <recording>.fix)")
    f.add_argument("--doppler-max", type=float)
    f.add_argument("--timeout", type=float)
    f.set_defaults(fn=_wrapped(cmd_fix))

    sn = s.add_parser("snap", help="record, satellites and clock (and a fix with --fix-seconds)")
    radio(sn)
    loc(sn)
    sn.add_argument("--seconds", type=float, default=plan.SNAPSHOT_S)
    sn.add_argument("--fix-seconds", type=float, help=f"also fix (e.g. {plan.FIX_S:g})")
    sn.add_argument("--out", required=True)
    sn.add_argument("--keep-iq", action="store_true", help="keep the recording")
    sn.add_argument("--station", help="label saved in the recording's metadata")
    sn.add_argument("--simulate", action="store_true", help="made-up recording, no radio")
    sn.add_argument("--simulate-ppm", type=float, default=3.1)
    sn.set_defaults(fn=_wrapped(cmd_snap))

    si = s.add_parser("simulate", help="made-up L1 recording and its RINEX file")
    si.add_argument("base")
    si.add_argument("--lat", type=float)
    si.add_argument("--lon", type=float)
    si.add_argument("--alt", type=float)
    si.add_argument("--time")
    si.add_argument("--clock-ppm", type=float, default=0.0)
    si.add_argument("--seconds", type=float, default=1.0)
    si.add_argument("--seed", type=int, default=1)
    si.set_defaults(fn=_wrapped(cmd_simulate))

    w = s.add_parser("wrap", help="SigMF metadata for a raw IQ file")
    w.add_argument("raw")
    w.add_argument("--rate", required=True)
    w.add_argument("--format", choices=sorted(sigmf_io.DATATYPES), default="ci16_le")
    w.add_argument("--freq", default=str(int(plan.L1)))
    w.add_argument("--time", help="UTC start, e.g. 2013-04-04T06:23:45Z")
    w.set_defaults(fn=_wrapped(cmd_wrap))
