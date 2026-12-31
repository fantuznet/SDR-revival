"""Supply-chain invariants that need no root, network, radio or package install."""

import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")
LIB = ROOT / "scripts/lib.sh"
PINS = ROOT / "scripts/sdrpp-pins.txt"
WINDOWS_BUILD = ROOT / "packaging/windows/build.ps1"
WINDOWS_ENV = ROOT / "packaging/windows/environment.yml"
PYPROJECT = ROOT / "sdrbox/pyproject.toml"
RELEASE_REQUIREMENTS = ROOT / ".github/release-requirements.txt"


def _bash_path(path: PurePath) -> str:
    """Quote one native path for Bash, including Git Bash on Windows."""

    return shlex.quote(path.as_posix())


class SdrppPins(unittest.TestCase):
    def test_every_supported_target_has_one_immutable_asset(self):
        rows = []
        for line in PINS.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            self.assertEqual(len(fields), 6, line)
            distro, codename, arch, asset, digest, name = fields
            self.assertTrue(asset.isdecimal(), line)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertNotIn("/", name)
            rows.append((distro, codename, arch, asset, digest, name))
        self.assertEqual(
            {(d, c, a) for d, c, a, *_ in rows},
            {
                ("debian", "trixie", "amd64"),
                ("debian", "trixie", "arm64"),
                ("ubuntu", "resolute", "amd64"),
                ("ubuntu", "resolute", "arm64"),
            },
        )
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row[3] for row in rows}), len(rows))

    def test_mutable_nightly_download_is_not_used(self):
        source = LIB.read_text(encoding="utf-8")
        function = source[source.index("install_sdrpp_upstream()") :]
        self.assertIn("releases/assets/$asset", function)
        self.assertNotIn("releases/download/nightly", function)


