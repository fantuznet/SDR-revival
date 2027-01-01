#!/usr/bin/env python3
"""The signed apt repository of the released .deb packages (docs/apt-repository.md).

    apt_repo.py fetch --repo OWNER/NAME --out DIR [--keep 5]
        Download the .deb files of the newest releases with gh. Each file must have
        the digest GitHub recorded and an attestation of this project's Release workflow.
    apt_repo.py build --debs DIR --public-key FILE --out DIR [--keep 5]
        Write the repository. The private key is read from $APT_SIGNING_KEY (its
        text, armored) and must be the one of FILE, which boxes trust.

DIR holds one folder per release, named like its tag (v0.30.0). `fetch` takes one
release more than the repository offers: `build` needs it for the index files that
were published before the newest release came out (see `stale_indexes`).

Needs dpkg-deb, gpg and, for fetch, gh. Standard library only: this code runs next
to the signing key.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / "packaging/apt/sdr-box.sources"
KEYRING = "sdr-box-archive-keyring.asc"
SUITE = "stable"
COMPONENT = "main"
ARCHITECTURES = ("amd64", "arm64")
KEEP = 5  # releases on offer; about 5 MB each, and GitHub Pages allows 1 GB
REQUIRED = {"sdr-box", "sdrbox", "sdrdsp"}
TAG = re.compile(r"v(\d{1,6})\.(\d{1,6})\.(\d{1,6})")  # no pre-releases
DEB = re.compile(r"[a-z0-9][a-z0-9.+-]*_[A-Za-z0-9.+~]+_(?:all|amd64|arm64)\.deb")
MAX_DEB = 64 * 1024 * 1024


def die(text: str) -> None:
    sys.exit(f"apt_repo.py: {text}")


def run(*command: str, **options) -> str:
    done = subprocess.run(command, capture_output=True, text=True, check=False, **options)
    if done.returncode:
        die(f"{' '.join(command[:3])} failed: {done.stderr.strip()[-2000:]}")
    return done.stdout


def version_of(tag: str) -> tuple[int, ...]:
    found = TAG.fullmatch(tag)
    if not found:
        raise ValueError(f"not a release tag: {tag}")
    return tuple(int(n) for n in found.groups())


# -- fetch ---------------------------------------------------------------------------


def choose(releases: list[dict], count: int) -> list[dict]:
    """The newest published releases, by version and not by date."""
    stable = [
        r
        for r in releases
        if not r["draft"] and not r["prerelease"] and TAG.fullmatch(r["tag_name"])
    ]
    return sorted(stable, key=lambda r: version_of(r["tag_name"]), reverse=True)[:count]


def fetch(repo: str, out: Path, keep: int) -> None:
    listing = json.loads(run("gh", "api", f"repos/{repo}/releases?per_page=100"))
    chosen = choose(listing, keep + 1)
    if not chosen:
        die(f"{repo} has no published release")
    for release in chosen:
        tag = release["tag_name"]
        folder = out / tag
        folder.mkdir(parents=True)
        debs = [a for a in release["assets"] if a["name"].endswith(".deb")]
        if missing := REQUIRED - {a["name"].partition("_")[0] for a in debs}:
            die(f"{tag} has no package {', '.join(sorted(missing))}")
        for asset in debs:
            name, digest = asset["name"], asset.get("digest") or ""
            if not DEB.fullmatch(name):
                die(f"{tag}: unexpected file name {name!r}")
            if not 0 < asset["size"] <= MAX_DEB:
                die(f"{tag}: {name} has {asset['size']} bytes")
            path = folder / name
            with path.open("wb") as f:
                subprocess.run(
                    ["gh", "api", "-H", "Accept: application/octet-stream",
                     f"repos/{repo}/releases/assets/{asset['id']}"],
                    stdout=f, check=True,
                )  # fmt: skip
            if f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}" != digest:
                die(f"{tag}: {name} is not the file GitHub recorded ({digest or 'no digest'})")
            run("gh", "attestation", "verify", str(path), "--repo", repo,
                "--signer-workflow", f"{repo}/.github/workflows/release.yml",
                "--source-ref", f"refs/tags/{tag}")  # fmt: skip
        print(f"{tag}: {len(debs)} packages, digests and attestations verified")


# -- build ---------------------------------------------------------------------------


def stanza(deb: Path, filename: str) -> tuple[str, str, str]:
    """One paragraph of a Packages file, and the package's name and architecture."""
    control = run("dpkg-deb", "-f", str(deb)).strip("\n")
    fields = dict(re.findall(r"^(Package|Version|Architecture): (\S+)$", control, re.M))
    if deb.name != "{Package}_{Version}_{Architecture}.deb".format(**fields):
        die(f"{deb.name} does not match its control file: {fields}")
    data = deb.read_bytes()
    text = (
        f"{control}\nFilename: {filename}\nSize: {len(data)}\n"
        f"SHA256: {hashlib.sha256(data).hexdigest()}\n"
    )
    return text, fields["Package"], fields["Architecture"]


