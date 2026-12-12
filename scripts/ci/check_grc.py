#!/usr/bin/env python3
"""Structural check of every GNU Radio Companion flowgraph, without GNU Radio.

grcc (in the gnuradio CI job) is the real compiler; this runs in seconds on
every push and catches what a hand edit or a merge typically breaks:
YAML that no longer parses, missing sections, duplicate block names,
connections to blocks that do not exist, and flowgraph ids that do not match
their file name (grcc names the generated script after the id).

    python3 scripts/ci/check_grc.py [files...]
"""

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def check(path: Path) -> list[str]:
    errors = []
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"not valid YAML: {exc}"]
    if not isinstance(doc, dict):
        return ["top level is not a mapping"]
    for key in ("options", "blocks", "connections", "metadata"):
        if key not in doc:
            errors.append(f"missing '{key}' section")
    if errors:
        return errors

    params = (doc["options"] or {}).get("parameters", {})
    fid = params.get("id")
    if fid != path.stem:
        errors.append(f"options id '{fid}' does not match file name '{path.stem}'")
    if params.get("generate_options") is None:
        errors.append("options has no generate_options")
    if not str(doc["metadata"].get("grc_version", "")).startswith("3.10"):
        errors.append(f"grc_version {doc['metadata'].get('grc_version')!r} is not 3.10.x")

    names = {}
    for block in doc["blocks"] or []:
        name = block.get("name")
        if not name or not block.get("id"):
            errors.append(f"block without name or id: {block!r:.80}")
            continue
        if name in names:
            errors.append(f"duplicate block name '{name}'")
        names[name] = block

    for conn in doc["connections"] or []:
        if not (isinstance(conn, list) and len(conn) == 4):
            errors.append(f"malformed connection {conn!r}")
            continue
        src, _, dst, _ = conn
        for end in (src, dst):
            if end not in names:
                errors.append(f"connection {conn} names unknown block '{end}'")
            elif names[end].get("states", {}).get("state") == "disabled":
                errors.append(f"connection {conn} uses disabled block '{end}'")
    return errors


def main(argv: list[str]) -> int:
    files = [Path(a) for a in argv] or sorted((ROOT / "gnuradio" / "flowgraphs").glob("*.grc"))
    if not files:
        print("no .grc files found", file=sys.stderr)
        return 1
    failed = 0
    for path in files:
        errors = check(path)
        status = "ok" if not errors else "FAIL"
        shown = path.relative_to(ROOT) if path.resolve().is_relative_to(ROOT) else path
        print(f"{status:4} {shown}")
        for err in errors:
            print(f"     {err}")
        failed += bool(errors)
    print(f"{len(files) - failed}/{len(files)} flowgraphs pass the structural check")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