@unittest.skipUnless(BASH, "Bash required")
class SdrppInstaller(unittest.TestCase):
    def test_bash_path_quotes_windows_paths_without_losing_separators(self):
        path = PureWindowsPath("D:/a/SDR revival/scripts/lib.sh")
        self.assertEqual(_bash_path(path), "'D:/a/SDR revival/scripts/lib.sh'")

    def run_installer(
        self, downloaded: bytes, expected: bytes, *, package_arch: str = "all", staged=False
    ):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            payload = work / "payload.deb"
            payload.write_bytes(downloaded)
            pins = work / "pins.txt"
            digest = hashlib.sha256(expected).hexdigest()
            pins.write_text(f"ubuntu resolute amd64 42 {digest} pinned.deb\n", encoding="utf-8")
            installed = work / "installed"
            script = work / "test.sh"
            script.write_text(
                textwrap.dedent(
                    f"""\
                    set -euo pipefail
                    source {_bash_path(LIB)}
                    export SDRBOX_SDRPP_PINS={_bash_path(pins)}
                    export PAYLOAD={_bash_path(payload)}
                    export INSTALLED={_bash_path(installed)}
                    export PACKAGE_ARCH={shlex.quote(package_arch)}
                    export SDRBOX_SDRPP_DEB={"$PAYLOAD" if staged else ""}
                    DISTRO=ubuntu
                    CODENAME=resolute
                    dpkg() {{ [[ $1 == --print-architecture ]] && echo amd64; }}
                    curl() {{
                      [[ -z $SDRBOX_SDRPP_DEB ]] || exit 55
                      local out=""
                      while (($#)); do
                        if [[ $1 == -o ]]; then out=$2; shift 2; else shift; fi
                      done
                      cp "$PAYLOAD" "$out"
                    }}
                    dpkg-deb() {{
                      if [[ $3 == Package ]]; then echo sdrpp; else echo "$PACKAGE_ARCH"; fi
                    }}
                    apt-get() {{ printf installed > "$INSTALLED"; }}
                    install_sdrpp_upstream
                    """
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [BASH, "--noprofile", "--norc", str(script)],
                env={**os.environ, "TERM": "dumb"},
                capture_output=True,
                text=True,
                timeout=10,
            )
            return result, installed.exists()

    def test_matching_download_is_passed_to_apt(self):
        result, installed = self.run_installer(b"reviewed package\n", b"reviewed package\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(installed)
        self.assertIn("verified SHA-256", result.stdout)

    def test_live_image_staged_package_is_reverified_without_network(self):
        for payload, arch, valid in [
            (b"reviewed", "amd64", True),
            (b"changed", "amd64", False),
            (b"reviewed", "arm64", False),
        ]:
            with self.subTest(payload=payload, arch=arch):
                result, installed = self.run_installer(
                    payload, b"reviewed", package_arch=arch, staged=True
                )
                self.assertNotEqual(result.returncode, 55)
                self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)
                self.assertEqual(installed, valid)

    def test_checksum_mismatch_fails_before_apt(self):
        result, installed = self.run_installer(b"changed package\n", b"reviewed package\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(installed)
        self.assertIn("failed its SHA-256 check", result.stdout + result.stderr)

    def test_wrong_package_architecture_fails_before_apt(self):
        payload = b"reviewed package\n"
        result, installed = self.run_installer(payload, payload, package_arch="arm64")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(installed)
        self.assertIn("expected sdrpp for 'amd64'", result.stdout + result.stderr)


class WorkflowConcurrency(unittest.TestCase):
    def test_quick_and_full_benchmarks_cannot_cancel_each_other(self):
        workflow = (ROOT / ".github/workflows/perf.yml").read_text(encoding="utf-8")
        group = next(line for line in workflow.splitlines() if line.strip().startswith("group:"))
        self.assertIn("inputs.quick", group)

    def test_every_release_asset_writer_uses_one_repository_mutex(self):
        mutex = "group: release-publication-${{ github.repository }}"
        release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        tested = release.split("\n  tested-packages:", 1)[1].split("\n  publish:", 1)[0]
        self.assertIn(mutex, tested)
        for name in ("pi-image.yml", "live-image.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            attach = workflow.split("\n  attach:", 1)[1].split("\n  notes:", 1)[0]
            self.assertIn(mutex, attach, name)
        notes = (ROOT / ".github/workflows/release-notes.yml").read_text(encoding="utf-8")
        self.assertIn(mutex, notes)

    def test_publication_rechecks_that_the_tag_did_not_move(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            workflow.count('gh api "repos/$GH_REPO/commits/$RELEASE_TAG" --jq .sha'), 4
        )
        self.assertGreaterEqual(workflow.count("assert_remote_tag"), 10)

    def test_asset_writers_pin_the_remote_tag_around_uploads(self):
        for name in ("pi-image.yml", "live-image.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            attach = workflow.split("\n  attach:", 1)[1].split("\n  notes:", 1)[0]
            self.assertIn('gh api "repos/$GH_REPO/commits/$RELEASE_TAG" --jq .sha', attach, name)
            self.assertGreaterEqual(attach.count("assert_remote_tag"), 4, name)
            self.assertLess(
                attach.index("assert_draft_release"),
                attach.index('assert_remote_tag\n              upload_to_draft "$release_path"'),
                name,
            )

        release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        prepare = release.split("\n  prepare:", 1)[1].split("\n  pi-images:", 1)[0]
        tested = release.split("\n  tested-packages:", 1)[1].split("\n  publish:", 1)[0]
        self.assertGreaterEqual(prepare.count("assert_remote_tag"), 6)
        self.assertGreaterEqual(tested.count("assert_remote_tag"), 4)
        self.assertIn('for asset in "${core_assets[@]}"', prepare)
        self.assertIn(
            'assert_remote_tag\n            upload_to_draft "$release_path" "$asset" --clobber',
            prepare,
        )
        publish = release.split("\n  publish:", 1)[1]
        manifest_upload = 'upload_to_draft "$release_path" "$RUNNER_TEMP/SHA256SUMS" --clobber'
        self.assertIn("The release tag moved before manifest upload", publish)
        self.assertIn("The release tag moved during manifest upload", publish)
        self.assertIn(manifest_upload, publish)

    def test_release_notes_pin_and_recheck_the_remote_tag(self):
        workflow = (ROOT / ".github/workflows/release-notes.yml").read_text(encoding="utf-8")
        resolve = 'gh api "repos/$GH_REPO/commits/$RELEASE_TAG" --jq .sha'
        self.assertGreaterEqual(workflow.count(resolve), 2)
        self.assertIn('[[ "$local_tag_sha" == "$remote_tag_sha" ]]', workflow)
        self.assertIn('echo "RELEASE_TAG_SHA=$remote_tag_sha" >> "$GITHUB_ENV"', workflow)
        self.assertIn('git worktree add --detach "$tree" "$remote_tag_sha"', workflow)
        recheck = '[[ "$current_tag_sha" == "$RELEASE_TAG_SHA" ]]'
        edit = 'gh release edit "$RELEASE_TAG" --notes-file "$RUNNER_TEMP/notes.md"'
        self.assertIn(recheck, workflow)
        self.assertLess(workflow.rindex(recheck), workflow.rindex(edit))
        self.assertIn("Notes metadata is\n# intentionally mutable after publication", workflow)

    def test_core_artifact_download_preserves_the_verified_directory(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("path: bundle/release", workflow)
        self.assertIn("(cd bundle/release && sha256sum --check --strict SHA256SUMS)", workflow)

    def test_image_attach_proves_source_tag_and_rejects_published_release(self):
        for name in ("pi-image.yml", "live-image.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            attach = workflow.split("\n  attach:", 1)[1].split("\n  notes:", 1)[0]
            self.assertIn('git rev-parse "${RELEASE_TAG}^{commit}"', attach, name)
            self.assertIn("git rev-parse 'HEAD^{commit}'", attach, name)
            self.assertIn('release.py check --tag "$RELEASE_TAG"', attach, name)
            self.assertIn("Refusing to add assets after a release is published", attach, name)

    def test_network_dependent_gps_recording_cannot_fail_reusable_ci(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        gps = workflow.split("\n  gps-fix:", 1)[1].split("\n  adsb-map:", 1)[0]
        self.assertIn("continue-on-error: true", gps)


class SecurityWorkflow(unittest.TestCase):
    def test_dependabot_watches_every_pinned_python_package(self):
        config = (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
        pip = config.split("package-ecosystem: pip", 1)[1].split("package-ecosystem", 1)[0]
        tracked = subprocess.run(
            ["git", "ls-files", "*requirements*.txt", "*pyproject.toml"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.returncode:
            self.skipTest("not a Git checkout")
        folders = {PurePosixPath("/", name).parent for name in tracked.stdout.split()}
        self.assertIn(PurePosixPath("/.github"), folders)
        for folder in folders:
            self.assertIn(f"      - {folder}\n", pip)
        # A new version waits before it is proposed.
        self.assertEqual(config.count("package-ecosystem:"), config.count("default-days: 7"))

    def test_codeql_and_dependency_review_are_sha_pinned(self):
        workflow = (ROOT / ".github/workflows/security.yml").read_text(encoding="utf-8")
        self.assertIn("language: [python, javascript-typescript, c-cpp, actions]", workflow)
        self.assertIn("fail-on-severity: low", workflow)
        self.assertIn("build-mode: none", workflow)
        self.assertIn(
            "github/codeql-action/init@536ab0cf61cdc964bbc218ac93b5274e7c297b2c",
            workflow,
        )
        self.assertIn(
            "github/codeql-action/analyze@536ab0cf61cdc964bbc218ac93b5274e7c297b2c",
            workflow,
        )
        self.assertIn(
            "actions/dependency-review-action@bbc44d14a204704ccc493733616cd1e93a0321ec",
            workflow,
        )
        self.assertNotIn("pull-requests: write", workflow)
        self.assertNotIn("contents: write", workflow)


class BuildBackendProvenance(unittest.TestCase):
    def test_release_build_toolchain_and_transitive_dependencies_are_exact(self):
        requirements = [
            line
            for line in RELEASE_REQUIREMENTS.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        ]
        self.assertEqual(
            {line.split("==", 1)[0] for line in requirements},
            {"build", "packaging", "pyproject_hooks", "setuptools", "wheel"},
        )
        self.assertTrue(all(line.count("==") == 1 for line in requirements))

    def test_windows_build_does_not_create_an_unrecorded_pypi_environment(self):
        environment = WINDOWS_ENV.read_text(encoding="utf-8")
        build = WINDOWS_BUILD.read_text(encoding="utf-8")
        self.assertIn("- nodefaults", environment)
        self.assertIn("setuptools=84.2.1", environment)
        self.assertIn("wheel=0.48.0", environment)
        self.assertIn("--no-build-isolation", build)
        self.assertIn("conda-explicit.txt", build)
        self.assertIn("packages outside conda-forge", build)
        self.assertIn("m.version('setuptools') == '84.2.1'", build)
        self.assertIn("m.version('wheel') == '0.48.0'", build)

    def test_public_build_metadata_keeps_a_compatible_lower_bound(self):
        pyproject = PYPROJECT.read_text(encoding="utf-8")
        build_requires = pyproject.split("[project]", 1)[0]
        self.assertIn('requires = ["setuptools>=77"]', build_requires)
        self.assertNotRegex(build_requires, r"setuptools\s*==")

    def test_release_sbom_and_provenance_are_pinned_and_cover_every_asset(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        publish = workflow.split("\n  publish:", 1)[1]
        self.assertIn(
            "SYFT_SHA256: 8bf6b1b9f1cd0b9eaca595f8f4b45f5d2815850a5b0f78d31fac0023772d24e8",
            workflow,
        )
        self.assertIn("SYFT_VERSION: 1.58.0", workflow)
        self.assertIn('echo "$SYFT_SHA256  $archive" | sha256sum --check --strict', workflow)
        self.assertIn("sdr-box-${RELEASE_TAG#v}.spdx.json", workflow)
        self.assertIn("attestations: write", publish)
        self.assertIn("id-token: write", publish)
        attest = "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"
        self.assertEqual(publish.count(attest), 2)
        self.assertIn("subject-checksums: ${{ runner.temp }}/SHA256SUMS", publish)
        self.assertIn("subject-path: ${{ runner.temp }}/SHA256SUMS", publish)
        self.assertLess(publish.index("diff -u"), publish.index("subject-checksums:"))
        self.assertLess(publish.index("subject-path:"), publish.index("--draft=false"))


if __name__ == "__main__":
    unittest.main()
