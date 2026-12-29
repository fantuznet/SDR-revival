"""Exercise live image safety checks in Bash with no devices, mounts or root."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIVE = (ROOT / "image/live/sdrbox-live.sh").read_text(encoding="utf-8").split('\ncmd="')[0]
BUILD = (ROOT / "image/build-live.sh").read_text(encoding="utf-8")
INSTALLER = (ROOT / "image/build-iso.sh").read_text(encoding="utf-8")
BASH = shutil.which("bash")


class ImageWorkflows(unittest.TestCase):
    def test_public_images_never_use_personal_credentials(self):
        workflows = ROOT / ".github/workflows"
        installer = (workflows / "image.yml").read_text(encoding="utf-8")
        pi = (workflows / "pi-image.yml").read_text(encoding="utf-8")
        live = (workflows / "live-image.yml").read_text(encoding="utf-8")
        for workflow in (installer, pi, live):
            self.assertNotIn("SDRBOX_IMAGE_PASSWORD_HASH", workflow)
            self.assertNotIn("SDRBOX_IMAGE_SSH_KEY", workflow)
        self.assertNotIn("upload-artifact", installer)
        self.assertNotIn("release upload", installer)
        self.assertIn("openssl rand", installer)
        self.assertIn("--first-boot-credentials", pi)


@unittest.skipUnless(BASH, "Bash required")
class LiveSafety(unittest.TestCase):
    def shell(self, script, *, ok=False, source=LIVE):
        with tempfile.TemporaryDirectory() as work:
            (Path(work) / "check.sh").write_text(
                source + "\n" + script, encoding="utf-8", newline="\n"
            )
            result = subprocess.run(
                [BASH, "--noprofile", "--norc", "check.sh"],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=15,
            )
        logs = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, ok, logs)
        self.assertNotIn("UNSAFE", logs)
        return logs

    def test_release_rejects_wrong_commit_missing_image_or_bad_checksum(self):
        for kind, names in (
            ("pi", ["pi-raspios-13-arm64.img.xz", "pi-ubuntu-26.04-arm64.img.xz"]),
            (
                "live",
                [
                    f"live-{d}-test-{a}.iso"
                    for d in ("debian", "ubuntu")
                    for a in ("amd64", "arm64")
                ],
            ),
        ):
            workflow = (ROOT / f".github/workflows/{kind}-image.yml").read_text(encoding="utf-8")
            start = workflow.index("tag_sha=$(")
            checks = workflow[start : workflow.index("          cd ..", start)]
            setup = (
                """
                set -eu
                git() {
                    [[ $1 == fetch ]] && return 0
                    if [[ $1 == rev-parse && $2 == HEAD* ]]; then
                        echo "$GITHUB_SHA"
                    else
                        echo tagged
                    fi
                }
                gh() { [[ $1 == api ]] && echo tagged; }
                python3() { :; }
                GITHUB_SHA=tagged GH_REPO=test/repo RELEASE_TAG=v0.7.0
                GITHUB_WORKFLOW=Release GITHUB_EVENT_NAME=workflow_dispatch  # by Start release
                mkdir images
                cd images
                for f in """
                + " ".join("sdr-box-test-" + name for name in names)
                + """; do
                    echo data > "$f"
                    sha256sum "$f" > "$f.sha256"
                done
                cd ..
            """
            )
            self.shell(checks, source=setup, ok=True)
            for change in (
                "GITHUB_SHA=unrelated",
                'mv "images/$f" missing',
                'echo corrupt > "images/$f"',
            ):
                self.shell(change + "\n" + checks, source=setup)

    def test_debian_default_preserves_disk_prompts(self):
        prompts = (
            "partman-lvm/device_remove_lvm",
            "partman-md/device_remove_md",
            "partman-lvm/confirm",
            "partman-lvm/confirm_nooverwrite",
            "partman-partitioning/confirm_write_new_label",
            "partman/confirm",
            "partman/confirm_nooverwrite",
        )
        for extra in ([], ["--no-confirm"]):
            with tempfile.TemporaryDirectory() as work:
                subprocess.run(
                    [BASH, "image/build-iso.sh", "debian", "--render-only", work, *extra],
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                preseed = (Path(work) / "preseed.cfg").read_text(encoding="utf-8")
                for question in prompts:
                    self.assertEqual(f"d-i {question} boolean true" in preseed, bool(extra))

    def test_installer_replaces_old_countdown_and_waits_for_selection(self):
        function = INSTALLER[INSTALLER.index("add_grub_entry()") : INSTALLER.index('\nTIMEOUT=""')]
        self.shell(
            """
            BOOT_LABEL="Test installer"
            printf 'set timeout=30\\n  set default=2\\nmenuentry "Original" {}\\n' > grub.cfg
            add_grub_entry grub.cfg linux initrd ""
            [[ $(grep -E '^[[:space:]]*set timeout=' grub.cfg) == 'set timeout=-1' ]]
            [[ $(grep -E '^[[:space:]]*set default=' grub.cfg) == 'set default=0' ]]
            grep -q '^menuentry "Test installer"' grub.cfg
            grep -q '^menuentry "Original"' grub.cfg
            add_grub_entry grub.cfg linux initrd 5
            [[ $(grep -E '^[[:space:]]*set timeout=' grub.cfg) == 'set timeout=5' ]]
            """,
            source="set -eu\n" + function,
            ok=True,
        )

    def test_credentials_only_from_boot_medium(self):
        self.shell(
            """
            udevadm() { :; }
            medium_disk() { echo /dev/vda; }
            blkid() { echo /dev/vdb3; }
            mount() { echo UNSAFE; }
            read_credentials
        """,
            ok=True,
        )

    def test_failure_stops_install_even_from_wrapper(self):
        log = self.shell("""
            need_root() { :; }
            install_main() { echo entered; false; echo UNSAFE; }
            cmd_install --hostname test --no-reboot
        """)
        self.assertIn("entered", log)

    def test_explicit_profile_must_verify_and_apply(self):
        log = self.shell("""
            need_root() { :; }
            install_main() { echo UNSAFE; }
            sdrbox() { [[ "$1" == profile && "$2" == show ]]; }
            touch profile
            cmd_install --profile profile --hostname test --no-reboot
        """)
        self.assertIn("integrity check failed", log)
        log = self.shell("""
            INSTALL_TEMP=. PROFILE=profile KEEP_HOSTNAME=0
            sdrbox() { return 1; }
            install_profile
        """)
        self.assertIn("failed to apply", log)

    def test_credentials(self):
        self.shell("read_password_file absent")
        self.shell("touch empty; read_password_file empty")
        self.shell("printf '  \\r\\n' > blank; read_password_file blank")
        self.shell("valid_key 'ssh-ed25519 AAAA broken'")
        self.shell("printf test > pw; [[ $(read_password_file pw) == test ]]", ok=True)

    def test_target_probe_fails_closed(self):
        self.shell("check_install_disk /dev/fake /dev/fake")
        self.shell('lsblk() { return 1; }; check_install_disk /dev/fake ""')
        for tree in ("", "disk\\npart /", "disk\\npart [SWAP]", "disk\\npart\\nlvm"):
            self.shell(
                'lsblk() { if [[ "$3" != LABEL ]]; then printf "%b" "' + tree + '"; fi; }\n'
                'check_install_disk /dev/fake ""'
            )
        self.shell(
            'lsblk() { if [[ "$3" != LABEL ]]; then printf "disk \\npart "; fi; }\n'
            'check_install_disk /dev/fake ""',
            ok=True,
        )

    def test_selftest_that_runs_too_long_says_so_and_powers_off(self):
        self.shell(
            """
            systemctl() { echo "systemctl $*" >> calls; }
            printf 'boot=live sdrbox.selftest=install-efi sdrbox.selftest-limit=1\\n' > cmdline
            step=install-efi out=console
            selftest_limit cmdline; wait
            grep -qx 'SDRBOX-SELFTEST install-efi: FAIL (still running 1 s after the start of the system)' console
            grep -qx 'systemctl --no-block poweroff' calls
            """,
            ok=True,
        )

    def test_selftest_without_a_limit_runs_on(self):
        self.shell(
            """
            systemctl() { echo "UNSAFE $*"; }
            printf 'boot=live sdrbox.selftest=boot\\n' > cmdline
            step=boot out=console
            selftest_limit cmdline; wait
            [[ ! -e console ]]
            """,
            ok=True,
        )

    def test_failed_unit_snapshot_and_reason_survive_shutdown_noise(self):
        script = (ROOT / "scripts/ci/live-boot-test.sh").read_text(encoding="utf-8")
        start = script.index("selftest() {")
        report = script[start : script.index("\n}\n", start) + 3]
        logs = self.shell(
            report
            + """
            W=. SLOW=3 CONSOLE=ttyAMA0
            timeout() { shift 3; "$@"; }
            systemctl() {
                if [[ $1 == --failed ]]; then
                    echo called >> snapshots
                    for n in {1..30}; do echo "other-$n.service failed"; done
                    echo '  sdr-firstboot.service failed'
                    echo 'ssh.socket failed'
                elif [[ $1 == show && $* == *'-- sdr-firstboot.service ssh.socket' ]]; then
                    echo Id=sdr-firstboot.service
                    echo Result=timeout
                else echo UNSAFE; fi
            }
            vm() {
                {
                    printf '\\033[0m[  12.125] sdrbox-live[878]:   sdrbox: status\\r\\n'
                    echo '  ssh: status'
                    echo '[  12.125] sdrbox-live[878]:   unit result: Result=exit-code'
                    echo '[  12.125] other[878]:   ssh: UNSAFE'
                    printf '  unit result: %02000dUNSAFE\\n' 0
                    if selftest_units; then echo UNSAFE; fi
                    echo 'SDRBOX-SELFTEST boot: FAIL'
                    for n in {1..80}; do echo 'shutdown'; done
                } > "$W/$1.log"
            }
            ok() { echo UNSAFE; }
            bad() { echo "failed $*"; }
            selftest boot ""
            [[ $(wc -l <snapshots) == 1 ]]
            """,
            ok=True,
        )
        self.assertEqual(logs.count("failed unit: other-"), 16)
        self.assertIn("  unit result: " + "0" * 1009 + "\n", logs)
        for line in (
            "failed unit: sdr-firstboot.service",
            "failed unit: ssh.socket",
            "unit result: Result=timeout",
            "unit result: Result=exit-code",
            "sdrbox: status",
            "ssh: status",
            "failed boot",
        ):
            self.assertIn(line, logs)

    def test_live_report_requires_a_complete_pass_without_a_conflicting_failure(self):
        script = (ROOT / "scripts/ci/live-boot-test.sh").read_text(encoding="utf-8")
        start = script.index("selftest() {")
        report = script[start : script.index("\n}\n", start) + 3]
        self.shell(
            report
            + r"""
            W=. SLOW=3 CONSOLE=ttyAMA0
            vm() { printf '%b\n' "$serial" > "$W/$1.log"; }
            ok() { actual=pass; }
            bad() { actual=fail; }
            # Ubuntu amd64 can reset the terminal just before the marker.
            reset='\033[!p\033]104\033\0134\033[0m\033[?7h\033[1G\033[0J\033[6n\033[32766;32766H\033[6n'
            for serial in 'SDRBOX-SELFTEST boot: PASS\r\nSDRBOX-SELFTEST boot: PASS\r' \
                "$reset"'SDRBOX-SELFTEST boot: PASS\r' \
                '[    9.497082] sdrbox-live[1222]: SDRBOX-SELFTEST boot: PASS\r'; do
                actual=""
                selftest boot ""
                [[ "$actual" == pass ]]
            done
            for serial in 'SDRBOX-SELFTEST boot: PASSING' 'SDRBOX-SELFTEST toram: PASS' \
                "$reset"'SDRBOX-SELFTEST boot: PASSING' \
                '[    9.497082] other[1222]: SDRBOX-SELFTEST boot: PASS' \
                "$reset"'SDRBOX-SELFTEST boot: PASS\r\n[ 10.0] sdrbox-live[1]: SDRBOX-SELFTEST boot: FAIL' \
                '\033[0mextra SDRBOX-SELFTEST boot: PASS' \
                '\033]104\033XSDRBOX-SELFTEST boot: PASS' \
                '  sdrbox: SDRBOX-SELFTEST boot: PASS' \
                'SDRBOX-SELFTEST boot: FAIL (timeout)\r\nSDRBOX-SELFTEST boot: PASS\r' \
                'SDRBOX-SELFTEST boot: PASS\r\nSDRBOX-SELFTEST boot: FAIL (timeout)\r'; do
                actual=""
                selftest boot ""
                [[ "$actual" == fail ]]
            done
            """,
            ok=True,
        )

    def test_unrelated_unit_does_not_fail_boot_but_query_error_does(self):
        self.shell('timeout() { echo "other.service failed"; }; selftest_units', ok=True)
        logs = self.shell("timeout() { return 124; }; selftest_units")
        self.assertIn("FAIL could not list failed units", logs)

    def test_the_boot_test_sets_the_only_limit(self):
        unit = (ROOT / "image/live/files/sdr-live-selftest.service").read_text(encoding="utf-8")
        script = (ROOT / "scripts/ci/live-boot-test.sh").read_text(encoding="utf-8")
        self.assertIn("\nTimeoutStartSec=infinity\n", unit)
        self.assertIn("sdrbox.selftest-limit=", script)

    def test_data_and_persistence_disks_are_never_targets(self):
        for label in ("SDRBOX-DATA", "persistence", "SDRBOX_LIVE", "SDRBOXCFG"):
            self.shell(
                'lsblk() { if [[ "$3" == LABEL ]]; then printf "\\n' + label + '\\n"; '
                'else printf "disk \\npart "; fi; }\n'
                'check_install_disk /dev/fake ""'
            )

    def test_target_size_fails_closed(self):
        size = "min_install_bytes() { echo 8589934592; }\n"
        self.shell(size + "check_install_size /dev/does-not-exist")
        for bytes_ in ("", "x", "1000"):
            self.shell(
                size + 'cat() { echo 0; }; blockdev() { echo "' + bytes_ + '"; }\n'
                "check_install_size /dev/fake"
            )
        self.shell(
            size
            + "cat() { echo 1; }; blockdev() { echo 9999999999; }\ncheck_install_size /dev/fake"
        )
        self.shell(
            size
            + "cat() { echo 0; }; blockdev() { echo 9999999999; }\ncheck_install_size /dev/fake",
            ok=True,
        )

    def test_installer_never_offers_the_boot_stick(self):
        logs = self.shell(
            """
            live_media_disks() { echo /dev/sdb; }
            min_install_bytes() { echo 100; }
            lsblk() {
              case "$*" in
                "-dpno NAME,TYPE -e 1,7,11") printf '/dev/sda disk\\n/dev/sdb disk\\n/dev/zram0 disk\\n' ;;
                *LABEL*) ;;
                *) echo x ;;
              esac
            }
            cat() { echo 0; }
            blockdev() { echo 1000; }
            wipefs() { :; }
            install_candidates
            """,
            ok=True,
        )
        self.assertIn("/dev/sda|", logs)
        self.assertNotIn("/dev/sdb", logs)
        self.assertNotIn("zram", logs)

    def test_persistence_requires_live_markers_and_exact_new_partition(self):
        self.shell("""
            blockdev() { echo 512; }
            blkid() { if [[ "$4" == PTTYPE ]]; then echo dos; else echo MYDATA; fi; }
            check_live_layout /dev/fake
        """)
        probes = """
            lsblk() { if [[ "$2" == PKNAME ]]; then echo fake; else echo 2048; fi; }
            blockdev() { echo 5000; }
        """
        self.shell(probes + "check_new_partition /dev/fake4 /dev/fake 2048 5000", ok=True)
        self.shell(probes + "check_new_partition /dev/fake4 /dev/fake 2049 5000")
        self.shell(probes + "check_new_partition /dev/fake4 /dev/fake 2048 5001")
        self.shell(probes + "check_new_partition /dev/fake4 /dev/other 2048 5000")

    def test_system_mount_not_a_persistence_target(self):
        for mount in ("/", "/boot/efi", "/run/live/medium"):
            self.shell("check_file_destination . " + mount)

    @unittest.skipIf(os.name == "nt", "Git Bash can emulate symlinks by copying")
    def test_symlink_persistence_refused(self):
        self.shell("ln -s absent persistence; check_file_destination . .")
        self.shell("mkdir target; ln -s target link; check_file_destination link target")

    def test_work_parent_survives_failed_build(self):
        setup = BUILD[BUILD.index("WORK_PARENT=") : BUILD.index("trap cleanup EXIT")]
        self.shell(
            """
            mkdir scratch
            touch scratch/previous.iso
            WORK=scratch OUT_DIR=out KEEP_WORK=0
            """
            + setup
            + """
            cleanup
            [[ -f scratch/previous.iso && ! -e "$WORK" ]]
            """,
            source="set -eu",
            ok=True,
        )
