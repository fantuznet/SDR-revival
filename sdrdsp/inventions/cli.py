"""`sdrdsp invent`: list, explain, demonstrate and run the inventions.

python3 -m sdrdsp invent list                  # ratings, live or not, where to listen
python3 -m sdrdsp invent show meteors          # frequencies, how to get input, options, tips
python3 -m sdrdsp invent demo meteors          # simulated scene, self-checked
python3 -m sdrdsp invent demo all              # every one, a pass/fail table
python3 -m sdrdsp invent run ism-census ism.jsonl --set nodes='box=46.5:7.0;pi=46.51:7.0'
python3 -m sdrdsp invent run hydrogen /srv/sdr/hi.sigmf-meta -v   # -v: what it reads and finds
python3 -m sdrdsp invent live meteors airspy                 # live radio, 60 s blocks
rtl_433 -F json -M level | python3 -m sdrdsp invent live ism-census -
python3 -m sdrdsp invent live ism-census station:ism       # an sdrbox station's feed
python3 -m sdrdsp invent live-list                          # what each one listens to
python3 -m sdrdsp invent show pmr446 --country AU           # with the frequencies of a country
"""

from __future__ import annotations

import json
import sys
import time

from ..localbands import here
from . import registry, score
from ._common import rounded
from .local import absent, place


def _opts(pairs) -> dict:
    out = {}
    for p in pairs or []:
        k, sep, v = p.partition("=")
        if not sep:
            raise SystemExit(f"--set wants KEY=VALUE, got {p!r}")
        out[k.strip()] = v.strip()
    bad = finite_problem(out)
    if bad:
        raise SystemExit(bad)
    return out


def finite_problem(opts: dict) -> str | None:
    """'--set x=inf' and friends: a number that is not one."""
    import math

    for k, v in opts.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(f):
            return f"--set {k}={v}: give a finite number"
    return None


def _say(*parts) -> None:
    print(*parts, file=sys.stderr)


def _summary(res: dict) -> str:
    """The plain numbers and short lists of a result, for -v."""
    bits = []
    for k, v in res.items():
        if isinstance(v, float):
            bits.append(f"{k}={v:.4g}")
        elif isinstance(v, bool | int):
            bits.append(f"{k}={v}")
        elif isinstance(v, list):
            bits.append(f"{k}: {len(v)}")
        elif isinstance(v, str) and len(v) < 40:
            bits.append(f"{k}={v}")
    return ", ".join(bits[:12])


