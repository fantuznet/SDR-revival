"""Tests for scripts/ci/release.py (stdlib unittest; pytest collects them too).

python3 -m unittest discover -s tests/release -v
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("release_tool", ROOT / "scripts/ci/release.py")
release = importlib.util.module_from_spec(_spec)
sys.modules["release_tool"] = release
_spec.loader.exec_module(release)

CHANGELOG = textwrap.dedent(
    """\
    # Changelog

    ## [Unreleased]

    ### Added

    - Something new.

    ## [0.2.0] - 2027-01-10

    The second release.

    ### Added

    - Releases.

    ### Fixed

    - A bug.

    ## [0.1.0] - 2026-12-12

    ### Added

    - First version.
    """
)


class Repo:
    """A throwaway tree with CHANGELOG.md and sdrbox/pyproject.toml."""

    def __init__(self, version="0.2.0", changelog=CHANGELOG):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "sdrbox").mkdir()
        (self.root / "sdrbox/pyproject.toml").write_text(
            f'[project]\nname = "sdrbox"\nversion = "{version}"\n'
        )
        (self.root / "VERSION").write_text(version + "\n")
        for path in ("sdrbox/src/sdrbox/__init__.py", "sdrdsp/__init__.py"):
            package = self.root / path
            package.parent.mkdir(parents=True)
            package.write_text(f'__version__ = "{version}"\n')
        (self.root / "CHANGELOG.md").write_text(changelog)

    def tag(self, name):
        """Make the tree a git repository with this tag (for compare links)."""
        env = {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
        }
        for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"], ["tag", name]):
            subprocess.run(["git", "-C", str(self.root), *cmd], check=True, env=env)

    def close(self):
        self._tmp.cleanup()


class CheckTag(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)

    def test_matching_tag_passes(self):
        section = release.check("v0.2.0", self.repo.root)
        self.assertEqual((section.name, section.date), ("0.2.0", "2027-01-10"))

    def test_tag_must_match_pyproject(self):
        with self.assertRaisesRegex(release.ReleaseError, "does not match"):
            release.check("v0.1.0", self.repo.root)

    def test_tag_must_match_the_checkout_and_both_programs(self):
        for path in ("VERSION", "sdrbox/src/sdrbox/__init__.py", "sdrdsp/__init__.py"):
            p = self.repo.root / path
            before = p.read_text()
            with self.subTest(path=path), self.assertRaisesRegex(release.ReleaseError, path):
                p.write_text(before.replace("0.2.0", "0.1.9"))
                release.check("v0.2.0", self.repo.root)
            p.write_text(before)

    def test_tag_format(self):
        for bad in ("0.2.0", "v0.2", "release-0.2.0", "v01.2.0"):
            with self.subTest(bad), self.assertRaisesRegex(release.ReleaseError, "not v<SemVer>"):
                release.check(bad, self.repo.root)

    def test_changelog_needs_a_section(self):
        repo = Repo(version="0.3.0")
        self.addCleanup(repo.close)
        with self.assertRaisesRegex(release.ReleaseError, r"no '## \[0.3.0\]"):
            release.check("v0.3.0", repo.root)

    def test_main_exit_codes(self):
        root = str(self.repo.root)
        self.assertEqual(release.main(["--root", root, "check", "--tag", "v0.2.0"]), 0)
        self.assertEqual(release.main(["--root", root, "check", "--tag", "v9.9.9"]), 1)


class Lint(unittest.TestCase):
    def test_repository_changelog_is_valid(self):
        release.lint((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))

    def test_unreleased_first(self):
        with self.assertRaisesRegex(release.ReleaseError, "Unreleased"):
            release.lint("# C\n\n## [0.1.0] - 2026-01-01\n\n- x\n")

    def test_needs_date(self):
        with self.assertRaisesRegex(release.ReleaseError, "needs a date"):
            release.lint("## [Unreleased]\n\n## [0.1.0]\n\n- x\n")

    def test_bad_date(self):
        with self.assertRaisesRegex(release.ReleaseError, "bad date"):
            release.lint("## [Unreleased]\n\n## [0.1.0] - 2026-13-01\n\n- x\n")

    def test_newest_first(self):
        text = (
            "## [Unreleased]\n\n## [0.1.0] - 2026-01-01\n\n- a\n\n## [0.10.0] - 2026-02-01\n\n- b\n"
        )
        with self.assertRaisesRegex(release.ReleaseError, "newest first"):
            release.lint(text)

    def test_empty_section(self):
        with self.assertRaisesRegex(release.ReleaseError, "empty"):
            release.lint("## [Unreleased]\n\n## [0.1.0] - 2026-01-01\n")

    def test_malformed_heading(self):
        with self.assertRaisesRegex(release.ReleaseError, "heading"):
            release.lint("## Unreleased\n")


class Notes(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)
        self.assets = [
            "sdr-box_0.2.0_all.deb",
            "sdrbox-0.2.0.tar.gz",
            "SHA256SUMS",
            "COMMIT-LOG.txt",
        ]

    def test_notes_from_changelog(self):
        with mock.patch.object(release, "tag_exists", return_value=True):
            text = release.notes("v0.2.0", "owner/sdr", self.assets, self.repo.root)
        self.assertTrue(text.startswith("# SDR box 0.2.0\n\nThe second release.\n"))
        self.assertIn("## Added\n\n- Releases.", text)
        self.assertIn("## Fixed\n\n- A bug.", text)
        self.assertNotIn("Something new", text)  # Unreleased stays out
        self.assertNotIn("First version", text)  # older versions stay out
        self.assertIn("https://github.com/owner/sdr/compare/v0.1.0...v0.2.0", text)
        base = "https://github.com/owner/sdr/releases/download/v0.2.0/"
        for asset in self.assets:
            self.assertEqual(text.count(f"]({base}{asset})"), 1, asset)
        self.assertEqual(text.count(release.DOWNLOADS_START), 1)
        # Downloads come right after the introduction, before the sections.
        self.assertLess(text.index("## Downloads"), text.index("## Added"))

    def test_first_release_links_all_commits(self):
        repo = Repo(version="0.1.0")
        self.addCleanup(repo.close)
        text = release.notes("v0.1.0", "owner/sdr", [], repo.root)
        self.assertIn("https://github.com/owner/sdr/commits/v0.1.0", text)

    def test_untagged_previous_version_links_all_commits(self):
        with mock.patch.object(release, "tag_exists", return_value=False):
            text = release.notes("v0.2.0", "owner/sdr", [], self.repo.root)
        self.assertNotIn("/compare/", text)
        self.assertIn("https://github.com/owner/sdr/commits/v0.2.0", text)

    @unittest.skipUnless(shutil.which("git"), "git is not installed in this container")
    def test_tag_exists_reads_the_checkout(self):
        self.assertFalse(release.tag_exists("v0.1.0", self.repo.root))
        self.repo.tag("v0.1.0")
        self.assertTrue(release.tag_exists("v0.1.0", self.repo.root))
        self.assertFalse(release.tag_exists("v0.0.9", self.repo.root))

    def test_unwrap_joins_wrapped_text_only(self):
        md = (
            "A wrapped\nparagraph.\n\n- item one\n  continues\n- item two\n\n"
            "| a | b |\n| --- | --- |\n\n```sh\nline 1\nline 2\n```\n\n"
            "> quote\n> goes on\n\n> [!NOTE]\n> first\n> second\n\n## Heading\nText"
        )
        out = release.unwrap(md)
        self.assertIn("A wrapped paragraph.", out)
        self.assertIn("- item one continues\n- item two", out)
        self.assertIn("| a | b |\n| --- | --- |", out)
        self.assertIn("line 1\nline 2", out)
        self.assertIn("> quote goes on", out)
        self.assertIn("> [!NOTE]\n> first second", out)
        self.assertIn("## Heading\nText", out)

    def test_curated_notes_win(self):
        (self.repo.root / "docs/releases").mkdir(parents=True)
        (self.repo.root / "docs/releases/v0.2.0.md").write_text(
            "# SDR box 0.2.0\n\nHand written.\n"
        )
        text = release.notes("v0.2.0", "owner/sdr", self.assets, self.repo.root)
        self.assertTrue(text.startswith("# SDR box 0.2.0\n\nHand written."))
        self.assertIn("## Downloads", text)

    def test_repository_name_checked(self):
        with self.assertRaisesRegex(release.ReleaseError, "owner/name"):
            release.notes("v0.2.0", "not a repo", [], self.repo.root)


class ReleaseAssets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.assets = Path(self.tmp.name)
        (self.assets / "b.bin").write_bytes(b"two")
        (self.assets / "a.bin").write_bytes(b"one")

    def remote(self, names=("a.bin", "b.bin")):
        return {
            "assets": [
                {
                    "name": name,
                    "size": (self.assets / name).stat().st_size,
                    "digest": f"sha256:{release.file_sha256(self.assets / name)}",
                    "state": "uploaded",
                }
                for name in names
            ]
        }

    def test_manifest_is_sorted_and_does_not_hash_itself(self):
        (self.assets / "SHA256SUMS").write_text("old\n", encoding="utf-8")
        text = release.manifest(self.assets)
        self.assertEqual([line.split("  ")[1] for line in text.splitlines()], ["a.bin", "b.bin"])
        self.assertNotIn("SHA256SUMS", text)

    def test_exact_remote_assets_pass(self):
        self.assertEqual(release.verify_release_assets(self.assets, self.remote()), [])

    def test_existing_asset_must_never_change(self):
        data = self.remote()
        data["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(release.ReleaseError, "different SHA-256"):
            release.verify_release_assets(self.assets, data)

    def test_attach_mode_returns_missing_but_checks_existing(self):
        data = self.remote(("a.bin",))
        self.assertEqual(
            release.verify_release_assets(self.assets, data, allow_missing=True, allow_extra=True),
            ["b.bin"],
        )
        data["assets"].append(
            {
                "name": "other.bin",
                "size": 1,
                "digest": "sha256:" + "0" * 64,
                "state": "uploaded",
            }
        )
        self.assertEqual(
            release.verify_release_assets(self.assets, data, allow_missing=True, allow_extra=True),
            ["b.bin"],
        )

    def test_a_half_uploaded_file_is_missing_only_for_who_uploads_it(self):
        """GitHub keeps what a broken upload left, in the state "starter" and without a digest.
        The job that attaches the file uploads it again. Nobody else may take it for a file."""
        data = self.remote()
        data["assets"][1] |= {"state": "starter", "size": 0, "digest": None}
        self.assertEqual(
            release.verify_release_assets(self.assets, data, allow_missing=True), ["b.bin"]
        )
        with self.assertRaisesRegex(release.ReleaseError, "'b.bin' is not fully uploaded"):
            release.verify_release_assets(self.assets, data)
        data["assets"][1]["state"] = "something new"
        with self.assertRaisesRegex(release.ReleaseError, "not fully uploaded"):
            release.verify_release_assets(self.assets, data, allow_missing=True)

    def test_a_half_uploaded_manifest_does_not_stop_the_job_that_writes_it(self):
        for name in (release.RELEASE_MANIFEST, release.CHECKSUM_MANIFEST):
            data = self.complete_release()
            half = next(item for item in data["assets"] if item["name"] == name)
            half |= {"state": "starter", "size": 0, "digest": None}
            release.verify_release_layout("v0.2.0", data, allow_missing_manifest=True)
            with self.assertRaisesRegex(release.ReleaseError, "not fully uploaded"):
                release.verify_release_layout("v0.2.0", data)
        data = self.complete_release()
        data["assets"][0] |= {"state": "starter", "size": 0, "digest": None}
        with self.assertRaisesRegex(release.ReleaseError, "not fully uploaded"):
            release.verify_release_layout("v0.2.0", data, allow_missing_manifest=True)

    def test_strict_mode_rejects_missing_or_extra(self):
        with self.assertRaisesRegex(release.ReleaseError, "missing"):
            release.verify_release_assets(self.assets, self.remote(("a.bin",)))
        data = self.remote()
        data["assets"].append(
            {
                "name": "other.bin",
                "size": 1,
                "digest": "sha256:" + "0" * 64,
                "state": "uploaded",
            }
        )
        with self.assertRaisesRegex(release.ReleaseError, "unexpected"):
            release.verify_release_assets(self.assets, data)

    @staticmethod
    def complete_release(include_manifest=True):
        version = "0.2.0"
        names = [
            "COMMIT-LOG.txt",
            f"sdr-box_{version}_all.deb",
            f"sdrbox_{version}_all.deb",
            f"sdrdsp_{version}_all.deb",
            f"sdrbox-{version}-py3-none-any.whl",
            f"sdrbox-{version}.tar.gz",
            f"sdr-box-{version}.spdx.json",
            f"sdrdsp-vulkan_{version}_amd64.deb",
            f"sdrdsp-vulkan_{version}_arm64.deb",
            f"sdrbox-windows-x64-{version}-setup.exe",
            f"sdrbox-windows-x64-{version}-setup.exe.sha256",
            f"sdrbox-windows-x64-{version}.zip",
            f"sdrbox-windows-x64-{version}.zip.sha256",
            f"sdr-box-{version}-pi-raspios-2026-12-11-arm64.img.xz",
            f"sdr-box-{version}-pi-raspios-2026-12-11-arm64.img.xz.sha256",
            f"sdr-box-{version}-pi-ubuntu-26.04.1-arm64.img.xz",
            f"sdr-box-{version}-pi-ubuntu-26.04.1-arm64.img.xz.sha256",
        ]
        for distro in ("debian", "ubuntu"):
            for arch in ("amd64", "arm64"):
                image = f"sdr-box-{version}-live-{distro}-test-{arch}.iso"
                names.extend((image, image + ".sha256"))
        if include_manifest:
            names.extend((release.RELEASE_MANIFEST, release.CHECKSUM_MANIFEST))
        return {
            "tag_name": f"v{version}",
            "assets": [
                {
                    "name": name,
                    "size": 1,
                    "digest": "sha256:" + f"{index:064x}",
                    "state": "uploaded",
                }
                for index, name in enumerate(names, 1)
            ],
        }

    def test_every_download_table_row_has_a_description(self):
        assets = [item["name"] for item in self.complete_release()["assets"]]
        block = release.downloads_block("o/r", "v0.2.0", assets)
        for name in assets:
            if name not in {"COMMIT-LOG.txt", release.CHECKSUM_MANIFEST}:
                self.assertTrue(release.label_for(name), name)
                self.assertIn(f"[`{name}`]", block)

    def test_complete_cross_platform_layout_is_required(self):
        data = self.complete_release()
        release.verify_release_layout("v0.2.0", data)
        data["assets"].pop()
        release.verify_release_layout("v0.2.0", data, allow_missing_manifest=True)
        with self.assertRaisesRegex(release.ReleaseError, "checksum manifest"):
            release.verify_release_layout("v0.2.0", data)
        data["assets"] = [
            item for item in data["assets"] if item["name"] != release.RELEASE_MANIFEST
        ]
        with self.assertRaisesRegex(release.ReleaseError, "release manifest"):
            release.verify_release_layout("v0.2.0", data)

    def test_remote_manifest_uses_github_digests_and_excludes_itself(self):
        data = self.complete_release()
        text = release.remote_manifest(data)
        self.assertNotIn("SHA256SUMS", text)
        self.assertIn(release.RELEASE_MANIFEST, text)
        names = [line.split("  ")[1] for line in text.splitlines()]
        self.assertEqual(names, sorted(names, key=lambda name: name.encode()))

    def test_json_release_manifest_is_deterministic_and_avoids_metadata_cycle(self):
        data = self.complete_release()
        commit = "A" * 40
        first = release.release_manifest("v0.2.0", "owner/repo", commit, data)
        data["assets"].reverse()
        second = release.release_manifest("v0.2.0", "owner/repo", commit, data)
        self.assertEqual(first, second)
        document = json.loads(first)
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["commit"], commit.lower())
        self.assertEqual(document["repository"], "owner/repo")
        self.assertEqual(document["tag"], "v0.2.0")
        names = [item["name"] for item in document["assets"]]
        self.assertEqual(names, sorted(names, key=lambda name: name.encode()))
        self.assertNotIn(release.RELEASE_MANIFEST, names)
        self.assertNotIn(release.CHECKSUM_MANIFEST, names)
        self.assertTrue(all(set(item) == {"name", "sha256", "size"} for item in document["assets"]))

    def test_json_release_manifest_rejects_untrusted_remote_metadata(self):
        data = self.complete_release()
        with self.assertRaisesRegex(release.ReleaseError, "different tag"):
            release.release_manifest("v0.2.1", "owner/repo", "a" * 40, data)
        with self.assertRaisesRegex(release.ReleaseError, "full hexadecimal"):
            release.release_manifest("v0.2.0", "owner/repo", "a" * 41, data)
        data["assets"][0]["size"] = -1
        with self.assertRaisesRegex(release.ReleaseError, "invalid size"):
            release.release_manifest("v0.2.0", "owner/repo", "a" * 40, data)


if __name__ == "__main__":
    unittest.main()


class PiImageAssets(unittest.TestCase):
    def test_pi_images_are_labelled_and_listed_after_the_packages(self):
        assets = [
            "sdr-box-0.4.0-pi-ubuntu-26.04.1-arm64.img.xz",
            "sdr-box-0.4.0-pi-ubuntu-26.04.1-arm64.img.xz.sha256",
            "sdr-box-0.4.0-pi-raspios-2026-12-11-arm64.img.xz",
            "sdrbox_0.4.0_all.deb",
        ]
        self.assertIn("Raspberry Pi OS", release.label_for(assets[2]))
        self.assertIn("Ubuntu", release.label_for(assets[0]))
        self.assertIn("SHA-256", release.label_for(assets[1]))
        block = release.downloads_block("o/r", "v0.4.0", assets)
        rows = [ln for ln in block.splitlines() if ln.startswith("| [")]
        self.assertTrue(rows[0].startswith("| [`sdrbox_0.4.0_all.deb`]"))
        self.assertIn("pi-raspios", rows[1])
        self.assertIn("pi-ubuntu", rows[2])


class LiveImageAssets(unittest.TestCase):
    def test_live_images_are_labelled_per_distro_and_architecture(self):
        assets = [
            "sdr-box-0.6.0-live-ubuntu-26.04-arm64.iso",
            "sdr-box-0.6.0-live-debian-13-amd64.iso.sha256",
            "sdr-box-0.6.0-live-debian-13-amd64.iso",
            "sdr-box-0.6.0-live-ubuntu-26.04-amd64.iso",
            "sdrbox_0.6.0_all.deb",
        ]
        self.assertIn("Debian 13, Intel/AMD", release.label_for(assets[2]))
        self.assertIn("Ubuntu 26.04, Intel/AMD", release.label_for(assets[3]))
        self.assertIn("Ubuntu 26.04, 64-bit ARM", release.label_for(assets[0]))
        self.assertIn("SHA-256", release.label_for(assets[1]))
        block = release.downloads_block("o/r", "v0.6.0", assets)
        self.assertIn("Verify packages, metadata and the commit log", block)
        self.assertIn("sha256sum --check IMAGE.sha256", block)
        rows = [r.split("`")[1] for r in block.splitlines() if r.startswith("| [")]
        self.assertEqual(rows, [assets[4], assets[2], assets[3], assets[0], assets[1]])


class GpuPackageAssets(unittest.TestCase):
    def test_vulkan_packages_follow_sdrdsp_per_architecture(self):
        assets = [
            "sdrdsp-vulkan_0.6.0_arm64.deb",
            "sdrdsp_0.6.0_all.deb",
            "sdrdsp-vulkan_0.6.0_amd64.deb",
            "sdr-box-0.6.0-pi-raspios-2026-12-11-arm64.img.xz",
        ]
        self.assertIn("Intel/AMD", release.label_for(assets[2]))
        self.assertIn("ARM", release.label_for(assets[0]))
        self.assertNotIn("GPU", release.label_for(assets[1]))
        block = release.downloads_block("o/r", "v0.6.0", assets)
        rows = [ln for ln in block.splitlines() if ln.startswith("| [")]
        self.assertEqual(
            [r.split("`")[1] for r in rows],
            [
                "sdrdsp_0.6.0_all.deb",
                "sdrdsp-vulkan_0.6.0_amd64.deb",
                "sdrdsp-vulkan_0.6.0_arm64.deb",
                assets[3],
            ],
        )
        self.assertIn("dpkg --print-architecture", block)
