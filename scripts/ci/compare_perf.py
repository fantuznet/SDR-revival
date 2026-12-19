"""Compare the four primary reports from the Benchmarks job in a fixed order."""

import argparse
from pathlib import Path

from sdrbox.perf import compare, load


def comparison(root: Path, quick: bool) -> str:
    reports = []
    for arch in ("x86-64", "arm64"):
        for image in ("debian:trixie", "ubuntu:26.04"):
            # Each artifact contains perf-out/ and optionally perf-rerun/.
            # The latter is evidence for the regression guard, not another host.
            distro = image.split(":")[0]
            folder = root / f"perf-{arch}-{distro}" / "perf-out"
            paths = folder.glob("perf-*.json")
            path = next(paths, None)
            if not path or next(paths, None):
                raise ValueError(f"expected exactly one primary report in {folder}")
            report = load(path)
            if report.get("label") != f"{image} {arch}" or report.get("quick") is not quick:
                raise ValueError(f"wrong host or benchmark mode in {path}")
            if not report.get("results"):
                raise ValueError(f"no measurements in {path}")
            reports.append(report)
    return "# sdrbox benchmarks\n\n" + compare(reports)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    try:
        print(comparison(args.root, args.quick), end="")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
