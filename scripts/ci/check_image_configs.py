#!/usr/bin/env python3
"""Check the rendered USB installer configs (image/build-iso.sh --render-only).

    python3 scripts/ci/check_image_configs.py DIR [--schema autoinstall-schema.json]

DIR holds preseed.cfg (Debian) and/or autoinstall.yaml (Ubuntu). The preseed
gets a line-format check here; CI also runs `debconf-set-selections -c` on it
in a Debian container. The autoinstall file is parsed as YAML, checked for the
keys the SDR box relies on and, with --schema, validated against Subiquity's
published JSON schema (needs the jsonschema module).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

DEBCONF_TYPES = {
    "string",
    "boolean",
    "select",
    "multiselect",
    "password",
    "note",
    "text",
    "title",
    "error",
}
PRESEED_REQUIRED = {
    "netcfg/get_hostname",
    "passwd/username",
    "passwd/user-password-crypted",
    "partman-auto/method",
    "preseed/late_command",
    "pkgsel/include",
}


def check_preseed(path: Path) -> list[str]:
    errors: list[str] = []
    seen: dict[str, str] = {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 3)
        if len(parts) < 3:
            errors.append(f"{path}:{n}: expected '<owner> <question> <type> [value]': {line}")
            continue
        _owner, question, qtype = parts[:3]
        value = parts[3] if len(parts) == 4 else ""
        if qtype not in DEBCONF_TYPES:
            errors.append(f"{path}:{n}: unknown debconf type {qtype!r}")
        if qtype == "boolean" and value not in {"true", "false"}:
            errors.append(f"{path}:{n}: boolean {question} must be true or false, not {value!r}")
        if "@" in value and value.strip("@").isupper():
            errors.append(f"{path}:{n}: unrendered placeholder {value}")
        if question in seen:
            errors.append(f"{path}:{n}: {question} set twice")
        seen[question] = value
    errors += [f"{path}: missing {q}" for q in sorted(PRESEED_REQUIRED - seen.keys())]
    if "late-command.sh" not in seen.get("preseed/late_command", ""):
        errors.append(f"{path}: preseed/late_command must run late-command.sh")
    if "openssh-server" not in seen.get("pkgsel/include", ""):
        errors.append(f"{path}: pkgsel/include must install openssh-server")
    return errors


def check_autoinstall(path: Path, schema: Path | None) -> list[str]:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"{path}: not valid YAML: {exc}"]
    if not isinstance(doc, dict) or set(doc) != {"autoinstall"}:
        return [f"{path}: the only top-level key must be 'autoinstall'"]
    ai = doc["autoinstall"]
    errors: list[str] = []
    if ai.get("version") != 1:
        errors.append(f"{path}: autoinstall.version must be 1")
    identity = ai.get("identity") or {}
    errors += [
        f"{path}: identity.{k} is required"
        for k in ("hostname", "username", "password")
        if not identity.get(k)
    ]
    if not (ai.get("ssh") or {}).get("install-server"):
        errors.append(f"{path}: ssh.install-server must be true")
    if not (ai.get("storage") or {}).get("layout"):
        errors.append(f"{path}: storage.layout is required")
    if not any("late-command.sh" in str(c) for c in ai.get("late-commands") or []):
        errors.append(f"{path}: late-commands must run late-command.sh")
    if schema is not None:
        import jsonschema  # only needed with --schema

        validator = jsonschema.Draft7Validator(json.loads(schema.read_text(encoding="utf-8")))
        for err in sorted(validator.iter_errors(ai), key=lambda e: list(e.path)):
            where = "/".join(str(p) for p in err.path) or "(top)"
            errors.append(f"{path}: schema: {where}: {err.message}")
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dir", type=Path)
    ap.add_argument("--schema", type=Path, help="Subiquity autoinstall-schema.json")
    args = ap.parse_args(argv)

    errors: list[str] = []
    checked = 0
    if (p := args.dir / "preseed.cfg").is_file():
        errors += check_preseed(p)
        checked += 1
    if (p := args.dir / "autoinstall.yaml").is_file():
        errors += check_autoinstall(p, args.schema)
        checked += 1
    if not checked:
        errors.append(f"{args.dir}: no preseed.cfg or autoinstall.yaml to check")
    for e in errors:
        print(e, file=sys.stderr)
    if not errors:
        print(f"OK: {checked} installer config(s) in {args.dir}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
