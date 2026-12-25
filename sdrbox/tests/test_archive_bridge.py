"""Systemd-like local connection, root-only archive policy and failure behavior."""

import json
import os
import socket
import sys
import threading
from types import SimpleNamespace

import pytest

from sdrbox import archive_bridge as bridge
from sdrbox import backup, system

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="systemd Unix socket service")


@pytest.fixture
def folder(monkeypatch, tmp_path):
    folder = tmp_path / "backup"
    secret = tmp_path / "token"
    secret.write_text("private material")
    monkeypatch.setattr(bridge, "ROOT_UID", os.getuid())
    monkeypatch.setattr(bridge, "ARCHIVES", folder)
    monkeypatch.setattr(bridge, "SOCKET", tmp_path / "local.sock")
    monkeypatch.setattr(bridge, "MAX_FILE", 64)
    monkeypatch.setattr(backup, "default_items", lambda _: [backup.Item("token", secret, "file")])
    return folder


def test_private_round_trip_and_retention(folder):
    assert bridge.dispatch(b"list ") == {"archives": []}
    assert bridge.dispatch(b"backup ") == {"name": bridge.LATEST, "included": 1, "omitted": 0}
    latest = folder / bridge.LATEST
    assert latest.stat().st_mode & 0o777 == 0o600
    [row] = bridge.dispatch(b"list ")["archives"]
    assert row["name"] == bridge.LATEST and row["size"] > 0
    assert bridge.dispatch(f"verify {latest.name}".encode()) == {"name": latest.name, "whole": True}
    assert bridge.dispatch(f"plan {latest.name}".encode()) == {"name": latest.name, "count": 1}
    with pytest.raises(bridge.Refused, match="five minutes"):
        bridge.dispatch(b"backup ")
    older = folder / "sdrbox-backup-older.tar.gz"
    older.touch()
    os.utime(older, (1, 1))
    current = folder / "sdrbox-backup-weekly.tar.gz"
    current.touch()
    assert backup.prune(folder, 1) == [older]
    assert latest.exists() and current.exists()


def test_preserves_last_good_copy_on_failure(folder, monkeypatch):
    bridge.dispatch(b"backup ")
    current = folder / bridge.LATEST
    saved = current.read_bytes()
    os.utime(current, (1, 1))
    orphan = folder / ("." + bridge.LATEST + ".sdrbox-restore-" + "a" * 24)
    orphan.touch(mode=0o600)
    monkeypatch.setattr(backup, "verify", lambda _: ["incomplete"])
    with pytest.raises(backup.RestoreError, match="verification"):
        bridge.dispatch(b"backup ")
    assert current.read_bytes() == saved and not orphan.exists()
    monkeypatch.setattr(bridge.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(bridge.Refused, match="free"):
        bridge.dispatch(b"backup ")
    assert current.read_bytes() == saved


def test_permissions_and_single_writer(folder):
    import fcntl

    folder.mkdir()
    folder.chmod(0o750)  # a umask of 002 would make it group-writable
    path = folder / bridge.LATEST
    path.touch()
    path.chmod(0o644)
    with pytest.raises(bridge.Refused, match="private"):
        bridge.dispatch(f"verify {path.name}".encode())
    link = folder / "sdrbox-backup-link.tar.gz"
    link.symlink_to(path)
    with pytest.raises(bridge.Refused, match="private"):
        bridge.dispatch(f"plan {link.name}".encode())
    with (folder.parent / ".sdrbox.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(bridge.Refused, match="running"):
            bridge.dispatch(b"backup ")
    folder.chmod(0o770)
    with pytest.raises(bridge.Refused, match="folder"):
        bridge.dispatch(b"list ")


@pytest.mark.parametrize(
    "request_data", [b"restore x", b"backup /tmp", b"list *", b"verify ../x", b"plan ", b""]
)
def test_fixed_vocabulary(folder, request_data):
    with pytest.raises(bridge.Refused):
        bridge.dispatch(request_data)
    assert not folder.exists()


def test_local_socket_and_peer_identity(folder, monkeypatch):
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(bridge.SOCKET))
        listener.listen()
        listener.settimeout(3)

        def respond():
            with listener.accept()[0] as conn:
                bridge.serve(conn, os.getuid())

        worker = threading.Thread(target=respond)
        worker.start()
        assert bridge.request("list") == {"archives": []}
        worker.join(4)
        assert not worker.is_alive()
        monkeypatch.setattr(bridge, "ROOT_UID", os.getuid() + 1)
        with pytest.raises(bridge.Refused, match="unavailable"):
            bridge.request("list")
    sock, peer = socket.socketpair()
    with sock, peer:
        bridge.serve(sock, os.getuid() + 1)


def test_protocol_limits_and_redacted_error(folder, monkeypatch):
    def fail():
        raise OSError("private material")

    monkeypatch.setattr(bridge, "_make", fail)
    for raw in (b"backup ", b"x" * (bridge.MAX_REQUEST + 1), b"\xff"):
        client, server = socket.socketpair()
        with client, server:
            client.sendall(raw)
            client.shutdown(socket.SHUT_WR)
            bridge.serve(server, os.getuid())
            result = json.loads(client.recv(2048))
            assert set(result) == {"error"} and "private material" not in result["error"]


def test_service_requires_token_edit_and_default_paths(folder):
    args = SimpleNamespace(config=bridge.CONFIG, allow_edit=True, token_set=True)

    def extension(**changes):
        return system.SystemExtension(SimpleNamespace(**(vars(args) | changes)), None, None)

    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(bridge.SOCKET))
        assert extension().private_service()
        for changes in (
            {"simulate": "demo"},
            {"token_set": False},
            {"allow_edit": False},
            {"config": "local.yaml"},
            {"archive_dir": str(folder)},
        ):
            assert not extension(**changes).private_service()
