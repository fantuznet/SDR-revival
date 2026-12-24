"""The CI hardening: apt retries outages but never real errors (no root, no network)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APT_RETRY = ROOT / "scripts/ci/apt-retry.sh"
HARDEN = ROOT / "scripts/ci/harden.sh"
RETRY = ROOT / "scripts/ci/retry.sh"
GPS_FIX = ROOT / "scripts/ci/gps-fix-test.sh"
# The CI scripts run on Linux runners only (the Windows bundle's tests skip them).
BASH = shutil.which("bash") if sys.platform.startswith("linux") else None

# A stand-in apt-get: each call appends its arguments to calls.log and fails
# with the next line of script.txt ("rc message"), or succeeds once it runs out.
FAKE_APT = """#!/usr/bin/env bash
d="$(dirname "$0")"
echo "$*" >> "$d/calls.log"
n=$(wc -l < "$d/calls.log")
line=$(sed -n "${n}p" "$d/script.txt")
[[ -z "$line" ]] && exit 0
echo "${line#* }" >&2
exit "${line%% *}"
"""

MIRROR_SYNC = (
    "E: Failed to fetch http://archive.ubuntu.com/ubuntu/dists/resolute-updates/main/binary-amd64/Packages.gz"
    "  File has unexpected size (1221532 != 1221553). Mirror sync in progress?"
)


@unittest.skipUnless(BASH, "Linux CI scripts; needs bash")
class AptRetry(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        fake = self.dir / "apt-get"
        fake.write_text(FAKE_APT, encoding="utf-8")
        fake.chmod(0o755)
        self.harden_log = self.dir / "harden.log"
        harden = self.dir / "harden.sh"
        harden.write_text(
            f'#!/usr/bin/env bash\necho "$*" >> {self.harden_log}\n', encoding="utf-8"
        )
        harden.chmod(0o755)
        self.env = dict(
            os.environ,
            SDRBOX_APT_REAL=str(fake),
            SDRBOX_APT_DELAY="0",
            SDRBOX_APT_ATTEMPTS="4",
            SDRBOX_APT_HARDEN=str(harden),
        )

    def run_apt(self, script, *args):
        (self.dir / "script.txt").write_text(
            "".join(f"{line}\n" for line in script), encoding="utf-8"
        )
        proc = subprocess.run(
            [BASH, str(APT_RETRY), *args], env=self.env, capture_output=True, text=True, check=False
        )
        log = self.dir / "calls.log"
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return proc, calls

    def test_mirror_sync_is_retried_until_it_passes(self):
        proc, calls = self.run_apt([f"100 {MIRROR_SYNC}"], "update", "-qq")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["update -qq", "update -qq"])
        self.assertIn("::warning::apt-get update hit a mirror or network error", proc.stderr)
        self.assertIn("Mirror sync in progress", proc.stderr)  # apt's own message is still shown

    def test_ubuntu_runner_can_refresh_when_optional_microsoft_index_refuses(self):
        self.env["SDRBOX_APT_ETC"] = str(self.dir)
        sources = self.dir / "sources.list.d" / "ubuntu.sources"
        sources.parent.mkdir()
        sources.write_text("URIs: https://archive.ubuntu.com/ubuntu/\n")
        failure = "E: Failed to fetch https://packages.microsoft.com/ubuntu/24.04/prod/dists/noble/InRelease  403  Forbidden"
        proc, calls = self.run_apt(["100 " + failure], "update", "-qq")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            calls,
            [
                "update -qq",
                f"-o Dir::Etc::sourcelist={sources} -o Dir::Etc::sourceparts=- update -qq",
            ],
        )
        self.assertIn("Microsoft index unavailable", proc.stderr)

    def test_unrelated_403_preserves_all_signed_sources(self):
        self.env["SDRBOX_APT_ETC"] = str(self.dir)
        sources = self.dir / "sources.list.d" / "ubuntu.sources"
        sources.parent.mkdir()
        sources.write_text("URIs: https://archive.ubuntu.com/ubuntu/\n")
        proc, calls = self.run_apt(
            ["100 E: Failed to fetch https://archive.ubuntu.com/ubuntu/InRelease 403 Forbidden"],
            "update",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["update", "update"])

    def test_install_refreshes_indexes_before_trying_again(self):
        proc, calls = self.run_apt(
            ["100 E: Failed to fetch http://deb.debian.org/x.deb  Hash Sum mismatch"],
            "install",
            "-y",
            "-qq",
            "--no-install-recommends",
            "gnuradio",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            calls,
            [
                "install -y -qq --no-install-recommends gnuradio",
                "update -qq",
                "install -y -qq --no-install-recommends gnuradio",
            ],
        )

    def test_a_missing_package_fails_at_once(self):
        proc, calls = self.run_apt(
            ["100 E: Unable to locate package no-such-thing"], "install", "-y", "no-such-thing"
        )
        self.assertEqual(proc.returncode, 100)
        self.assertEqual(len(calls), 1)
        self.assertIn("Unable to locate package", proc.stderr)
        self.assertNotIn("::warning::", proc.stderr)

    def test_a_dependency_conflict_fails_at_once(self):
        proc, calls = self.run_apt(
            ["100 E: Unable to correct problems, you have held broken packages."],
            "install",
            "-y",
            "x",
        )
        self.assertEqual(proc.returncode, 100)
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_the_attempts_and_switches_mirror_once(self):
        proc, calls = self.run_apt([f"100 {MIRROR_SYNC}"] * 10, "update")
        self.assertEqual(proc.returncode, 100)
        self.assertEqual(calls, ["update"] * 4)
        self.assertIn("::error::apt-get update failed 4 times", proc.stderr)
        self.assertEqual(self.harden_log.read_text(encoding="utf-8").split(), ["--use-fallback"])

    def test_options_before_the_command_are_understood(self):
        proc, calls = self.run_apt(
            [f"100 {MIRROR_SYNC}"], "-o", "Acquire::Retries=1", "-qq", "update"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(calls), 2)

    def test_commands_that_download_nothing_go_straight_through(self):
        proc, calls = self.run_apt([f"100 {MIRROR_SYNC}"], "clean")
        self.assertEqual(proc.returncode, 100)
        self.assertEqual(calls, ["clean"])

    def test_stdout_stays_separate_from_errors(self):
        # Callers hide stdout with >/dev/null and must still see apt's errors.
        proc, _ = self.run_apt(["100 E: Unable to locate package nope"], "install", "nope")
        self.assertEqual(proc.stdout, "")
        self.assertIn("Unable to locate package nope", proc.stderr)


@unittest.skipUnless(BASH, "Linux CI scripts; needs bash")
class FallbackMirrors(unittest.TestCase):
    def switch(self, files):
        etc = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, etc)
        (etc / "sources.list.d").mkdir()
        for name, text in files.items():
            (etc / name).write_text(text, encoding="utf-8")
        env = dict(os.environ, SDRBOX_APT_ETC=str(etc))
        for _ in range(2):  # a second switch changes nothing
            subprocess.run(
                [BASH, str(HARDEN), "--use-fallback"], env=env, check=True, capture_output=True
            )
        return {name: (etc / name).read_text(encoding="utf-8") for name in files}

    def test_ubuntu_container_moves_to_azure(self):
        out = self.switch(
            {
                "sources.list.d/ubuntu.sources": (
                    "Types: deb\nURIs: http://archive.ubuntu.com/ubuntu/\nSuites: resolute resolute-updates\n\n"
                    "Types: deb\nURIs: http://security.ubuntu.com/ubuntu/\nSuites: resolute-security\n"
                )
            }
        )["sources.list.d/ubuntu.sources"]
        self.assertEqual(out.count("http://azure.archive.ubuntu.com/ubuntu/"), 2)
        self.assertNotIn("://archive.ubuntu.com", out)

    def test_runner_moves_from_azure_to_the_main_archive(self):
        out = self.switch(
            {"sources.list": "deb http://azure.archive.ubuntu.com/ubuntu/ noble main\n"}
        )["sources.list"]
        self.assertEqual(out, "deb http://archive.ubuntu.com/ubuntu/ noble main\n")

    def test_debian_moves_to_the_second_cdn(self):
        out = self.switch(
            {
                "sources.list.d/debian.sources": (
                    "URIs: http://deb.debian.org/debian\nURIs: http://deb.debian.org/debian-security\n"
                    "URIs: http://security.debian.org/debian-security\n"
                )
            }
        )["sources.list.d/debian.sources"]
        self.assertEqual(out.count("http://cdn-aws.deb.debian.org/"), 3)
        self.assertNotIn("://deb.debian.org", out)

    def test_ports_mirror_is_left_alone(self):
        text = "deb http://ports.ubuntu.com/ubuntu-ports resolute main\n"
        self.assertEqual(self.switch({"sources.list": text})["sources.list"], text)


@unittest.skipUnless(BASH, "Linux CI scripts; needs bash")
class Retry(unittest.TestCase):
    def test_retries_then_passes_or_gives_up(self):
        with tempfile.TemporaryDirectory() as d:
            counter = Path(d) / "n"
            cmd = f"echo x >> {counter}; [ $(wc -l < {counter}) -ge 3 ]"
            env = dict(os.environ, RETRY_DELAY="0", RETRY_ATTEMPTS="4")
            ok = subprocess.run(
                [BASH, str(RETRY), BASH, "-c", cmd], env=env, capture_output=True, text=True
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(len(counter.read_text().splitlines()), 3)
            env["RETRY_ATTEMPTS"] = "2"
            bad = subprocess.run(
                [BASH, str(RETRY), "false"], env=env, capture_output=True, text=True
            )
            self.assertEqual(bad.returncode, 1)
            self.assertIn("failed 2 times", bad.stderr)


class Workflows(unittest.TestCase):
    """Every Linux job hardens itself, and no job container comes from Docker Hub."""

    def test_large_gps_fixture_download_is_retried_and_published_atomically(self):
        text = GPS_FIX.read_text(encoding="utf-8")
        self.assertIn("--retry-all-errors", text)
        self.assertIn("--connect-timeout", text)
        self.assertIn("--max-time", text)
        self.assertIn('partial="$data/.$NAME.tar.gz.partial.$$"', text)
        verify = 'echo "$SHA256  $partial" | sha256sum -c -'
        publish = 'mv -f "$partial" "$tgz"'
        self.assertIn(verify, text)
        self.assertIn(publish, text)
        self.assertLess(text.index(verify), text.index(publish))
        self.assertNotIn('-o "$tgz" "$URL"', text)

    def test_job_containers_avoid_docker_hub_and_every_checkout_is_hardened(self):
        for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = wf.read_text(encoding="utf-8")
            for line in text.splitlines():
                if line.strip().startswith("container:") or (
                    wf.name == "live-image.yml" and line.strip().startswith("REGISTRY:")
                ):
                    self.assertIn(
                        "vars.CI_REGISTRY || (github.run_attempt == '2' && 'public.ecr.aws/docker/library') "
                        "|| 'mirror.gcr.io/library'",
                        line,
                        f"{wf.name}: {line}",
                    )
            if wf.name in {
                "ci.yml",
                "nightly.yml",
                "perf.yml",
                "release.yml",
                "start-release.yml",
                "image.yml",
                "live-image.yml",
                "pi-image.yml",
            }:
                self.assertEqual(
                    text.count("uses: actions/checkout@"),
                    text.count("uses: ./.github/actions/harden"),
                    wf.name,
                )


if __name__ == "__main__":
    unittest.main()
