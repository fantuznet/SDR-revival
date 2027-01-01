#!/usr/bin/env python3
"""Release checks and notes for the SDR box.

    release.py lint                       CHANGELOG.md is well formed (every PR)
    release.py check --tag v0.2.0         tag = v + sdrbox version, and CHANGELOG
                                          has a dated section for it (release only)
    release.py notes --tag v0.2.0 --repo owner/name [--assets DIR]
                                          print the GitHub release notes
    release.py manifest --assets DIR       print deterministic SHA256SUMS
    release.py release-manifest --tag TAG --repo OWNER/REPO --commit SHA
                        --release-json FILE
                                          print deterministic JSON inventory
    release.py verify-assets --assets DIR --release-json release.json
                                          compare local bytes with GitHub

Versions follow SemVer and tags are vX.Y.Z. CHANGELOG.md follows Keep a
Changelog: "## [Unreleased]" on top, then "## [X.Y.Z] - YYYY-MM-DD" sections,
newest first. If docs/releases/vX.Y.Z.md exists it is used as the release
notes instead of the CHANGELOG section (for a hand-written announcement).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
SEMVER = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?"
TAG_RE = re.compile(rf"v({SEMVER})")
HEADING_RE = re.compile(r"^## \[(?P<name>[^\]]+)\](?: - (?P<date>\S+))?\s*$")
DOWNLOADS_START = "<!-- sdr-box-downloads:start -->"
DOWNLOADS_END = "<!-- sdr-box-downloads:end -->"
RELEASE_MANIFEST = "RELEASE-MANIFEST.json"
CHECKSUM_MANIFEST = "SHA256SUMS"
MANIFEST_METADATA = {RELEASE_MANIFEST, CHECKSUM_MANIFEST}
UNFINISHED = "starter"  # GitHub's state of a file whose upload broke off

ASSET_LABELS = [
    (
        re.compile(r"^sdr-box_.*\.deb$"),
        "Meta package: installs sdrbox, sdrdsp and the system setup",
    ),
    (re.compile(r"^sdrbox_.*\.deb$"), "sdrbox controller and dashboard (Debian package)"),
    (re.compile(r"^sdrdsp_.*\.deb$"), "sdrdsp GNU Radio tools (Debian package)"),
    (
        re.compile(r"^sdrdsp-vulkan_.*_amd64\.deb$"),
        "Optional GPU accelerator for sdrdsp, Intel/AMD 64-bit PCs (Vulkan; docs/gpu.md)",
    ),
    (
        re.compile(r"^sdrdsp-vulkan_.*_arm64\.deb$"),
        "Optional GPU accelerator for sdrdsp, 64-bit ARM such as the Pi 4 (Vulkan; docs/gpu.md)",
    ),
    (
        re.compile(r"^sdrbox-windows-x64-.*-setup\.exe$"),
        "Setup program for Windows 10 and 11, x64 (docs/windows.md)",
    ),
    (
        re.compile(r"^sdrbox-windows-x64-.*-setup\.exe\.sha256$"),
        "SHA-256 for the Windows setup program",
    ),
    (
        re.compile(r"^sdrbox-windows-x64-.*\.zip$"),
        "The same for Windows x64 without installing: unzip and run",
    ),
    (re.compile(r"^sdrbox-windows-x64-.*\.zip\.sha256$"), "SHA-256 for the Windows x64 zip"),
    (re.compile(r"\.whl$"), "sdrbox wheel, for pip"),
    (re.compile(r"\.tar\.gz$"), "sdrbox source distribution"),
    (
        re.compile(r"^sdr-box-.*\.spdx\.json$"),
        "SPDX JSON software bill of materials for the tagged source tree",
    ),
    (
        re.compile(rf"^{re.escape(RELEASE_MANIFEST)}$"),
        "Machine-readable release inventory: tag, commit, sizes and SHA-256 digests",
    ),
    (
        re.compile(r"-live-debian-.*-amd64\.iso$"),
        "Live USB image, Debian 13, Intel/AMD 64-bit PCs: try, keep changes, install (image/README.md)",
    ),
    (
        re.compile(r"-live-ubuntu-.*-amd64\.iso$"),
        "Live USB image, Ubuntu 26.04, Intel/AMD 64-bit PCs: try, keep changes, install (image/README.md)",
    ),
    (
        re.compile(r"-live-debian-.*-arm64\.iso$"),
        "Live USB image, Debian 13, 64-bit ARM UEFI PCs (image/README.md)",
    ),
    (
        re.compile(r"-live-ubuntu-.*-arm64\.iso$"),
        "Live USB image, Ubuntu 26.04, 64-bit ARM UEFI PCs (image/README.md)",
    ),
    (re.compile(r"\.iso$"), "USB installer image"),
    (
        re.compile(r"-pi-raspios-.*\.img\.xz$"),
        "Raspberry Pi 3 / 4 SD-card image, Raspberry Pi OS Lite 64-bit (docs/raspberry-pi.md)",
    ),
    (
        re.compile(r"-pi-ubuntu-.*\.img\.xz$"),
        "Raspberry Pi 3 / 4 SD-card image, Ubuntu Server 26.04 (docs/raspberry-pi.md)",
    ),
    (re.compile(r"\.img\.xz\.sha256$"), "SHA-256 for the matching SD-card image"),
    (re.compile(r"\.iso\.sha256$"), "SHA-256 for the matching live USB image"),
]


class ReleaseError(Exception):
    pass


@dataclass
class Section:
    name: str  # "Unreleased" or a version
    date: str | None
    body: str
    line: int


def parse_changelog(text: str) -> list[Section]:
    sections: list[Section] = []
    current: dict | None = None
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            if current:
                sections.append(Section(**current))
            m = HEADING_RE.match(line)
            if not m:
                raise ReleaseError(f"CHANGELOG.md:{n}: heading must be '## [X.Y.Z] - YYYY-MM-DD'")
            current = {"name": m["name"], "date": m["date"], "body": "", "line": n}
        elif current is not None:
            if re.match(r"^\[[^\]]+\]: ", line):  # link reference definitions end the sections
                sections.append(Section(**current))
                current = None
                continue
            current["body"] += line + "\n"
    if current:
        sections.append(Section(**current))
    for s in sections:
        s.body = s.body.strip("\n")
    return sections


def _key(version: str) -> tuple:
    core = version.split("-", 1)[0]
    return (*(int(p) for p in core.split(".")), "-" not in version)


def lint(text: str) -> list[Section]:
    sections = parse_changelog(text)
    if not sections or sections[0].name != "Unreleased":
        raise ReleaseError("CHANGELOG.md: the first section must be '## [Unreleased]'")
    versions = sections[1:]
    for s in versions:
        if not re.fullmatch(SEMVER, s.name):
            raise ReleaseError(f"CHANGELOG.md:{s.line}: {s.name!r} is not a SemVer version")
        if s.date is None:
            raise ReleaseError(f"CHANGELOG.md:{s.line}: [{s.name}] needs a date (YYYY-MM-DD)")
        try:
            dt.date.fromisoformat(s.date)
        except ValueError:
            raise ReleaseError(f"CHANGELOG.md:{s.line}: bad date {s.date!r}") from None
        if not s.body.strip():
            raise ReleaseError(f"CHANGELOG.md:{s.line}: [{s.name}] is empty")
    names = [s.name for s in versions]
    if len(set(names)) != len(names):
        raise ReleaseError("CHANGELOG.md: a version appears twice")
    if names != sorted(names, key=_key, reverse=True):
        raise ReleaseError("CHANGELOG.md: versions must be listed newest first")
    return sections


def project_version(pyproject: Path) -> str:
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"))
    if not m:
        raise ReleaseError(f"{pyproject}: no version")
    return m[1]


def check(tag: str, root: Path = ROOT) -> Section:
    m = TAG_RE.fullmatch(tag)
    if not m:
        raise ReleaseError(f"tag {tag!r} is not v<SemVer>, e.g. v0.2.0")
    version = m[1]
    pyver = project_version(root / "sdrbox" / "pyproject.toml")
    if pyver != version:
        raise ReleaseError(f"tag {tag} does not match sdrbox/pyproject.toml version {pyver}")
    if (root / "VERSION").read_text(encoding="utf-8").strip() != version:
        raise ReleaseError(f"tag {tag} does not match VERSION")
    for path in ("sdrbox/src/sdrbox/__init__.py", "sdrdsp/__init__.py"):
        text = (root / path).read_text(encoding="utf-8")
        if re.findall(r'(?m)^__version__\s*=\s*"([^"]+)"', text) != [version]:
            raise ReleaseError(f"tag {tag} does not match {path}")
    sections = lint((root / "CHANGELOG.md").read_text(encoding="utf-8"))
    for s in sections:
        if s.name == version:
            return s
    raise ReleaseError(
        f"CHANGELOG.md has no '## [{version}] - YYYY-MM-DD' section: "
        "rename [Unreleased] to it before tagging"
    )


def previous_version(sections: list[Section], version: str) -> str | None:
    names = [s.name for s in sections if s.name != "Unreleased"]
    older = [n for n in names if _key(n) < _key(version)]
    return max(older, key=_key) if older else None


def tag_exists(tag: str, root: Path) -> bool:
    """True when the tag is in the checkout (release.yml fetches full history)."""
    import subprocess

    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return r.returncode == 0


def asset_files(directory: Path, *, include_manifest: bool = True) -> list[Path]:
    """Return regular release files in deterministic bytewise-name order."""
    if not directory.is_dir():
        raise ReleaseError(f"asset directory does not exist: {directory}")
    files = []
    for path in directory.iterdir():
        if path.name == CHECKSUM_MANIFEST and not include_manifest:
            continue
        if path.is_symlink() or not path.is_file():
            raise ReleaseError(f"release asset is not a regular file: {path}")
        if "\n" in path.name or "\r" in path.name:
            raise ReleaseError(f"release asset has a newline in its name: {path.name!r}")
        files.append(path)
    return sorted(files, key=lambda path: path.name.encode())


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest(directory: Path) -> str:
    """Return SHA256SUMS covering every asset except the manifest itself."""
    files = asset_files(directory, include_manifest=False)
    if not files:
        raise ReleaseError(f"no release assets in {directory}")
    return "".join(f"{file_sha256(path)}  {path.name}\n" for path in files)


def release_manifest(tag: str, repo: str, commit: str, release_data: dict) -> str:
    """Return a deterministic JSON inventory of release payload assets.

    Metadata files are excluded to avoid a digest cycle. ``SHA256SUMS`` covers
    the JSON document after it is uploaded, so the two formats form one
    verifiable release inventory without either file hashing itself.
    """
    if not TAG_RE.fullmatch(tag):
        raise ReleaseError(f"tag {tag!r} is not v<SemVer>")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ReleaseError(f"repository {repo!r} is not owner/name")
    if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", commit):
        raise ReleaseError("commit must be a full hexadecimal object ID")
    if release_data.get("tag_name") != tag:
        raise ReleaseError("GitHub release JSON refers to a different tag")

    raw_assets = release_data.get("assets")
    if not isinstance(raw_assets, list):
        raise ReleaseError("GitHub release JSON has no assets list")
    assets: list[dict[str, int | str]] = []
    names: set[str] = set()
    for item in raw_assets:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ReleaseError("GitHub release JSON has an invalid asset")
        name = item["name"]
        if name in names:
            raise ReleaseError(f"GitHub release contains duplicate asset {name!r}")
        names.add(name)
        if name in MANIFEST_METADATA:
            continue
        if "\n" in name or "\r" in name:
            raise ReleaseError(f"release asset has a newline in its name: {name!r}")
        if item.get("state") != "uploaded":
            raise ReleaseError(f"GitHub asset {name!r} is not fully uploaded")
        size = item.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ReleaseError(f"GitHub asset {name!r} has an invalid size")
        digest = str(item.get("digest", ""))
        if not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
            raise ReleaseError(f"GitHub asset {name!r} has no SHA-256 digest")
        assets.append(
            {
                "name": name,
                "sha256": digest.split(":", 1)[1].lower(),
                "size": size,
            }
        )
    if not assets:
        raise ReleaseError("GitHub release has no payload assets")
    assets.sort(key=lambda item: str(item["name"]).encode())
    document = {
        "assets": assets,
        "commit": commit.lower(),
        "repository": repo,
        "schema_version": 1,
        "tag": tag,
    }
    return json.dumps(document, ensure_ascii=True, indent=2, sort_keys=True) + "\n"


def verify_release_assets(
    directory: Path,
    release_data: dict,
    *,
    allow_missing: bool = False,
    allow_extra: bool = False,
) -> list[str]:
    """Compare local files with the digests GitHub computed after upload.

    Missing files may be returned to an attachment workflow, but an asset that
    already exists must match. This makes retries idempotent without replacing
    bytes on a published release. What a broken upload left counts as missing
    there: ``upload_to_draft`` in release-lookup.sh deletes it first.
    """
    local = {path.name: path for path in asset_files(directory)}
    raw_assets = release_data.get("assets")
    if not isinstance(raw_assets, list):
        raise ReleaseError("GitHub release JSON has no assets list")
    remote: dict[str, dict] = {}
    for item in raw_assets:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ReleaseError("GitHub release JSON has an invalid asset")
        name = item["name"]
        if name in remote:
            raise ReleaseError(f"GitHub release contains duplicate asset {name!r}")
        remote[name] = item
    extra = sorted(set(remote) - set(local))
    if allow_missing:
        remote = {name: item for name, item in remote.items() if item.get("state") != UNFINISHED}
    missing = sorted(set(local) - set(remote))
    if missing and not allow_missing:
        raise ReleaseError(f"GitHub release is missing: {', '.join(missing)}")
    if extra and not allow_extra:
        raise ReleaseError(f"GitHub release has unexpected assets: {', '.join(extra)}")
    for name in sorted(set(local) & set(remote)):
        path, item = local[name], remote[name]
        if item.get("state") != "uploaded":
            raise ReleaseError(f"GitHub asset {name!r} is not fully uploaded")
        if item.get("size") != path.stat().st_size:
            raise ReleaseError(f"GitHub asset {name!r} has a different size")
        want = f"sha256:{file_sha256(path)}"
        if str(item.get("digest", "")).lower() != want:
            raise ReleaseError(f"GitHub asset {name!r} has a different SHA-256 digest")
    return missing


def verify_release_layout(tag: str, release_data: dict, *, allow_missing_manifest: bool = False):
    """Require the complete cross-platform asset matrix for one version."""
    match = TAG_RE.fullmatch(tag)
    if not match:
        raise ReleaseError(f"tag {tag!r} is not v<SemVer>")
    version = re.escape(match[1])
    patterns = {
        "commit log": r"^COMMIT-LOG\.txt$",
        "meta package": rf"^sdr-box_{version}_all\.deb$",
        "sdrbox deb": rf"^sdrbox_{version}_all\.deb$",
        "sdrdsp deb": rf"^sdrdsp_{version}_all\.deb$",
        "sdrbox wheel": rf"^sdrbox-{version}-py3-none-any\.whl$",
        "sdrbox source": rf"^sdrbox-{version}\.tar\.gz$",
        "SPDX SBOM": rf"^sdr-box-{version}\.spdx\.json$",
        "Vulkan amd64": rf"^sdrdsp-vulkan_{version}_amd64\.deb$",
        "Vulkan arm64": rf"^sdrdsp-vulkan_{version}_arm64\.deb$",
        "Windows setup": rf"^sdrbox-windows-x64-{version}-setup\.exe$",
        "Windows setup checksum": rf"^sdrbox-windows-x64-{version}-setup\.exe\.sha256$",
        "Windows zip": rf"^sdrbox-windows-x64-{version}\.zip$",
        "Windows checksum": rf"^sdrbox-windows-x64-{version}\.zip\.sha256$",
        "Pi Raspberry Pi OS": rf"^sdr-box-{version}-pi-raspios-.+-arm64\.img\.xz$",
        "Pi Raspberry Pi OS checksum": (
            rf"^sdr-box-{version}-pi-raspios-.+-arm64\.img\.xz\.sha256$"
        ),
        "Pi Ubuntu": rf"^sdr-box-{version}-pi-ubuntu-.+-arm64\.img\.xz$",
        "Pi Ubuntu checksum": rf"^sdr-box-{version}-pi-ubuntu-.+-arm64\.img\.xz\.sha256$",
    }
    for distro in ("debian", "ubuntu"):
        for arch in ("amd64", "arm64"):
            label = f"live {distro} {arch}"
            stem = rf"^sdr-box-{version}-live-{distro}-.+-{arch}\.iso"
            patterns[label] = stem + "$"
            patterns[f"{label} checksum"] = stem + r"\.sha256$"
    if not allow_missing_manifest:
        patterns["machine-readable release manifest"] = rf"^{re.escape(RELEASE_MANIFEST)}$"
        patterns["unified checksum manifest"] = rf"^{re.escape(CHECKSUM_MANIFEST)}$"

    raw_assets = release_data.get("assets")
    if not isinstance(raw_assets, list):
        raise ReleaseError("GitHub release JSON has no assets list")
    names = []
    for item in raw_assets:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ReleaseError("GitHub release JSON has an invalid asset")
        name = item["name"]
        if name in names:
            raise ReleaseError(f"GitHub release contains duplicate asset {name!r}")
        if allow_missing_manifest and name in MANIFEST_METADATA and item.get("state") == UNFINISHED:
            continue  # the job that asks writes it anew
        if item.get("state") != "uploaded" or not isinstance(item.get("size"), int):
            raise ReleaseError(f"GitHub asset {name!r} is not fully uploaded")
        if not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", str(item.get("digest", ""))):
            raise ReleaseError(f"GitHub asset {name!r} has no SHA-256 digest")
        names.append(name)

    claimed: set[str] = set()
    for label, pattern in patterns.items():
        found = [name for name in names if re.fullmatch(pattern, name)]
        if len(found) != 1:
            raise ReleaseError(f"release needs exactly one {label}; found {len(found)}")
        claimed.add(found[0])
    allowed_unclaimed = MANIFEST_METADATA if allow_missing_manifest else set()
    unexpected = sorted(set(names) - claimed - allowed_unclaimed)
    if unexpected:
        raise ReleaseError(f"GitHub release has unexpected assets: {', '.join(unexpected)}")


def remote_manifest(release_data: dict) -> str:
    """Build SHA256SUMS from GitHub-computed digests, excluding itself."""
    raw_assets = release_data.get("assets")
    if not isinstance(raw_assets, list):
        raise ReleaseError("GitHub release JSON has no assets list")
    rows = []
    for item in raw_assets:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str):
            raise ReleaseError("GitHub release JSON has an invalid asset")
        if name == CHECKSUM_MANIFEST:
            continue
        digest = str(item.get("digest", ""))
        if not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
            raise ReleaseError(f"GitHub asset {name!r} has no SHA-256 digest")
        if "\n" in name or "\r" in name:
            raise ReleaseError(f"release asset has a newline in its name: {name!r}")
        rows.append((name, digest.split(":", 1)[1].lower()))
    if not rows:
        raise ReleaseError("GitHub release has no assets")
    rows.sort(key=lambda row: row[0].encode())
    return "".join(f"{digest}  {name}\n" for name, digest in rows)


def label_for(name: str) -> str:
    for pattern, label in ASSET_LABELS:
        if pattern.search(name):
            return label
    return ""


def downloads_block(repo: str, tag: str, assets: list[str]) -> str:
    base = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}"

    def link(name: str) -> str:
        return f"[`{name}`]({base}/{quote(name, safe='')})"

    def order(name: str) -> tuple[int, str]:
        hits = [i for i, (pattern, _) in enumerate(ASSET_LABELS) if pattern.search(name)]
        return (hits[0] if hits else len(ASSET_LABELS), name)

    # Packages first, in the order of ASSET_LABELS, then anything else.
    files = sorted((a for a in assets if a not in {CHECKSUM_MANIFEST, "COMMIT-LOG.txt"}), key=order)
    rows = [DOWNLOADS_START, "## Downloads", ""]
    if files:
        rows += ["| File | What it is |", "| --- | --- |"]
        rows += [f"| {link(a)} | {label_for(a)} |" for a in files]
        rows.append("")
    rows += [
        f"Verify packages, metadata and the commit log against {link(CHECKSUM_MANIFEST)} with "
        f"`sha256sum --check --ignore-missing {CHECKSUM_MANIFEST}`.",
        "For each disk image, download its matching `.sha256` file and run "
        "`sha256sum --check IMAGE.sha256` in the same directory, replacing IMAGE with the full filename.",
        f"{link('COMMIT-LOG.txt')} lists every commit in this release. Install the packages with",
        "`sudo apt install ./sdr-box_*.deb ./sdrbox_*.deb ./sdrdsp_*.deb`, plus",
        "`./sdrdsp-vulkan_*_$(dpkg --print-architecture).deb` for a GPU; see",
        f"[docs/releasing.md](https://github.com/{repo}/blob/{quote(tag, safe='')}/docs/releasing.md).",
        DOWNLOADS_END,
    ]
    return "\n".join(rows)


def unwrap(md: str) -> str:
    """Join hard-wrapped lines of paragraphs and list items.

    GitHub shows every newline in a release body as a line break, so text
    wrapped at 80 columns in CHANGELOG.md would come out ragged. Headings,
    tables, code blocks, HTML comments and blank lines are left alone.
    """
    out: list[str] = []
    fence = False
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            out.append(line)
            continue
        if s.startswith(">") and out and out[-1].lstrip().startswith(">") and s[1:].strip():
            prev = out[-1].rstrip()
            # The mark of a callout, "> [!NOTE]", has to stay alone on its line.
            callout = re.fullmatch(r">\s*\[![A-Z]+\]", prev.strip())
            if prev.strip() != ">" and not callout and not fence:
                out[-1] = prev + " " + s[1:].strip()
                continue
        joinable = (
            not fence
            and out
            and s
            and not re.match(r"([-*+]|\d+\.)\s|#|\||<!--|```|>", s)
            and out[-1].strip()
            and not re.match(r"#|\||<!--|```|>", out[-1].strip())
            and not out[-1].endswith("  ")
        )
        if joinable:
            out[-1] = out[-1].rstrip() + " " + s
        else:
            out.append(line)
    return "\n".join(out)


def notes(tag: str, repo: str, assets: list[str], root: Path = ROOT) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ReleaseError(f"repository {repo!r} is not owner/name")
    section = check(tag, root)
    version = section.name
    sections = parse_changelog((root / "CHANGELOG.md").read_text(encoding="utf-8"))
    curated = root / "docs" / "releases" / f"{tag}.md"
    if curated.is_file():
        body = curated.read_text(encoding="utf-8").strip()
        title, intro, rest = "", "", body
    else:
        title = f"# SDR box {version}"
        # Text before the first "###" is the introduction; the rest moves up one level.
        parts = re.split(r"(?m)^(?=### )", section.body, maxsplit=1)
        intro = parts[0].strip()
        rest = re.sub(r"(?m)^### ", "## ", parts[1]).strip() if len(parts) > 1 else ""
    prev = previous_version(sections, version)
    # A CHANGELOG version that was never tagged (0.1.0) has nothing to compare with.
    if prev and tag_exists(f"v{prev}", root):
        compare = f"[Changes since v{prev}](https://github.com/{repo}/compare/v{prev}...{tag})"
    else:
        compare = f"[All commits](https://github.com/{repo}/commits/{tag})"
    block = downloads_block(repo, tag, assets)
    if curated.is_file():
        return unwrap(f"{rest}\n\n{block}\n\n{compare}") + "\n"
    out = [title, ""]
    if intro:
        out += [intro, ""]
    out += [block, ""]
    if rest:
        out += [rest, ""]
    out.append(compare)
    return unwrap("\n".join(out)) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lint", help="check CHANGELOG.md structure")
    c = sub.add_parser("check", help="check a release tag against versions and CHANGELOG")
    c.add_argument("--tag", required=True)
    n = sub.add_parser("notes", help="print release notes for a tag")
    n.add_argument("--tag", required=True)
    n.add_argument("--repo", required=True, help="owner/name")
    n.add_argument("--assets", type=Path, help="directory of release files")
    m = sub.add_parser("manifest", help="write SHA256SUMS for a release directory")
    m.add_argument("--assets", type=Path, required=True)
    v = sub.add_parser("verify-assets", help="compare local assets with GitHub REST JSON")
    v.add_argument("--assets", type=Path, required=True)
    v.add_argument("--release-json", type=Path, required=True)
    v.add_argument("--allow-missing", action="store_true")
    v.add_argument("--allow-extra", action="store_true")
    v.add_argument("--missing-out", type=Path)
    layout = sub.add_parser("verify-layout", help="require the complete release asset matrix")
    layout.add_argument("--tag", required=True)
    layout.add_argument("--release-json", type=Path, required=True)
    layout.add_argument("--allow-missing-manifest", action="store_true")
    remote = sub.add_parser("remote-manifest", help="build SHA256SUMS from GitHub digests")
    remote.add_argument("--release-json", type=Path, required=True)
    inventory = sub.add_parser(
        "release-manifest", help="build deterministic JSON inventory from GitHub digests"
    )
    inventory.add_argument("--tag", required=True)
    inventory.add_argument("--repo", required=True, help="owner/name")
    inventory.add_argument("--commit", required=True, help="full tagged commit object ID")
    inventory.add_argument("--release-json", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "lint":
            secs = lint((args.root / "CHANGELOG.md").read_text(encoding="utf-8"))
            print(f"CHANGELOG.md OK: {len(secs) - 1} released version(s) and [Unreleased]")
        elif args.cmd == "check":
            s = check(args.tag, args.root)
            print(f"{args.tag}: sdrbox version and CHANGELOG [{s.name}] - {s.date} agree")
        elif args.cmd == "notes":
            assets = (
                sorted(p.name for p in args.assets.iterdir() if p.is_file()) if args.assets else []
            )
            sys.stdout.write(notes(args.tag, args.repo, assets, args.root))
        elif args.cmd == "manifest":
            sys.stdout.write(manifest(args.assets))
        elif args.cmd == "verify-assets":
            data = json.loads(args.release_json.read_text(encoding="utf-8"))
            missing = verify_release_assets(
                args.assets,
                data,
                allow_missing=args.allow_missing,
                allow_extra=args.allow_extra,
            )
            if args.missing_out:
                args.missing_out.write_text(
                    "".join(f"{name}\n" for name in missing), encoding="utf-8"
                )
            print(
                f"GitHub release assets match {len(asset_files(args.assets)) - len(missing)} "
                f"local file(s); {len(missing)} missing"
            )
        elif args.cmd == "verify-layout":
            data = json.loads(args.release_json.read_text(encoding="utf-8"))
            verify_release_layout(
                args.tag, data, allow_missing_manifest=args.allow_missing_manifest
            )
            print(f"{args.tag}: complete release asset matrix")
        elif args.cmd == "release-manifest":
            data = json.loads(args.release_json.read_text(encoding="utf-8"))
            sys.stdout.write(release_manifest(args.tag, args.repo, args.commit, data))
        else:
            data = json.loads(args.release_json.read_text(encoding="utf-8"))
            sys.stdout.write(remote_manifest(data))
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
