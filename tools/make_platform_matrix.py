#!/usr/bin/env python3
"""Write the two tables in docs/platforms.md from the code that decides them:
components x platforms (sdrbox/src/sdrbox/components.txt) and features x
radios (sdrbox/src/sdrbox/capabilities.py). CI fails when the page is stale.

    python3 tools/make_platform_matrix.py          rewrite docs/platforms.md
    python3 tools/make_platform_matrix.py --check  exit 1 if it would change
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sdrbox" / "src"))

from sdrbox import capabilities, components  # noqa: E402

DOC = ROOT / "docs" / "platforms.md"


def table(rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * len(rows[0])]
    out += ["| " + " | ".join(c.replace("|", "\\|") for c in r) + " |" for r in rows[1:]]
    return "\n".join(out)


def fill(text: str, name: str, body: str) -> str:
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    a, b = text.index(start) + len(start), text.index(end)
    return text[:a] + "\n" + body + "\n" + text[b:]


def render(text: str) -> str:
    text = fill(text, "platforms", table(components.platform_matrix()))
    return fill(text, "radios", table(capabilities.radio_matrix()))


def main(argv: list[str]) -> int:
    old = DOC.read_text(encoding="utf-8")
    new = render(old)
    if "--check" in argv:
        if new != old:
            print(f"{DOC.relative_to(ROOT)} is stale: run python3 tools/make_platform_matrix.py")
            return 1
        return 0
    DOC.write_text(new, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