def cmd_invent(args) -> int:
    from . import guide

    reg = registry()
    verbose = getattr(args, "verbose", False)
    try:
        country = here(getattr(args, "country", None))
    except ValueError as exc:
        _say(f"--country: {exc}")
        return 2
    if args.action == "live-list":
        from .live import plan

        print(f"{'name':18} {'live':6} {'airspy':7}{'hackrf':7}source")
        for n in reg:
            lv = plan(n, country)
            what = lv.hint if lv.kind else f"not live: {lv.why}"
            if lv.kind == "iq" and lv.freq:
                what = f"{lv.freq / 1e6:.3f} MHz, {lv.seconds:g} s blocks; {what}"
            elif lv.feed:
                at = f" at {lv.freq / 1e6:.3f} MHz" if lv.freq else ""
                what = f"radio via {lv.feed}{at}, or {what}"
            if absent(n, country):
                what = f"not in {place(country)}: sdrdsp invent show {n}"
            r = guide.radios(n, country)
            yes = {d: "yes" if r[d] is None else "no" for d in ("airspy", "hackrf")}
            print(f"{n:18} {lv.kind or '-':6} {yes['airspy']:7}{yes['hackrf']:7}{what}")
        print(
            "\nWhy a radio cannot: sdrdsp invent show NAME (the radios list at the end of Live)",
            file=sys.stderr,
        )
        return 0
    if args.action == "list":
        from .live import plan

        rows = sorted(reg.values(), key=lambda m: -score(m.META))
        print(f"{'name':18} {'inv':>3} {'use':>3} {'diff':>4}  {'live':5} {'where':14} title")
        for m in rows:
            meta = m.META
            freqs = guide.freqs(meta["name"], country)
            where = guide.fmt_hz(freqs[0][0]) if freqs else "(log)"
            if absent(meta["name"], country):
                where = "(not there)"
            print(
                f"{meta['name']:18} {meta['inventiveness']:>3} {meta['usefulness']:>3} "
                f"{meta['difficulty']:>4}  {plan(meta['name']).kind or '-':5} {where:14} {meta['title']}"
            )
        _say("\nMore on one: sdrdsp invent show NAME · try one: sdrdsp invent demo NAME")
        return 0
    if args.name == "all" and args.action in ("show", "run", "live"):
        _say(f"{args.action} needs one invention name, e.g. sdrdsp invent {args.action} meteors")
        _say("names: " + ", ".join(reg))
        return 2
    names = list(reg) if args.name == "all" else [args.name]
    unknown = [n for n in names if n not in reg]
    if unknown:
        _say(guide.unknown(unknown[0], reg))
        return 2
    if args.action == "live":
        from .live import cmd_live

        return cmd_live(args, reg, _opts(args.set))
    if args.action == "show":
        name = names[0]
        if getattr(args, "json", False):
            out = {**reg[name].META, "guide": guide.guide(name, reg[name], country)}
            print(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            print(guide.describe(name, reg[name], country))
        return 0
    if args.action == "demo":
        failed = 0
        for n in names:
            if verbose and len(names) == 1:
                _say(f"{n}: simulating a scene ({reg[n].META['title']}), seed {args.seed}")
            t = time.monotonic()
            res = reg[n].demo(args.seed)
            took = time.monotonic() - t
            failed += not res["ok"]
            if len(names) == 1:
                print(json.dumps(rounded(res), indent=2, ensure_ascii=False))
                _say(
                    f"{n} demo: {'ok, it found what was simulated' if res['ok'] else 'FAILED its own check'}"
                    f" ({took:.2f} s)"
                    + (f"\n  {_summary(rounded(res))}" if verbose else "")
                    + f"\n  next: sdrdsp invent show {n}  (where to listen, how to get real input)"
                )
            else:
                print(f"{'ok ' if res['ok'] else 'FAIL'} {n:18} {took:5.2f} s")
        return 1 if failed else 0
    # run
    name = names[0]
    if not args.input:
        how = guide.GET.get(name, "")
        _say(f"run needs an input: sdrdsp invent run {name} <file>")
        _say(f"  {name} reads: {reg[name].META.get('input', '')}")
        if how:
            _say(f"  get one with: {how}")
        _say(f"  or try the simulated scene: sdrdsp invent demo {name}")
        return 2
    opts = _opts(args.set)
    known = {k for k, _ in guide.options(reg[name])} | {"t0"}
    for k in opts:
        if known and k not in known:
            near = guide.close(k, known)
            _say(
                f"warning: {name} has no option {k!r}"
                + (f" (did you mean {near[0]}?)" if near else "")
                + f"; it reads: {', '.join(sorted(known - {'t0'})) or 'none'}"
            )
    try:
        info, warns = guide.check_input(name, args.input, country)
    except guide.InputError as exc:
        _say(f"cannot run {name}: {exc}")
        return 2
    for w in warns:
        _say(f"warning: {w}")
    if verbose:
        if info["kind"] == "iq":
            _say(
                f"{name}: {args.input}: {info['seconds']:.1f} s of {info['datatype']} at "
                f"{info['rate']:g} S/s, centre {guide.fmt_hz(info['freq']) if info['freq'] else 'unknown'}"
            )
        elif info["kind"] == "text":
            _say(f"{name}: {args.input}: {info['lines']} lines")
        defaults = guide.options(reg[name])
        if defaults:
            _say(
                "options: "
                + ", ".join(
                    f"{k}={opts.get(k, d)}{'' if k in opts else ' (default)'}" for k, d in defaults
                )
            )
    t = time.monotonic()
    try:
        res = reg[name].run(args.input, opts)
    except Exception as exc:  # turn a traceback into what to do about it
        _say(f"cannot run {name}: {guide.explain(name, exc)}")
        if verbose:
            raise
        _say("  (add -v for the full error)")
        return 1
    print(json.dumps(rounded(res), indent=2, ensure_ascii=False))
    if verbose:
        _say(f"{name}: done in {time.monotonic() - t:.2f} s; {_summary(rounded(res))}")
    return 0


def _entry(args) -> None:
    rc = cmd_invent(args)
    if rc:
        raise SystemExit(rc)


def add_parser(sub) -> None:
    p = sub.add_parser(
        "invent", help="fun and useful receive-only experiments (docs/inventions.md)"
    )
    p.add_argument("action", choices=["list", "show", "demo", "run", "live", "live-list"])
    p.add_argument("name", nargs="?", default="all", help="invention name, or all (demo)")
    p.add_argument(
        "input",
        nargs="?",
        help="run: recording or log; live: a radio (airspy, rtlsdr:serial=..), file:<rec>, "
        "- (stdin), a growing log file, or station:<sdrbox station>",
    )
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="options for run")
    p.add_argument("--seed", type=int, default=1, help="random seed for demo")
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="say what is read and found (run, demo), one line per update (live)",
    )
    p.add_argument("--json", action="store_true", help="show: the guide as JSON")
    from .live import add_arguments

    add_arguments(p)
    p.set_defaults(fn=_entry)