def indexes(releases: list[Path]) -> dict[str, bytes]:
    """The Packages files of these releases: path below dists/stable -> content."""
    entries = []
    for folder in releases:
        for deb in folder.glob("*.deb"):
            text, name, arch = stanza(deb, f"pool/{folder.name[1:]}/{deb.name}")
            entries.append((name, [-n for n in version_of(folder.name)], arch, text))
    entries.sort()
    files = {}
    for arch in ARCHITECTURES:
        wanted = [text for *_, a, text in entries if a in (arch, "all")]
        data = "\n".join(wanted).encode()
        path = f"{COMPONENT}/binary-{arch}/Packages"
        files[path] = data
        files[f"{path}.gz"] = gzip.compress(data, mtime=0)
    return files


def stale_indexes(releases: list[Path], keep: int) -> dict[str, bytes]:
    """What the repository listed before its newest release.

    A web cache can serve the signed list of files from before an update for some
    minutes. apt then asks for the index files of that list by their checksums. With
    those files still there it sees the older state instead of an error.
    """
    return indexes(releases[1 : keep + 1])


def by_hash(path: str, data: bytes) -> str:
    return f"{path.rpartition('/')[0]}/by-hash/SHA256/{hashlib.sha256(data).hexdigest()}"


def release_file(files: dict[str, bytes], now: dt.datetime) -> str:
    lines = [
        "Origin: SDR box",
        "Label: SDR box",
        f"Suite: {SUITE}",
        f"Codename: {SUITE}",
        f"Date: {now.strftime('%a, %d %b %Y %H:%M:%S')} +0000",
        f"Architectures: {' '.join(ARCHITECTURES)}",
        f"Components: {COMPONENT}",
        "Description: Released packages of the SDR box, for Debian 13 and Ubuntu 26.04",
        "Acquire-By-Hash: yes",
        "SHA256:",
    ]
    for path, data in sorted(files.items()):
        lines.append(f" {hashlib.sha256(data).hexdigest()} {len(data)} {path}")
    return "\n".join(lines) + "\n"


def fingerprints(listing: str) -> set[str]:
    """Fingerprints of the primary keys in `gpg --with-colons` output."""
    found, primary = set(), False
    for line in listing.splitlines():
        fields = line.split(":")
        if fields[0] in ("pub", "sec"):
            primary = True
        elif fields[0] == "fpr" and primary:
            found.add(fields[9])
            primary = False
    return found


