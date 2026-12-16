"""`sdrdsp invent`: list, explain, demonstrate and run the inventions.

python3 -m sdrdsp invent list
python3 -m sdrdsp invent demo meteors          # simulated scene, self-checked
python3 -m sdrdsp invent demo all              # every one, a pass/fail table
python3 -m sdrdsp invent run ism-census ism.jsonl --set nodes='box=46.5:7.0;pi=46.51:7.0'
python3 -m sdrdsp invent run hydrogen /srv/sdr/hi.sigmf-meta
python3 -m sdrdsp invent live meteors airspy                 # live radio, 60 s blocks
rtl_433 -F json -M level | python3 -m sdrdsp invent live ism-census -
python3 -m sdrdsp invent live ism-census station:ism       # an sdrbox station's feed
python3 -m sdrdsp invent live-list                          # what each one listens to
"""

from __future__ import annotations

import json
import sys
import time

from . import registry, score
from ._common import rounded


def _opts(pairs) -> dict:
    out = {}
    for p in pairs or []:
        k, sep, v = p.partition("=")
        if not sep:
            raise SystemExit(f"--set wants KEY=VALUE, got {p!r}")
        out[k.strip()] = v.strip()
    return out


def cmd_invent(args) -> int:
    reg = registry()
    if args.action == "live-list":
        from .live import plan

        print(f"{'name':18} {'live':6} source")
        for n in reg:
            lv = plan(n)
            what = lv.hint if lv.kind else f"not live: {lv.why}"
            if lv.kind == "iq" and lv.freq:
                what = f"{lv.freq / 1e6:.3f} MHz, {lv.seconds:g} s blocks; {what}"
            print(f"{n:18} {lv.kind or '-':6} {what}")
        return 0
    if args.action == "live":
        from .live import cmd_live

        if args.name == "all":
            print("live needs one invention name", file=sys.stderr)
            return 2
        return cmd_live(args, reg, _opts(args.set))
    if args.action == "list":
        rows = sorted(reg.values(), key=lambda m: -score(m.META))
        print(f"{'name':18} {'inv':>3} {'use':>3} {'diff':>4}  title")
        for m in rows:
            meta = m.META
            print(
                f"{meta['name']:18} {meta['inventiveness']:>3} {meta['usefulness']:>3} "
                f"{meta['difficulty']:>4}  {meta['title']}"
            )
        return 0
    names = list(reg) if args.name == "all" else [args.name]
    unknown = [n for n in names if n not in reg]
    if unknown:
        print(f"unknown invention {unknown[0]!r}; try: {', '.join(reg)}", file=sys.stderr)
        return 2
    if args.action == "show":
        print(json.dumps(reg[names[0]].META, indent=2, ensure_ascii=False))
        print((reg[names[0]].__doc__ or "").strip())
        return 0
    if args.action == "demo":
        failed = 0
        for n in names:
            t = time.monotonic()
            res = reg[n].demo(args.seed)
            took = time.monotonic() - t
            failed += not res["ok"]
            if len(names) == 1:
                print(json.dumps(rounded(res), indent=2, ensure_ascii=False))
            else:
                print(f"{'ok ' if res['ok'] else 'FAIL'} {n:18} {took:5.2f} s")
        return 1 if failed else 0
    if not args.input:
        print("run needs an input file", file=sys.stderr)
        return 2
    res = reg[names[0]].run(args.input, _opts(args.set))
    print(json.dumps(rounded(res), indent=2, ensure_ascii=False))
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
    from .live import add_arguments

    add_arguments(p)
    p.set_defaults(fn=_entry)
