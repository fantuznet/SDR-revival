#!/usr/bin/env python3
"""The docs and the command lines agree.

Every `sdrbox ...` and `sdrdsp ...` command shown in code in the Markdown
files must exist, and every subcommand (and sub-subcommand) must be shown
somewhere. Used by sdrbox/tests/test_consistency.py and
tests/test_consistency.py; run it by hand to see all differences at once:

    python3 scripts/ci/cli_docs.py
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Words after "sdrbox " in code that are not subcommands: package names in
# apt lines, and a station name inside a diagram label.
NOT_COMMANDS = {
    "sdrbox": {"sdrdsp", "station", "starts"},
    "sdrdsp": set(),
}


def subcommands(parser: argparse.ArgumentParser) -> dict[str, dict]:
    """{name: {subname: {...}}} for every subparser, recursively."""
    out: dict[str, dict] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                out[name] = subcommands(sub)
    return out


def all_parsers(
    parser: argparse.ArgumentParser, path=()
) -> Iterator[tuple[tuple, argparse.ArgumentParser]]:
    yield path, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from all_parsers(sub, (*path, name))


def markdown_files() -> list[Path]:
    # The changelog and past release notes describe history, commands that
    # were renamed or removed included.
    skip = (
        "node_modules",
        "/build/",
        "site/vendor",
        "openwebrx/data",
        "CHANGELOG.md",
        "docs/releases/",
    )
    return sorted(
        p
        for p in ROOT.rglob("*.md")
        if not any(s in p.as_posix() for s in skip) and ".git" not in p.parts
    )


def code_snippets(text: str) -> Iterator[str]:
    """Lines of fenced code blocks and inline `code` spans."""
    fence = re.compile(r"^```[^\n]*\n(.*?)^```", re.M | re.S)
    for m in fence.finditer(text):
        yield from m.group(1).splitlines()
    for m in re.finditer(r"`([^`\n]+)`", fence.sub("", text)):
        yield m.group(1)


def uses(text: str, prog: str) -> Iterator[tuple[str, str | None, str]]:
    """(subcommand, next word or None, the code it came from)."""
    pat = re.compile(
        rf"(?:^|[\s;|&(])(?:sudo )?{prog}((?: +-[\w-]+(?:[ =][^\s-]\S*)?)*) +([a-z][a-z0-9-]*)(?: +([a-z][a-z0-9-]*))?"
    )
    for snippet in code_snippets(text):
        for m in pat.finditer(snippet):
            yield m.group(2), m.group(3), snippet


def differences(prog: str, parser: argparse.ArgumentParser) -> list[str]:
    tree = subcommands(parser)
    problems = []
    shown: set[tuple[str, ...]] = set()
    for path in markdown_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(ROOT)
        for cmd, nxt, snippet in uses(text, prog):
            if cmd in NOT_COMMANDS.get(prog, set()):
                continue
            if cmd not in tree:
                problems.append(f"{rel}: `{prog} {cmd}` is not a command: {snippet.strip()[:80]}")
                continue
            shown.add((cmd,))
            if tree[cmd] and nxt:
                if nxt in tree[cmd]:
                    shown.add((cmd, nxt))
                elif not nxt.startswith("-"):
                    problems.append(
                        f"{rel}: `{prog} {cmd} {nxt}`: {cmd} has {', '.join(sorted(tree[cmd]))}"
                    )
    for cmd, subs in sorted(tree.items()):
        if (cmd,) not in shown:
            problems.append(f"`{prog} {cmd}` is not shown in any Markdown file")
        for sub in sorted(subs):
            if (cmd, sub) not in shown:
                problems.append(f"`{prog} {cmd} {sub}` is not shown in any Markdown file")
    return problems


def help_problems(prog: str, parser: argparse.ArgumentParser) -> list[str]:
    """Every subcommand has a one-line help, and every --help renders (a
    stray % in a help string only fails when someone asks for help)."""
    problems = []
    for path, p in all_parsers(parser):
        try:
            p.format_help()
        except (ValueError, TypeError, KeyError) as exc:
            problems.append(f"{prog} {' '.join(path)} --help fails: {exc}")
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                helps = {a.dest: a.help for a in action._choices_actions}
                for name in action.choices:
                    if not helps.get(name):
                        problems.append(f"`{prog} {' '.join((*path, name))}` has no help text")
    return problems


def parsers() -> dict[str, argparse.ArgumentParser]:
    sys.path[:0] = [str(ROOT), str(ROOT / "sdrbox" / "src")]
    from sdrbox.cli import build_parser as sdrbox_parser

    out = {"sdrbox": sdrbox_parser()}
    try:
        from sdrdsp.__main__ import build_parser as sdrdsp_parser
    except ImportError as exc:  # numpy missing: sdrbox alone
        print(f"note: sdrdsp not checked ({exc})", file=sys.stderr)
    else:
        out["sdrdsp"] = sdrdsp_parser()
    return out


def main() -> int:
    problems = []
    for prog, parser in parsers().items():
        problems += differences(prog, parser) + help_problems(prog, parser)
    for p in problems:
        print(p)
    print(f"{len(problems)} difference(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
