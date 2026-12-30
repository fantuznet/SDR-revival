#!/usr/bin/env python3
"""The winget manifests of one released setup program (docs/windows.md, #353).

    python3 packaging/windows/winget.py ADDRESS SHA256 --date 2026-01-31 --out DIR

ADDRESS is the setup program in a GitHub release of this project. It names the
version, so the manifests cannot say a different one. Everything the setup
program itself decides (its id in Windows, its publisher, the oldest Windows) is
read from setup.iss. The three files go into DIR as microsoft/winget-pkgs wants
them; no network, only the standard library.
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

# <publisher>.<package>. It is the name people install, and part of the path in
# winget-pkgs: fixed for good once the first version is in there.
IDENTIFIER = "fantuznet.SDRbox"
LOCALE = "en-US"
SCHEMA = "1.28.0"  # the one the winget-pkgs pull request template asks for
SETUP = Path(__file__).with_name("setup.iss")
MAX_ADDRESS = 300
# Only a final version of this project's setup program: vX.Y.Z twice, the same.
ADDRESS = re.compile(
    r"(?P<repo>https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})/releases/download/"
    r"v(?P<version>[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})/"
    r"sdrbox-windows-x64-(?P=version)-setup\.exe"
)
SHA256 = re.compile(r"[0-9A-Fa-f]{64}")
# Text YAML reads back as the same string without quotes.
PLAIN = re.compile(r"[A-Za-z][A-Za-z0-9 ._/()+-]*(?<! )")
WORDS = {"y", "n", "yes", "no", "on", "off", "true", "false", "null"}

SHORT = "Dashboard and tools for software-defined radio receivers"
DESCRIPTION = (
    "SDR box runs several software-defined radios at once and shows what they receive in the "
    "browser: aircraft, ships, APRS, pagers, wireless sensors and a spectrum. It supports the "
    "RTL-SDR, Airspy, Airspy HF+, HackRF and bladeRF, and brings GNU Radio, SoapySDR, the "
    "drivers and the decoders, which keep their own licenses."
)
# winget installs silently, which skips the last page with its two steps.
NOTES = (
    "Plug the radios in and start 'Radio drivers' from the Start menu once. "
    "Then start 'SDR box dashboard'."
)
TAGS = ["ads-b", "airspy", "aprs", "bladerf", "gnuradio", "hackrf", "rtl-sdr", "sdr", "spectrum"]


class ManifestError(ValueError):
    pass


def setup_facts(text: str) -> dict[str, str]:
    """What setup.iss says about the installed program."""

    def one(pattern: str) -> str:
        found = re.findall(pattern, text, re.MULTILINE)
        if len(found) != 1:
            raise ManifestError(f"setup.iss: expected one line like {pattern}")
        return found[0]

    # Inno Setup writes "{{" for a brace and adds _is1 to its key in Windows.
    guid = one(r"^AppId=\{(\{[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}\})\s*$")
    return {
        "name": one(r'^#define Name "([^"]{2,100})"\s*$'),
        "publisher": one(r"^AppPublisher=([^{}\r\n]{2,100}?)\s*$"),
        "product_code": guid + "_is1",
        "windows": one(r"^MinVersion=([0-9]+\.[0-9]+\.[0-9]+)\s*$") + ".0",
    }


def manifests(address: str, sha256: str, date: str | None, setup: str) -> dict[str, dict]:
    """{file name: content} for the setup program at `address`."""
    m = ADDRESS.fullmatch(address) if len(address) <= MAX_ADDRESS else None
    if not m:
        raise ManifestError(
            "the address must be https://github.com/<owner>/<repository>/releases/download/"
            "vX.Y.Z/sdrbox-windows-x64-X.Y.Z-setup.exe, with the same final version twice"
        )
    if not SHA256.fullmatch(sha256):
        raise ManifestError("the SHA-256 must be 64 hexadecimal digits")
    if date is not None:
        try:
            date = datetime.date.fromisoformat(date).isoformat()
        except ValueError:
            raise ManifestError("the date must be YYYY-MM-DD") from None
    facts = setup_facts(setup)
    repo, version = m["repo"], m["version"]
    head = {"PackageIdentifier": IDENTIFIER, "PackageVersion": version}

    def tail(kind: str) -> dict:
        return {"ManifestType": kind, "ManifestVersion": SCHEMA}

    installer = {
        **head,
        "Platform": ["Windows.Desktop"],
        "MinimumOSVersion": facts["windows"],
        "InstallerType": "inno",
        "Scope": "user",
        "InstallModes": ["interactive", "silent", "silentWithProgress"],
        "UpgradeBehavior": "install",
        "ProductCode": facts["product_code"],
        **({"ReleaseDate": date} if date else {}),
        "Installers": [
            {"Architecture": "x64", "InstallerUrl": address, "InstallerSha256": sha256.upper()}
        ],
        **tail("installer"),
    }
    guide = f"{repo}/blob/main/docs/windows.md"
    locale = {
        **head,
        "PackageLocale": LOCALE,
        "Publisher": facts["publisher"],
        "PublisherUrl": repo,
        "PublisherSupportUrl": f"{repo}/issues",
        "PackageName": facts["name"],
        "PackageUrl": repo,
        "License": "MIT",
        "LicenseUrl": f"{repo}/blob/main/LICENSE",
        "ShortDescription": SHORT,
        "Description": DESCRIPTION,
        "Moniker": "sdrbox",
        "Tags": TAGS,
        "ReleaseNotesUrl": f"{repo}/releases/tag/v{version}",
        "InstallationNotes": NOTES,
        "Documentations": [{"DocumentLabel": "SDR box on Windows", "DocumentUrl": guide}],
        **tail("defaultLocale"),
    }
    return {
        f"{IDENTIFIER}.yaml": {**head, "DefaultLocale": LOCALE, **tail("version")},
        f"{IDENTIFIER}.installer.yaml": installer,
        f"{IDENTIFIER}.locale.{LOCALE}.yaml": locale,
    }


def scalar(value: str) -> str:
    if PLAIN.fullmatch(value) and value.lower() not in WORDS:
        return value
    return json.dumps(value, ensure_ascii=False)  # a JSON string is a YAML string


def to_yaml(content: dict) -> str:
    """The few shapes a manifest has: text, a list of text, a list of flat tables."""
    kind = content["ManifestType"]
    lines = [
        "# Made by packaging/windows/winget.py of SDR box",
        f"# yaml-language-server: $schema=https://aka.ms/winget-manifest.{kind}.{SCHEMA}.schema.json",
        "",
    ]
    for key, value in content.items():
        if isinstance(value, str):
            lines.append(f"{key}: {scalar(value)}")
            continue
        lines.append(f"{key}:")
        for item in value:
            if isinstance(item, str):
                lines.append(f"- {scalar(item)}")
            else:
                pairs = [f"{k}: {scalar(v)}" for k, v in item.items()]
                lines += [f"{'- ' if i == 0 else '  '}{pair}" for i, pair in enumerate(pairs)]
    return "\n".join(lines) + "\n"


def folder(version: str) -> Path:
    """Where winget-pkgs keeps this version."""
    publisher, package = IDENTIFIER.split(".")
    return Path("manifests", publisher[0].lower(), publisher, package, version)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the winget manifests of a released version.")
    ap.add_argument("address", help="https address of the setup program in its GitHub release")
    ap.add_argument("sha256", help="its SHA-256, as in the .sha256 file next to it")
    ap.add_argument("--date", help="release date, YYYY-MM-DD")
    ap.add_argument("--out", type=Path, required=True, help="folder that gets manifests/...")
    args = ap.parse_args(argv)
    try:
        files = manifests(
            args.address, args.sha256, args.date, SETUP.read_text(encoding="utf-8-sig")
        )
    except (ManifestError, OSError) as e:
        print(f"winget.py: {e}", file=sys.stderr)
        return 2
    target = args.out / folder(files[f"{IDENTIFIER}.yaml"]["PackageVersion"])
    target.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (target / name).write_text(to_yaml(content), encoding="utf-8", newline="\n")
    print(target.as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
