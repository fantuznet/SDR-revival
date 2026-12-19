"""Exercise the actual child launcher against a fake delegated cgroup file tree."""

import errno
import sys
from pathlib import Path

import pytest
from helpers import py, wait_for
from sdrbox.leases import LeaseManager
from sdrbox.supervisor import Supervisor

from sdrbox import stationlimits as limits


@pytest.mark.parametrize(
    "raw",
    [
        None,
        False,
        [],
        {},
        {"bad": 12},
        {"memory_mb": "32"},
        {"cpu_percent": True},
        {"io_weight": 0},
        {"tasks_max": 4097},
        {"memory_mb": 15},
        {"cpu_percent": 6401},
    ],
)
def test_bad_limits(raw):
    with pytest.raises(limits.LimitError):
        limits.parse(raw)


def test_no_limits_preserves_original_command(monkeypatch):
    monkeypatch.setattr(limits, "_reserve", lambda _: pytest.fail("unexpected allocation"))
    scope = limits.Scope(None)
    argv = ["receiver", "a b"]
    assert scope.wrap(argv) is argv
    assert scope.close(pytest.fail)


@pytest.fixture
def delegated(tmp_path, monkeypatch):
    if sys.platform != "linux":
        pytest.skip("Linux cgroup launcher")
    # Scope tests should never send test station names to a host journal.
    monkeypatch.setattr(limits, "socket", FakeJournal())
    root = tmp_path / "sdrbox.service"
    root.mkdir()
    (root / "cgroup.controllers").write_text("cpu memory pids io")
    (root / "cgroup.subtree_control").touch()
    membership = tmp_path / "membership"
    membership.write_text("0::/system.slice/sdrbox.service/controller\n")
    monkeypatch.setattr(limits, "MEMBERSHIP", membership)
    monkeypatch.setattr(limits, "ROOT", root)
    mkdir, rmdir = Path.mkdir, Path.rmdir

    def provision(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.parent == root:
            for name in (
                "cpu.max",
                "memory.max",
                "memory.oom.group",
                "io.weight",
                "pids.max",
                "cgroup.kill",
                "cgroup.procs",
            ):
                (path / name).touch()

    def release(path):
        if path.parent == root:
            for item in path.iterdir():
                item.unlink()
        rmdir(path)

    monkeypatch.setattr(Path, "mkdir", provision)
    monkeypatch.setattr(Path, "rmdir", release)
    return root


def test_concurrent_group_settings_and_slot_reuse(delegated, monkeypatch):
    monkeypatch.setattr(limits, "MAX_SCOPES", 2)
    a = limits.Scope({"memory_mb": 512, "cpu_percent": 175, "io_weight": 90, "tasks_max": 128})
    b = limits.Scope({"memory_mb": 256})
    c = limits.Scope({"cpu_percent": 25})
    a.wrap(["decoder"])
    leaf = delegated / "station-0"
    assert (delegated / "cgroup.subtree_control").read_text() == "+cpu +io +memory +pids"
    assert (leaf / "cpu.max").read_text() == "175000 100000"
    assert (leaf / "memory.max").read_text() == str(512 * 1024**2)
    assert (leaf / "memory.oom.group").read_text() == "1"
    assert (leaf / "io.weight").read_text() == "90"
    assert (leaf / "pids.max").read_text() == "128"
    b.wrap(["other"])
    assert (delegated / "station-1/pids.max").read_text() == "512"
    with pytest.raises(limits.LimitError, match="occupied"):
        c.wrap(["extra"])
    assert a.close(pytest.fail)
    c.wrap(["extra"])
    kill = leaf / "cgroup.kill"
    kill.write_text("")
    a.kill()
    assert kill.read_text() == ""
    c.kill()
    assert kill.read_text() == "1"
    assert b.close(pytest.fail)
    assert c.close(pytest.fail)
    assert not list(delegated.glob("station-*"))


def test_delegation_required(tmp_path, monkeypatch):
    membership = tmp_path / "cgroup"
    membership.write_text("0::/user.slice/controller\n")
    monkeypatch.setattr(limits, "MEMBERSHIP", membership)
    with pytest.raises(limits.LimitError, match="delegation"):
        limits.Scope({"tasks_max": 1}).wrap(["receiver"])


@pytest.mark.fault
@pytest.mark.parametrize("missing", ["controller", "cgroup.kill", "memory.max", "cgroup.procs"])
def test_refuse_to_start_unlimited_decoder(delegated, monkeypatch, missing):
    marker = delegated.parent / "decoder-started"
    reserve = limits._reserve

    def incomplete(settings):
        leaf = reserve(settings)
        (leaf / missing).unlink()
        return leaf

    if missing == "controller":
        (delegated / "cgroup.controllers").write_text("pids")
    else:
        monkeypatch.setattr(limits, "_reserve", incomplete)
    sup = Supervisor(LeaseManager(), backoff=(0.01,))
    job = sup.start(
        "foo",
        "rtl",
        py(f"open({str(marker)!r}, 'w').close()"),
        limits={"memory_mb": 64},
        handover=10,
    )
    try:
        assert wait_for(lambda: job.state == "failed" and not sup.leases.holder("rtl"))
        assert job.limit_error and not job.restart and job.restarts == 0
        assert job.exit_code == limits.LIMIT_FAILURE and not marker.exists()
        assert not list(delegated.glob("station-*"))
        assert job.log
    finally:
        sup.stop_all()


@pytest.mark.fault
@pytest.mark.parametrize("metric", ["memory", "pids"])
def test_exhausted_limit_stops_retries(delegated, metric):
    event = "oom_kill" if metric == "memory" else "max"
    path = delegated / "station-0" / f"{metric}.events"
    cmd = py(f"from pathlib import Path; Path({str(path)!r}).write_text('{event} 1'); exit(3)")
    sup = Supervisor(LeaseManager(), backoff=(0.01,))
    job = sup.start("foo", "rtl", cmd, limits={"memory_mb": 64})
    try:
        assert wait_for(lambda: job.state == "failed" and not sup.leases.holder("rtl"))
        assert job.limit_error and not job.restart and job.restarts == 0
        assert any(f"{metric} budget exhausted" in msg for msg in job.log)
        assert not list(delegated.glob("station-*"))
    finally:
        sup.stop_all()


def test_join_before_decoder_start_and_stop(delegated):
    procs = delegated / "station-0/cgroup.procs"
    cmd = py(
        f"from pathlib import Path; import time; print(Path({str(procs)!r}).read_text(), flush=True); time.sleep(60)"
    )
    sup = Supervisor(LeaseManager())
    job = sup.start("foo", "rtl", cmd, limits={"cpu_percent": 80})
    try:
        assert wait_for(lambda: "0" in job.log)
    finally:
        sup.stop_all()
    assert job.state == "stopped" and not sup.leases.holder("rtl")
    assert not list(delegated.glob("station-*"))


@pytest.mark.fault
def test_never_reuse_or_spin_on_busy_cgroup(delegated, monkeypatch):
    scope = limits.Scope({"cpu_percent": 5})
    scope.wrap(["unused"])
    errors = []
    waits = []

    def busy(_):
        raise OSError(errno.EBUSY, "still occupied")

    monkeypatch.setattr(Path, "rmdir", busy)
    monkeypatch.setattr(limits.time, "sleep", waits.append)
    assert not scope.close(errors.append)
    assert errors and "still occupied" in errors[0]
    assert len(waits) == 20
    assert (delegated / "station-0").is_dir()


class FakeJournal:
    AF_UNIX = 1
    SOCK_DGRAM = 2

    def __init__(self):
        self.messages = []

    def socket(self, family, kind):
        assert family == self.AF_UNIX and kind == self.SOCK_DGRAM
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def setblocking(self, value):
        assert not value

    def sendto(self, data, address):
        assert address == "/run/systemd/journal/socket"
        self.messages.append(data)


def test_journal_is_bounded_and_excludes_decoder_content(delegated):
    station = "receiver\nPRIORITY=0" + "★" * 1000
    scope = limits.Scope({"memory_mb": 256}, station)
    scope.wrap(["decoder", "private"])
    assert scope.close(pytest.fail, 3)
    start, end = limits.socket.messages
    for record in (start, end):
        assert len(record) < 1700
        assert record.count(b"\n") == 1 and b"\nSDRBOX_STATION=receiver%0A" in record
        assert b"private" not in record and b"decoder" not in record
    assert b"prepared station-0" in start and b"retired station-0, exit 3" in end


def test_unavailable_journal_does_not_block_cleanup(delegated, monkeypatch):
    def unavailable(*args):
        raise BlockingIOError()

    monkeypatch.setattr(limits.socket, "sendto", unavailable)
    scope = limits.Scope({"tasks_max": 32}, "receiver")
    scope.wrap(["unused"])
    assert scope.close(pytest.fail)
    assert not list(delegated.glob("station-*"))
