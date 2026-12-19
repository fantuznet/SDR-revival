"""Exercise the installed helper under different Unix identities without a booted systemd."""

import os
import pwd
import socket
import subprocess
import tempfile
from pathlib import Path

# Accept one request as systemd would, in the disposable installation container.
# The request is read-only. The archive directory may not exist on a fresh install.
with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
    sock = str(Path(tmp, "archive"))
    listener.bind(sock)
    os.chmod(tmp, 0o711)
    os.chmod(sock, 0o600)
    os.chown(sock, pwd.getpwnam("sdr").pw_uid, -1)
    listener.listen(1)
    listener.settimeout(10)
    client = """from sdrbox import archive_bridge as bridge
import sys
bridge.SOCKET = sys.argv[1]
result = bridge.request("list")
assert set(result) <= {"archives", "more", "truncated"}
assert all(set(row) == {"name","size","mtime"} for row in result["archives"])
"""
    with subprocess.Popen(
        ["runuser", "-u", "sdr", "--", "/usr/bin/python3", "-I", "-c", client, sock]
    ) as reader:
        try:
            with listener.accept()[0] as conn:
                subprocess.run(
                    ["/usr/bin/python3", "-I", "-B", "-m", "sdrbox.archive_bridge"],
                    stdin=conn,
                    check=True,
                    timeout=10,
                )
            assert reader.wait(timeout=10) == 0
        finally:
            if reader.poll() is None:
                reader.kill()
