"""Exercise installed archive operations as root and sdr, without a booted systemd."""

import json
import os
import pwd
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from sdrbox import archive_bridge as bridge
from sdrbox import backup

PYTHON = ["/usr/bin/python3", "-I", "-B"]
INTERRUPTED = 42

# The sdr account need not be able to read the CI checkout.
CLIENT = """
import json, os, sys
from sdrbox import archive_bridge as bridge

bridge.SOCKET, latest, op, name = sys.argv[1:]
assert os.geteuid() != 0 and not os.access(latest, os.R_OK)
try:
    print(json.dumps(bridge.request(op, name)))
except bridge.Refused as exc:
    print(json.dumps({"error": str(exc)}))
"""


def worker(root: Path, interrupt: bool) -> None:
    # Only synthetic input and a private scratch folder. Keep these substitutions
    # here in the test process, never in the installed service or its protocol.
    bridge.CONFIG = root / "input" / "stations.yaml"
    bridge.ARCHIVES = root / "archives"
    bridge.MAX_FILE = 1024**2  # scale the space reserve for this tiny fixture
    backup.default_items = lambda config: [backup.Item("sdrbox-etc", config.parent, "dir")]
    if interrupt:
        # Exit after the staged archive was flushed, before it can be published.
        backup.verify = lambda _: os._exit(INTERRUPTED)
    with socket.socket(fileno=0) as conn:
        bridge.serve(conn, pwd.getpwnam("sdr").pw_uid, isolated=True)


def exercise(root: Path, listener: socket.socket) -> None:
    path = root / "socket"
    listener.bind(str(path))
    root.chmod(0o711)
    path.chmod(0o600)
    os.chown(path, pwd.getpwnam("sdr").pw_uid, -1)
    listener.listen(1)
    listener.settimeout(10)
    latest = root / "archives" / bridge.LATEST
    config = root / "input" / "stations.yaml"
    config.parent.mkdir(mode=0o700)
    config.write_text("devices: {}\nstations: {}\n")
    (config.parent / "example.key").write_text("synthetic private file")

    def request(op: str, name: str = "", *, interrupt: bool = False) -> dict:
        client = ["runuser", "-u", "sdr", "--", *PYTHON, "-c", CLIENT, path, latest, op, name]
        # Exercise the exact installed module entry point on an oversized
        # request, rejected before dispatch or any access to production paths.
        if len(op) >= bridge.MAX_REQUEST:
            command = [*PYTHON, "-m", "sdrbox.archive_bridge"]
        else:
            command = [*PYTHON, __file__, root, "interrupt" if interrupt else "serve"]
        with subprocess.Popen(client, stdout=subprocess.PIPE) as reader:
            try:
                with listener.accept()[0] as conn:
                    proc = subprocess.run(command, stdin=conn, timeout=10)
                assert proc.returncode == (INTERRUPTED if interrupt else 0)
                stdout, _ = reader.communicate(timeout=10)
                assert reader.returncode == 0
                return json.loads(stdout)
            finally:
                if reader.poll() is None:
                    reader.kill()

    # request() adds a space, putting this one byte over the limit.
    assert request("x" * bridge.MAX_REQUEST) == {"error": "Backup message exceeds its size limit."}
    assert request("list") == {"archives": []}
    created = {"name": latest.name, "included": 1, "omitted": 0}
    assert request("backup") == created
    info = latest.stat()
    assert info.st_uid == 0 and info.st_mode & 0o777 == 0o600
    assert latest.parent.stat().st_mode & 0o777 == 0o700
    listing = request("list")
    assert set(listing) <= {"archives", "more", "truncated"}
    assert listing["archives"] == [
        {"name": latest.name, "size": info.st_size, "mtime": info.st_mtime}
    ]
    whole = {"name": latest.name, "whole": True}
    assert request("verify", latest.name) == whole
    config.write_text("changed after backup")
    assert request("plan", latest.name) == {"name": latest.name, "count": 2}
    for op, name in (("restore", latest.name), ("backup", "elsewhere"), ("plan", "../other")):
        assert request(op, name) == {"error": "Invalid backup request."}
    assert config.read_text() == "changed after backup"
    assert "five minutes" in request("backup")["error"]

    # Force a fresh attempt without sleeping. Losing the worker must leave the
    # previous snapshot intact, release the lock and permit a clean replacement.
    original = latest.read_bytes()
    os.utime(latest, (1, 1))
    assert request("backup", interrupt=True) == {"error": bridge.UNAVAILABLE}
    assert latest.read_bytes() == original
    assert request("verify", latest.name) == whole
    assert request("backup") == created
    assert latest.read_bytes() != original
    assert list(latest.parent.iterdir()) == [latest]
    assert request("verify", latest.name) == whole


if __name__ == "__main__":
    if len(sys.argv) == 3:
        worker(Path(sys.argv[1]), sys.argv[2] == "interrupt")
    else:
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            exercise(Path(tmp), listener)
