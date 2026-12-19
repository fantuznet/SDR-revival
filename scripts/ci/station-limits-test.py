"""Exercise real cgroup delegation without installing a service or touching a radio."""

import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve()


def probe(unit: str) -> None:
    if not re.fullmatch(r"sdrbox-limits-[0-9a-f]{12}\.service", unit):
        raise ValueError("not a test unit")
    sys.path.insert(0, str(SCRIPT.parents[2] / "sdrbox/src"))
    from sdrbox import stationlimits

    # Only the transient service name differs from the packaged service.
    root = stationlimits.ROOT.with_name(unit)
    stationlimits.ROOT = root
    scope = stationlimits.Scope({"cpu_percent": 50, "memory_mb": 128, "tasks_max": 32})
    child = """
import os, pathlib, subprocess, sys

leaf = pathlib.Path(sys.argv[1])
assert str(os.getpid()) in (leaf / 'cgroup.procs').read_text().split()
assert (leaf / 'cpu.max').read_text().split() == ['50000', '100000']
assert int((leaf / 'memory.max').read_text()) == 128 * 1024**2
assert int((leaf / 'pids.max').read_text()) == 32
# Simulate a helper that outlives its decoder and its process group.
subprocess.Popen(['/usr/bin/sleep', '20'], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""
    leaf = root / "station-0"
    try:
        argv = scope.wrap([sys.executable, "-I", "-c", child, str(leaf)])
        subprocess.run(argv, check=True, timeout=10)
        assert (leaf / "cgroup.procs").read_text().strip()
    finally:
        ok = scope.close(print)
    assert ok and not leaf.exists()
    print("Verified delegated CPU, memory, task limits and child cleanup.")


def main() -> None:
    if os.getuid() == 0 or os.getgid() == 0:
        raise RuntimeError("the station smoke test must run unprivileged")
    if len(sys.argv) == 2:
        probe(sys.argv[1])
        return
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise RuntimeError("run only on a GitHub-hosted Linux runner")
    unit = f"sdrbox-limits-{secrets.token_hex(6)}.service"
    subprocess.run(
        [
            "sudo",
            "-n",
            "/usr/bin/systemd-run",
            "--wait",
            "--pipe",
            "--collect",
            f"--unit={unit}",
            f"--uid={os.getuid()}",
            f"--gid={os.getgid()}",
            "--property=RuntimeMaxSec=30s",
            "--property=TimeoutStopSec=3s",
            "--property=Delegate=cpu memory pids",
            "--property=DelegateSubgroup=controller",
            "--property=NoNewPrivileges=yes",
            "--property=ProtectKernelTunables=yes",
            "--property=ProtectControlGroups=yes",
            f"--property=ReadWritePaths=/sys/fs/cgroup/system.slice/{unit}",
            "/usr/bin/python3",
            "-I",
            "-B",
            str(SCRIPT),
            unit,
        ],
        check=True,
        timeout=45,
    )


if __name__ == "__main__":
    main()
