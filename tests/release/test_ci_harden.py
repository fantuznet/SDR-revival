"""The CI hardening: apt retries outages but never real errors (no root, no network)."""

import importlib.util
import json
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
PI_BOOT = ROOT / "scripts/ci/pi-boot-test.sh"
# The CI scripts run on Linux runners only (the Windows bundle's tests skip them).
BASH = shutil.which("bash") if sys.platform.startswith("linux") else None

# A stand-in apt-get: each call appends its arguments to calls.log and fails
# with the next line of script.txt ("rc message"), or succeeds once it runs out.
# "slow N" works for N seconds and then succeeds, as a slow mirror does;
# done.log lists the calls that came to their end.
FAKE_APT = """#!/usr/bin/env bash
d="$(dirname "$0")"
echo "$*" >> "$d/calls.log"
n=$(wc -l < "$d/calls.log")
line=$(sed -n "${n}p" "$d/script.txt")
if [[ "$line" == slow* ]]; then sleep "${line#slow }"; line=""; fi
if [[ -z "$line" || "$line" == ok ]]; then echo "$*" >> "$d/done.log"; exit 0; fi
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
        install = "install -y -qq --no-install-recommends gnuradio"
        fetch = f"--download-only -y {install}"
        self.assertEqual(calls, [fetch, "update -qq", fetch, install])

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

    def slow(self, script, *args, lists="1", download="1"):
        self.env.update(SDRBOX_APT_LISTS_SECONDS=lists, SDRBOX_APT_DOWNLOAD_SECONDS=download)
        proc, calls = self.run_apt(script, *args)
        done = self.dir / "done.log"
        return proc, calls, done.read_text(encoding="utf-8").splitlines() if done.exists() else []

    def switches(self):
        return (
            self.harden_log.read_text(encoding="utf-8").split() if self.harden_log.exists() else []
        )

    def test_slow_package_lists_change_the_mirror_at_once(self):
        # #357: 162 kB/s never fails, so apt stayed on that mirror for 25 minutes.
        proc, calls, done = self.slow(["slow 20"], "update")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((calls, done), (["update"] * 2, ["update"]))
        self.assertEqual(self.switches(), ["--use-fallback"])
        self.assertIn("not finished its downloads after 1s (try 1 of 4)", proc.stderr)

    def test_a_slow_download_is_stopped_and_goes_on_with_the_other_mirror(self):
        proc, calls, done = self.slow(["slow 20"], "install", "-y", "firefox-libs")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        fetch = "--download-only -y install -y firefox-libs"
        self.assertEqual(calls[0], fetch)
        # The new lists must not throw away what was downloaded (Docker's images do).
        self.assertRegex(calls[1], r"^-c \S+ update -qq$")
        self.assertEqual(calls[2:], [fetch, "install -y firefox-libs"])
        self.assertEqual(done, calls[1:])
        self.assertEqual(self.switches(), ["--use-fallback"])

    def test_unpacking_has_no_time_limit(self):
        proc, calls, done = self.slow(["ok", "slow 3"], "install", "-y", "gnuradio")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["--download-only -y install -y gnuradio", "install -y gnuradio"])
        self.assertEqual(done, calls)
        self.assertNotIn("::warning::", proc.stderr)
        self.assertEqual(self.switches(), [])

    def test_the_last_try_may_be_slow(self):
        proc, calls, done = self.slow(["slow 20"] * 3 + ["slow 3"], "update")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((len(calls), done), (4, ["update"]))

    def test_a_package_missing_from_lists_that_did_not_come_is_no_real_error(self):
        proc, calls, _ = self.slow(
            [
                "slow 20",
                f"100 {MIRROR_SYNC}",
                "100 E: Unable to locate package git",
                "ok",
                "100 E: Unable to locate package git",
            ],
            "install",
            "git",
        )
        # The second refresh worked, so the package is really missing: stop.
        self.assertEqual(proc.returncode, 100)
        self.assertEqual(len(calls), 5)

    def test_a_simulation_runs_once_and_download_only_is_not_done_twice(self):
        for args in (
            ["-s", "install", "x"],
            ["install", "-yqqs", "x"],
            ["install", "--dry-run", "x"],
            ["install", "-qq", "--download-only", "x"],
            ["install", "-yd", "x"],
            ["download", "x"],
        ):
            (self.dir / "calls.log").unlink(missing_ok=True)
            proc, calls = self.run_apt([], *args)
            self.assertEqual((proc.returncode, calls), (0, [" ".join(args)]))

    def test_options_with_an_s_or_d_inside_are_not_a_simulation(self):
        args = ["install", "-oDpkg::Use-Pty=0", "-t", "sid", "--no-install-recommends", "x"]
        _, calls = self.run_apt([], *args)
        self.assertEqual(calls, ["--download-only -y " + " ".join(args), " ".join(args)])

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

    def test_hosted_runner_moves_azure_to_the_end_of_its_mirror_list(self):
        # The runner images name a list, not a host (actions/runner-images,
        # configure-apt-sources.sh), so replacing hosts in the sources alone
        # changed nothing there (#357).
        sources = (
            "Types: deb\nURIs: mirror+file:/etc/apt/apt-mirrors.txt\nSuites: noble noble-updates\n"
        )
        out = self.switch(
            {
                "sources.list.d/ubuntu.sources": sources,
                "apt-mirrors.txt": (
                    "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
                    "https://archive.ubuntu.com/ubuntu/\tpriority:2\n"
                    "https://security.ubuntu.com/ubuntu/\tpriority:3\n"
                ),
            }
        )
        self.assertEqual(out["sources.list.d/ubuntu.sources"], sources)
        self.assertEqual(
            out["apt-mirrors.txt"].splitlines(),
            [
                "http://azure.archive.ubuntu.com/ubuntu/\tpriority:99",
                "https://archive.ubuntu.com/ubuntu/\tpriority:2",
                "https://security.ubuntu.com/ubuntu/\tpriority:3",
            ],
        )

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


class GpsFix(unittest.TestCase):
    """scripts/ci/gps_fix.py: a run without a position explains itself and is repeated once."""

    ROOF = (41.27485, 1.98770)

    def setUp(self):
        spec = importlib.util.spec_from_file_location("gps_fix", ROOT / "scripts/ci/gps_fix.py")
        self.gps_fix = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.gps_fix)
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def check(self, *results):
        """Run the check with these answers of the receiver, one per run."""
        runs, lines = [], []

        def fix(meta, workdir):
            self.assertFalse(workdir.exists())  # nothing of an earlier run counts
            workdir.mkdir()
            (workdir / "gnss-sdr.out").write_text(
                "Current receiver time: 16 s\nLoss of lock in channel 0!\n"
            )
            runs.append(meta)
            return results[len(runs) - 1]

        code = self.gps_fix.check("rec", self.dir / "fix", *self.ROOF, fix=fix, out=lines.append)
        return code, len(runs), "\n".join(lines)

    @staticmethod
    def found(lat=41.27483, lon=1.98771, nav=("x.26N",)):
        position = {"lat": lat, "lon": lon, "fixes": 56, "spread_m": 1.0}
        return {"ok": True, "position": position, "nav_files": list(nav), "returncode": 0}

    @staticmethod
    def nothing(returncode=0):
        why = "satellites tracked but no fix yet: a longer recording may help"
        return {
            "ok": False,
            "position": None,
            "why": why,
            "returncode": returncode,
            "log_tail": ["Stopping GNSS-SDR", "Total GNSS-SDR run time: 9 [seconds]"],
        }

    def test_a_position_needs_one_run(self):
        code, runs, text = self.check(self.found())
        self.assertEqual((code, runs), (0, 1), text)
        self.assertNotIn("::warning::", text)

    def test_no_position_is_explained_and_tried_once_more(self):
        code, runs, text = self.check(self.nothing(), self.found())
        self.assertEqual((code, runs), (0, 2), text)
        self.assertIn("Stopping GNSS-SDR", text)  # log_tail
        self.assertIn("Loss of lock in channel 0!", text)  # gnss-sdr.out
        self.assertNotIn("Current receiver time", text)
        self.assertIn("::warning::no GPS position in run 1", text)
        self.assertIn("::warning::GNSS-SDR found the position only in run 2 of 2", text)

    def test_no_position_twice_fails(self):
        code, runs, text = self.check(self.nothing(), self.nothing())
        self.assertEqual((code, runs), (1, 2), text)
        self.assertIn("FAIL: no position in 2 runs", text)
        self.assertEqual(text.count("Loss of lock in channel 0!"), 2)

    def test_wrong_results_are_not_tried_again(self):
        for bad in (
            self.nothing(returncode=-11),
            self.found(lat=41.2760),
            self.found(nav=()),
            {"error": "gnss-sdr took longer than 420 s and was stopped"},
        ):
            code, runs, text = self.check(bad, self.found())
            self.assertEqual((code, runs), (1, 1), text)
            self.assertIn("FAIL: ", text)

    def test_the_answer_of_sdrdsp_is_read_with_and_without_a_fix(self):
        out = json.dumps(self.nothing())
        real = subprocess.run
        self.addCleanup(setattr, self.gps_fix.subprocess, "run", real)
        self.gps_fix.subprocess.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, out)
        self.assertFalse(self.gps_fix.run_fix("rec", self.dir / "fix")["ok"])
        self.gps_fix.subprocess.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "")
        with self.assertRaisesRegex(SystemExit, "FAIL: sdrdsp gps fix ended with status 1"):
            self.gps_fix.run_fix("rec", self.dir / "fix")

    def test_the_whole_recording_is_used(self):
        self.assertIn("\nSECONDS_USED=100\n", GPS_FIX.read_text(encoding="utf-8"))


@unittest.skipUnless(BASH, "needs bash")
class PiBootTimeLimit(unittest.TestCase):
    """scripts/ci/pi-boot-test.sh: more time for udevd in the emulator, and nothing else changed."""

    UNIT = """[Service]