def sign(suite: Path, private_key: str, public_key: Path) -> str:
    """InRelease and Release.gpg, checked with the key that boxes have."""
    with tempfile.TemporaryDirectory(prefix="apt-signing-") as home:
        gpg = ("gpg", "--batch", "--no-tty", "--homedir", home)
        run(*gpg, "--import", input=private_key)
        ours = fingerprints(run(*gpg, "--with-colons", "--list-secret-keys"))
        trusted = fingerprints(run(*gpg, "--with-colons", "--show-keys", str(public_key)))
        if len(ours) != 1:
            die(f"the signing key must be one key, this is {len(ours)}")
        if not ours <= trusted:
            die(f"the signing key {ours} is not the one in {public_key.name}: {trusted}")
        key = ours.pop()
        with_key = (*gpg, "--local-user", key, "--digest-algo", "SHA512")
        release = str(suite / "Release")
        run(*with_key, "--output", str(suite / "InRelease"), "--clear-sign", release)
        run(*with_key, "--output", f"{release}.gpg", "--armor", "--detach-sign", release)
        run("gpgconf", "--homedir", home, "--kill", "all")
    with tempfile.TemporaryDirectory(prefix="apt-checking-") as home:
        gpg = ("gpg", "--batch", "--no-tty", "--homedir", home)
        run(*gpg, "--import", str(public_key))
        run(*gpg, "--verify", str(suite / "InRelease"))
        run(*gpg, "--verify", f"{release}.gpg", release)
        run("gpgconf", "--homedir", home, "--kill", "all")
    return key


PAGE = """<!DOCTYPE html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>SDR box: apt repository</title>
<style>:root{{color-scheme:light dark}}body{{font:16px/1.5 system-ui;max-width:42rem;margin:2rem auto;padding:0 1rem}}
code{{overflow-wrap:anywhere}}</style>
<h1>SDR box: apt repository</h1>
<p>Signed packages for Debian 13 and Ubuntu 26.04, on PCs and Raspberry Pi. Newest: {version}.</p>
<p><a href="https://github.com/fantuznet/SDR-revival/blob/main/docs/apt-repository.md">How to use it</a></p>
<p>Fingerprint of the key: <code>{key}</code></p>
</html>
"""


def build(debs: Path, public_key: Path, out: Path, keep: int, private_key: str) -> None:
    folders = [p for p in debs.iterdir() if p.is_dir()]
    releases = sorted(folders, key=lambda p: version_of(p.name), reverse=True)
    if not releases:
        die(f"no releases in {debs}")
    current = releases[:keep]
    for folder in current:
        pool = out / "pool" / folder.name[1:]
        pool.mkdir(parents=True)
        for deb in folder.glob("*.deb"):
            shutil.copyfile(deb, pool / deb.name)
    suite = out / "dists" / SUITE
    files = indexes(current)
    written = files | {by_hash(p, d): d for p, d in files.items()}
    written |= {by_hash(p, d): d for p, d in stale_indexes(releases, keep).items()}
    for path, data in written.items():
        (suite / path).parent.mkdir(parents=True, exist_ok=True)
        (suite / path).write_bytes(data)
    now = dt.datetime.now(dt.UTC)
    (suite / "Release").write_text(release_file(files, now), encoding="utf-8")
    key = sign(suite, private_key, public_key)
    shutil.copyfile(public_key, out / KEYRING)
    shutil.copyfile(SOURCES, out / SOURCES.name)
    newest = releases[0].name[1:]
    (out / "index.html").write_text(PAGE.format(version=newest, key=key), encoding="utf-8")
    print(f"apt repository with {', '.join(p.name for p in current)}, signed by {key}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("fetch")
    one.add_argument("--repo", required=True)
    two = commands.add_parser("build")
    two.add_argument("--debs", type=Path, required=True)
    two.add_argument("--public-key", type=Path, required=True)
    for command in (one, two):
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--keep", type=int, default=KEEP)
    args = parser.parse_args()
    if args.keep < 1:
        parser.error("--keep must be 1 or more")
    if args.command == "fetch":
        fetch(args.repo, args.out, args.keep)
        return
    private_key = os.environ.pop("APT_SIGNING_KEY", "")
    if "PGP PRIVATE KEY BLOCK" not in private_key:
        die("$APT_SIGNING_KEY holds no private key (docs/apt-repository.md, The signing key)")
    build(args.debs, args.public_key, args.out, args.keep, private_key)


if __name__ == "__main__":
    main()
