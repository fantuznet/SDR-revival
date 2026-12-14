#!/usr/bin/env python3
"""Run every invention's demo over many random scenes and report the pass rate.

The test suite runs each demo on two seeds; this runs them on hundreds, on
GitHub's runners (workflow inventions-soak.yml), to catch the analyses that
only work on lucky scenes. Usage:

    python3 scripts/ci/invent_soak.py --seeds 200 [--min-rate 0.97] [--only NAME,NAME]
                                      [--summary FILE] [--json FILE]

Exit status 1 if any invention passes fewer than --min-rate of its scenes
or raises an exception.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sdrdsp.inventions import registry


def soak(name: str, mod, seeds: int, first: int) -> dict:
    fails, errors = [], []
    t0 = time.monotonic()
    for seed in range(first, first + seeds):
        try:
            if not mod.demo(seed)["ok"]:
                fails.append(seed)
        except Exception:  # report every crash with its seed
            errors.append({"seed": seed, "trace": traceback.format_exc(limit=3)})
    passed = seeds - len(fails) - len(errors)
    return {
        "name": name,
        "seeds": seeds,
        "passed": passed,
        "rate": passed / seeds,
        "failed_seeds": fails[:20],
        "errors": errors[:3],
        "seconds_per_scene": (time.monotonic() - t0) / seeds,
    }


def table(results: list[dict], min_rate: float) -> str:
    out = [
        "| Invention | Scenes | Passed | Rate | s/scene | Failed seeds (first 20) |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in results:
        mark = "" if r["rate"] >= min_rate and not r["errors"] else " ❌"
        seeds = ", ".join(map(str, r["failed_seeds"])) or "-"
        if r["errors"]:
            seeds += f" (crash at seed {r['errors'][0]['seed']})"
        out.append(
            f"| {r['name']}{mark} | {r['seeds']} | {r['passed']} | {r['rate']:.1%} "
            f"| {r['seconds_per_scene']:.2f} | {seeds} |"
        )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seeds", type=int, default=50)
    ap.add_argument("--first", type=int, default=1, help="first seed")
    ap.add_argument("--min-rate", type=float, default=0.97)
    ap.add_argument("--only", default="", help="comma-separated invention names")
    ap.add_argument("--summary", help="append a Markdown table here (e.g. $GITHUB_STEP_SUMMARY)")
    ap.add_argument("--json", help="write the full results here")
    args = ap.parse_args(argv)
    reg = registry()
    names = [n for n in args.only.split(",") if n] or list(reg)
    unknown = [n for n in names if n not in reg]
    if unknown:
        print(f"unknown invention(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    results = []
    for name in names:
        r = soak(name, reg[name], args.seeds, args.first)
        results.append(r)
        print(
            f"{name:18s} {r['passed']:4d}/{r['seeds']}  {r['seconds_per_scene']:.2f} s/scene",
            flush=True,
        )
        for e in r["errors"]:
            print(f"::error title={name} crashed (seed {e['seed']})::{e['trace'].splitlines()[-1]}")
    md = table(results, args.min_rate)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as f:
            f.write(f"### Inventions soak: {args.seeds} scenes each\n\n{md}\n\n")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1))
    bad = [r["name"] for r in results if r["rate"] < args.min_rate or r["errors"]]
    if bad:
        print(f"below {args.min_rate:.0%} or crashed: {', '.join(bad)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