Type=oneshot
ExecStart=/usr/libexec/netplan/configure
# 'udevadm trigger' is needed to rename interfaces at boot time:
ExecStartPost=udevadm control --reload
ExecStartPost=udevadm trigger --action=add --subsystem-match=net

[Install]
WantedBy=sysinit.target
"""

    def drop_in(self, unit):
        """What the script's own function writes for this unit."""
        text = PI_BOOT.read_text(encoding="utf-8")
        start = text.index("more_time_for_udev() {")
        function = text[start : text.index("\n}\n", start) + 3]
        done = subprocess.run(
            [BASH, "-euo", "pipefail", "-c", function + "more_time_for_udev"],
            input=unit,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout

    def test_only_the_limit_of_the_reload_changes(self):
        self.assertEqual(
            self.drop_in(self.UNIT),
            "[Service]\nExecStartPost=\n"
            "ExecStartPost=udevadm control --reload --timeout=600\n"
            "ExecStartPost=udevadm trigger --action=add --subsystem-match=net\n",
        )

    def test_any_other_unit_stays_as_it_is(self):
        self.assertEqual(self.drop_in(""), "")  # an image without netplan's unit
        changed = self.UNIT.replace("control --reload", "control --reload --timeout=90")
        self.assertEqual(self.drop_in(changed), "")

    def run_unit_check(self, stub, *, report=False):
        script = PI_BOOT.read_text(encoding="utf-8")
        check = script[script.index("check() {") : script.index('info "On the emulated Pi"')]
        if report:
            units = script[script.index('if ! remote "bash') : script.index("\necho\n[[ $FAILS")]
        else:
            units = script[
                script.index('check "SDR box and SSH units did not fail"') : script.index(
                    "# The dashboard runs"
                )
            ]
        setup = (
            """
        W=. FAILS=0
        ok() { echo ok; }
        fail() { echo fail; }
        remote() { bash -c "$1"; }
        journalctl() { echo "journal: $*"; }
        systemctl() {
        """
            + stub
            + """
        }
        export -f systemctl journalctl
        """
        )
        with tempfile.TemporaryDirectory() as work:
            done = subprocess.run(
                [BASH, "-euo", "pipefail", "-c", setup + check + units + "\nexit $FAILS"],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=10,
            )
        return done.returncode, done.stdout + done.stderr

    def test_failed_unit_query_cannot_pass_as_an_empty_list(self):
        for report in (False, True):
            for stub in ("return 124", 'echo "other.service failed"; return 1'):
                rc, log = self.run_unit_check(stub, report=report)
                self.assertEqual(rc, 1, log)
                self.assertIn("could not list failed units", log)
            rc, log = self.run_unit_check("return 0", report=report)
            self.assertEqual(rc, 0, log)

    def test_unit_names_survive_verbose_status(self):
        rc, log = self.run_unit_check("""
            case "$1" in
                --failed) echo sdr-firstboot.service; echo ssh.socket ;;
                show) echo exit-code ;;
                status) for n in {1..30}; do echo detail; done; return 3 ;;
            esac""")
        self.assertEqual(rc, 1, log)
        self.assertIn("sdr-firstboot.service (Result=exit-code)", log)
        self.assertIn("ssh.socket (Result=exit-code)", log)

    def test_timeout_exception_requires_a_successful_query(self):
        rc, log = self.run_unit_check("""
            case "$1" in
                --failed) echo ssh.socket ;;
                show) echo timeout; return 1 ;;
            esac""")
        self.assertEqual(rc, 1, log)
        self.assertIn("ssh.socket (Result=unknown)", log)

    def test_unit_query_cannot_silently_overflow(self):
        for report, limit in ((False, 16), (True, 32)):
            for count in (limit, limit + 1):
                rc, log = self.run_unit_check(
                    f"""
                    case "$1" in
                        --failed) for n in {{1..{count}}}; do echo "sdr-$n.service"; done ;;
                        show) echo timeout ;;
                    esac""",
                    report=report,
                )
                self.assertEqual(rc, int(count > limit), log)
                if count > limit:
                    self.assertIn(f"sdr-{limit}.service", log)
                    self.assertNotIn(f"sdr-{limit + 1}.service", log)

    def test_verbose_diagnostics_cannot_crowd_out_the_next_unit(self):
        rc, log = self.run_unit_check(
            """
            case "$1" in
                --failed) echo other.service; echo netplan-configure.service ;;
                show|status) printf '%020000d' 0 ;;
            esac""",
            report=True,
        )
        self.assertEqual(rc, 0, log[:200])
        self.assertEqual(log.count("0" * 4096), 4)
        self.assertNotIn("0" * 4097, log)
        self.assertEqual(log.count("journal:"), 2)
        self.assertIn("-n 25 -u netplan-configure.service", log)
        self.assertIn(
            "\n[WARN] failed in the emulator, worth a look: netplan-configure.service", log
        )

    def test_netplan_diagnostics_come_from_one_snapshot(self):
        rc, log = self.run_unit_check(
            """
            case "$1" in
                --failed)
                    [[ ! -e queried ]] || return 1
                    touch queried
                    echo sdr-healthcheck.service
                    echo rpi-eeprom-update.service
                    echo netplan-configure.service ;;
                show) echo Result=timeout ;;
                status) echo "$*"; return 3 ;;
            esac""",
            report=True,
        )
        self.assertEqual(rc, 0, log)
        self.assertIn("failed unit: netplan-configure.service", log)
        self.assertIn("Result=timeout", log)
        self.assertIn("status --no-pager -n 0 -- netplan-configure.service", log)
        self.assertIn("-n 25 -u netplan-configure.service", log)
        self.assertEqual(log.count("journal:"), 1)

    def test_failed_units_are_still_shown(self):
        text = PI_BOOT.read_text(encoding="utf-8")
        listed = text[text.index("others=$(") :]
        self.assertNotIn("netplan", listed)
        self.assertIn("journalctl -b", listed)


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
