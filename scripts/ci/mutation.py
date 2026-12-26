#!/usr/bin/env python3
"""Mutation testing for one sdrbox module, with a Markdown report.

mutmut changes the code in small ways (a < becomes <=, a constant changes,
a line is dropped) and runs the tests that cover it. A "survived" mutant is
a change no test noticed: behaviour that is not really tested. The nightly
workflow runs this once per module in parallel and puts the report in the
run summary; it does not fail on survivors (report only) unless --min-score.

It does fail when mutmut stopped early or tested nothing: that is no score.

The changed copy of sdrbox stands beside it in the repository (`mutants_dir` in
sdrbox/pyproject.toml), where its tests find scripts/, sdrdsp/ and the rest.

    cd sdrbox && python3 ../scripts/ci/mutation.py src/sdrbox/units.py
    cd sdrbox && python3 ../scripts/ci/mutation.py src/sdrbox/config.py --min-score 70
    cd sdrbox && python3 ../scripts/ci/mutation.py src/sdrbox/config.py --max-minutes 30
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

# "suspicious" is a test run that could not even begin with the change: caught, too.
KILLED = {"killed", "timeout", "segfault", "suspicious"}
UNTESTED = {"no tests": "no test runs that code", "not checked": "not reached"}
STOP_S = 120  # for mutmut to end the test runs that are on when the time is up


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


def run_mutmut(children: str, minutes: float) -> tuple[int, bool]:
    """(exit code, whether the time was up). mutmut keeps each result as it comes and
    begins with the changes that take the fewest tests, so an early end is no loss."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "mutmut", "run", "--max-children", children],
        start_new_session=True,
    )
    try:
        return proc.wait(minutes * 60 if minutes else None), False
    except subprocess.TimeoutExpired:
        proc.send_signal(signal.SIGINT)
        try:
            return proc.wait(STOP_S), True
        except subprocess.TimeoutExpired:
            return 0, True
    finally:
        with contextlib.suppress(ProcessLookupError):  # and what a test left running
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def _named(title: str, names: list[str]) -> list[str]:
    more = [f"- and {len(names) - 200} more"] if len(names) > 200 else []
    listed = [f"- `{n}`" for n in names[:200]]
    return ["", f"<details><summary>{title}</summary>", "", *listed, *more, "", "</details>"]


def report(module: str, status: dict[str, str], minutes: float = 0) -> tuple[str, float | None]:
    """The Markdown text and the score in percent, None when nothing was tested."""
    counts = Counter(status.values())
    killed = sum(n for s, n in counts.items() if s in KILLED)
    survived = counts.pop("survived", 0)
    tested = killed + survived
    score = 100.0 * killed / tested if tested else None
    lines = [f"### Mutation testing: `{module}`", ""]
    if score is None:
        lines += [f"**No score: none of the {len(status)} mutants was tested.**"]
    else:
        # Rounded down: 100 % means that every one was caught.
        lines += [
            f"**{int(score)}%** of {tested} tested mutants caught ({killed} killed, {survived} survived)."
        ]
    rest = {s: n for s, n in sorted(counts.items()) if s not in KILLED}
    if rest:
        said = ", ".join(f"{n} {UNTESTED.get(s, s)}" for s, n in rest.items())
        lines += ["", f"Of {len(status)} mutants in all: {said}."]
    if minutes and "not checked" in rest:
        lines[-1] += f" The time was up after {minutes:g} minutes."
    if survivors := sorted(k for k, v in status.items() if v == "survived"):
        lines += _named("Survivors (see one with `mutmut show NAME`)", survivors)
    if bare := sorted(
        {re.sub(r"__mutmut_\d+$", "", k) for k, v in status.items() if v == "no tests"}
    ):
        lines += _named("Functions that no test runs", bare)
    return "\n".join(lines) + "\n", score


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("module", help="path under sdrbox/, e.g. src/sdrbox/units.py")
    ap.add_argument("--min-score", type=float, default=0.0, help="fail below this percentage")
    ap.add_argument("--max-children", default=str(os.cpu_count() or 2))
    ap.add_argument(
        "--max-minutes", type=float, default=0.0, help="stop then and report what is known"
    )
    args = ap.parse_args()

    pyproject = Path("pyproject.toml")
    old = set_source(pyproject, args.module)
    try:
        mutants = Path(tomllib.loads(old)["tool"]["mutmut"].get("mutants_dir", "mutants"))
        shutil.rmtree(mutants, ignore_errors=True)
        code, time_up = run_mutmut(args.max_children, args.max_minutes)
        status = results()
    finally:
        pyproject.write_text(old)
    text, score = report(args.module, status, args.max_minutes if time_up else 0)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text)
    if code and not time_up:
        print(f"mutmut ended early ({code}), see above", file=sys.stderr)
        return code
    if score is None:
        print("no mutant was tested", file=sys.stderr)
        return 1
    return 1 if score < args.min_score else 0


if __name__ == "__main__":
    sys.exit(main())
