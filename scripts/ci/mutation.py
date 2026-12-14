#!/usr/bin/env python3
"""Mutation testing for one sdrbox module, with a Markdown report.

mutmut changes the code in small ways (a < becomes <=, a constant changes,
a line is dropped) and runs the tests that cover it. A "survived" mutant is
a change no test noticed: behaviour that is not really tested. The nightly
workflow runs this once per module in parallel and puts the report in the
run summary; it does not fail on survivors (report only) unless --min-score.

    cd sdrbox && python3 ../scripts/ci/mutation.py src/sdrbox/units.py
    cd sdrbox && python3 ../scripts/ci/mutation.py src/sdrbox/config.py --min-score 70
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

KILLED = {"killed", "timeout", "segfault", "suspicious"}


def set_source(pyproject: Path, module: str) -> str:
    """Point [tool.mutmut] source_paths at one module; returns the old text."""
    text = pyproject.read_text()
    new, n = re.subn(
        r"(?ms)^source_paths = \[.*?^\]", f'source_paths = ["{module}"]', text, count=1
    )
    if not n:
        raise SystemExit(f"{pyproject}: no [tool.mutmut] source_paths to set")
    pyproject.write_text(new)
    return text


def results() -> dict[str, str]:
    out = subprocess.run(
        [sys.executable, "-m", "mutmut", "results", "--all", "true"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    found = {}
    for line in out.splitlines():
        m = re.match(r"\s*(\S+): (\S.*)$", line)
        if m:
            found[m[1]] = m[2].strip()
    return found


def report(module: str, status: dict[str, str]) -> tuple[str, float]:
    counts = Counter(status.values())
    killed = sum(n for s, n in counts.items() if s in KILLED)
    survived = counts.get("survived", 0)
    tested = killed + survived
    score = 100.0 * killed / tested if tested else 100.0
    lines = [
        f"### Mutation testing: `{module}`",
        "",
        f"**{score:.0f}%** of {tested} mutants caught ({killed} killed, {survived} survived"
        + "".join(f", {n} {s}" for s, n in sorted(counts.items()) if s not in KILLED | {"survived"})
        + ").",
    ]
    survivors = sorted(k for k, v in status.items() if v == "survived")
    if survivors:
        lines += ["", "<details><summary>Survivors (see one with `mutmut show NAME`)</summary>", ""]
        lines += [f"- `{s}`" for s in survivors[:200]]
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n", score


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("module", help="path under sdrbox/, e.g. src/sdrbox/units.py")
    ap.add_argument("--min-score", type=float, default=0.0, help="fail below this percentage")
    ap.add_argument("--max-children", default=str(os.cpu_count() or 2))
    args = ap.parse_args()

    pyproject = Path("pyproject.toml")
    shutil.rmtree("mutants", ignore_errors=True)
    old = set_source(pyproject, args.module)
    try:
        run = subprocess.run(
            [sys.executable, "-m", "mutmut", "run", "--max-children", args.max_children],
            check=False,
        )
        status = results()
    finally:
        pyproject.write_text(old)
    if run.returncode and not status:
        print(f"mutmut failed ({run.returncode}) before testing any mutant", file=sys.stderr)
        return run.returncode
    text, score = report(args.module, status)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text)
    return 1 if score < args.min_score else 0


if __name__ == "__main__":
    sys.exit(main())
