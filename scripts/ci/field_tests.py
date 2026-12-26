#!/usr/bin/env python3
"""The list of field tests (sdrbox/src/sdrbox/fieldtests.yaml), the GitHub issues and
docs/field-tests.md say the same.

The dashboard never asks GitHub, so the list that ships with it can fall behind.
`compare` reads the issues and prints every difference: a line of a task list that is
not on the list, a tick that only one of the two has, an open issue labelled
"hardware" that is missing. It changes nothing. The weekly workflow field-tests.yml runs
it, and so does whoever makes a release (docs/releasing.md). It is no check of a pull
request: closing an issue must not turn somebody else's work red.

    python3 scripts/ci/field_tests.py compare            # asks api.github.com
    python3 scripts/ci/field_tests.py compare --issues saved.json
    python3 scripts/ci/field_tests.py docs               # writes the list into the document
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdrbox/src"))

from sdrbox.fieldtests import ISSUES, Catalog, Test, catalog, labels  # noqa: E402

REPO = "fantuznet/sdr-revival"
LABEL = "hardware"
DOC = ROOT / "docs/field-tests.md"
BEGIN, END = "<!-- field tests: begin -->", "<!-- field tests: end -->"
TASK = re.compile(r"^\s*[-*+] \[([ xX])\] +(.+?)\s*$", re.M)


# -- the issues ---------------------------------------------------------------------


def fetch(repo: str) -> list[dict]:
    """Every issue of the repository, open and closed, without the pull requests."""
    out: list[dict] = []
    for page in range(1, 101):
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/issues?state=all&per_page=100&page={page}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "field-tests"},
        )
        if token := os.environ.get("GITHUB_TOKEN"):
            req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=30) as answer:
            rows = json.load(answer)
        out += rows
        if len(rows) < 100:
            break
    return [i for i in out if "pull_request" not in i]


def plain(text: str) -> str:
    """A line without its Markdown: how the list names it."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", re.sub(r"[`*]|(?<!\w)__?(?=\w)|(?<=\w)__?(?!\w)", "", text)).strip()


def tasks(body: str | None) -> list[tuple[bool, str]]:
    """The task list of an issue: (ticked, line)."""
    return [(m[1] != " ", plain(m[2])) for m in TASK.finditer(body or "")]


def of_test(test: Test, issue: dict | None) -> list[str]:
    if issue is None:
        return ["there is no such issue"]
    lines, out = tasks(issue.get("body")), []
    met: dict[int, str] = {}
    for check in (c for c in test.checks if c.line):
        found = [n for n, (_, line) in enumerate(lines) if line.startswith(check.line)]
        if len(found) != 1:
            many = f"{len(found)} lines begin" if found else "no line begins"
            out.append(f"{many} with {check.line!r} ({check.id})")
            continue
        n = found[0]
        if n in met:
            out.append(f"{check.id} and {met[n]} are the same line: {lines[n][1]!r}")
        met[n] = check.id
        ticked = lines[n][0]
        if ticked and not check.proven:
            out.append(f"{check.id} is ticked on GitHub and not proven in the list")
        if check.proven and not ticked:
            out.append(f"{check.id} is proven in the list and not ticked on GitHub")
    for n, (_, line) in enumerate(lines):
        if n not in met and not any(line.startswith(o) for o in test.other):
            out.append(f"not on the list: {line!r}")
    for o in test.other:
        if not any(line.startswith(o) for _, line in lines):
            out.append(f"no line begins with {o!r} (other)")
    left = [c.id for c in test.checks if not c.proven]
    waiting = any(not ticked for n, (ticked, _) in enumerate(lines) if n not in met)
    if issue["state"] == "closed" and left:
        out.append(f"closed on GitHub, and the list still has {', '.join(left)} open")
    if issue["state"] == "open" and not left and not waiting:
        out.append("everything is proven, and the issue is still open")
    return out


def differences(tests: Catalog, issues: list[dict]) -> list[str]:
    by_number = {i["number"]: i for i in issues}
    out = [
        f"{ISSUES}{t.issue} ({t.id}): {said}"
        for t in tests.tests
        for said in of_test(t, by_number.get(t.issue))
    ]
    known = {t.issue for t in tests.tests} | set(tests.left_out)
    for i in sorted(issues, key=lambda i: i["number"]):
        named = {label["name"] for label in i.get("labels", ())}
        if i["state"] == "open" and LABEL in named and i["number"] not in known:
            out.append(f"{ISSUES}{i['number']} ({i['title']}): labelled {LABEL!r}, not on the list")
    for number in tests.left_out:
        if by_number.get(number, {}).get("state") != "open":
            out.append(f"{ISSUES}{number}: left out of the list, and not open any more")
    return out


# -- the document --------------------------------------------------------------------------


def document(tests: Catalog) -> str:
    """The list as Markdown, for docs/field-tests.md."""
    done = sum(c.proven is not None for c in tests.checks.values())
    out = [
        f"Compared with the issues on {tests.checked}: {done} of {len(tests.checks)} points proven.",
        "",
    ]
    for area, title in tests.areas.items():
        out += [f"### {title}", ""]
        for t in (t for t in tests.tests if t.area == area):
            proven = sum(c.proven is not None for c in t.checks)
            facts = [f"[Issue {t.issue}]({ISSUES}{t.issue})", f"{proven} of {len(t.checks)} proven"]
            if t.radios:
                facts.append(labels(t.radios, "or"))
            if t.doc:
                facts.append(f"[how it works]({t.doc})")
            out += [f"#### {t.title}", "", " · ".join(facts), ""]
            if t.needs:
                out += [f"It takes {t.needs}.", ""]
            if t.note:
                out += [t.note, ""]
            for c in t.checks:
                p = c.proven
                said = f" *{p['date']}, {p['with']}: {p['said']}*" if p else ""
                out.append(f"- [{'x' if p else ' '}] {c.text}{said}")
            out.append("")
    return "\n".join(out)


def written(text: str, tests: Catalog) -> str:
    """The document with the list of today between its two marks."""
    head, begin, rest = text.partition(BEGIN)
    _, end, tail = rest.partition(END)
    if not begin or not end:
        raise SystemExit(f"{DOC}: needs {BEGIN} and {END}")
    return f"{head}{BEGIN}\n\n{document(tests)}\n{END}{tail}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("compare", "docs"))
    parser.add_argument("--repo", default=REPO)
    parser.add_argument(
        "--issues", type=Path, nargs="+", help="saved answers of the GitHub API, instead of asking"
    )
    args = parser.parse_args(argv)
    tests = catalog()
    if args.action == "docs":
        DOC.write_text(written(DOC.read_text(encoding="utf-8"), tests), encoding="utf-8")
        return 0
    if args.issues:
        pages = [json.loads(p.read_text(encoding="utf-8")) for p in args.issues]
        issues = [i for page in pages for i in page if "pull_request" not in i]
    else:
        issues = fetch(args.repo)
    found = differences(tests, issues)
    print("\n".join(found) or "The list of field tests and the issues say the same.")
    if found:
        print(
            f"\n{len(found)} differences. Correct the issue or sdrbox/src/sdrbox/fieldtests.yaml, "
            "set its `checked:` to today, then run: python3 scripts/ci/field_tests.py docs"
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
