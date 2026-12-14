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
BASH = shutil.which("bash")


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
