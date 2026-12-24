import io
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from helpers import next_file_tick

from sdrbox import clean, cli, storage

GB = 10**9


def old(path, hours=5, size=0, text=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        path.write_text(text)
    else:
        path.write_bytes(b"\0" * size)
    t = time.time() - hours * 3600
    os.utime(path, (t, t))
    return path


def recorder():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    run.calls = calls
    return run


@pytest.fixture
def box(tmp_path, monkeypatch):
    data = tmp_path / "srv"
    data.mkdir()
    conf = tmp_path / "sdr-box.conf"
    conf.write_text(f"SDR_DATA={data}\nMIN_FREE_GB=20\n")
    state = tmp_path / "state"
    state.mkdir()
    # Every path is on one test filesystem; "/" counts as the same disk.
    monkeypatch.setattr(clean, "_fs_id", lambda p: 1)
    monkeypatch.setattr(clean.shutil, "which", lambda name: f"/usr/bin/{name}")
    return data, conf, state


def disk(free_gb, total_gb=1000, deleted_frees=None):
    """A fake disk whose free space grows with every deleted byte under ``deleted_frees``."""
    state = {"free": free_gb * GB}

    def free(path):
        extra = 0
        if deleted_frees is not None:
            extra = deleted_frees[0] - sum(
                f.stat().st_size for f in deleted_frees[1].rglob("*") if f.is_file()
            )
        return state["free"] + extra, total_gb * GB

    return free


def test_min_free_is_capped_on_a_small_disk(tmp_path):
    conf = tmp_path / "c"
    conf.write_text("MIN_FREE_GB=20\n")
    assert clean.min_free_bytes(500 * GB, conf) == 20 * GB
    assert clean.min_free_bytes(32 * GB, conf) == int(32 * GB * 0.15)
    conf.write_text("MIN_FREE_GB=oops\n")
    assert clean.min_free_bytes(500 * GB, conf) == 20 * GB


def test_enough_space_touches_nothing(box):
    data, conf, state = box
    rec = old(data / "recordings" / "a.cs16", size=10)
    run = recorder()
    rep = clean.run_clean(data, state, conf, run=run, free=disk(50))
    assert run.calls == [] and rec.exists() and not rep.still_low
    assert json.loads((state / clean.REPORT).read_text())["disks"][0]["min_free"] == 20 * GB


def test_cheap_steps_first_and_stop_when_enough(box):
    data, conf, state = box
    rec = old(data / "recordings" / "a.cs16", size=10)
    calls = {"n": 0}

    def free(path):  # apt-get clean already frees enough
        calls["n"] += 1
        return (5 if calls["n"] == 1 else 30) * GB, 1000 * GB

    run = recorder()
    rep = clean.run_clean(data, state, conf, run=run, free=free)
    assert [c[0] for c in run.calls] == ["apt-get", "docker", "journalctl"]
    assert ["docker", "image", "prune", "-f"] in run.calls  # dangling layers only, never -a
    assert rec.exists() and not rep.still_low


def test_oldest_recordings_go_first_and_protected_ones_stay(box):
    data, conf, state = box
    rec = data / "recordings"
    oldest = old(rec / "st" / "old.sigmf-data", hours=50, size=3000)
    old(rec / "st" / "old.sigmf-meta", hours=50, text=json.dumps({"global": {}}))
    middle = old(data / "iq" / "mid.cs16", hours=20, size=3000)
    newest = old(rec / "st" / "new.cs16", hours=2, size=3000)
    fresh = old(rec / "st" / "now.cs16", hours=0.1, size=3000)  # under an hour: never
    kept = old(rec / "st" / "mark.sigmf-data", hours=90, size=3000)
    old(rec / "st" / "mark.sigmf-meta", hours=90, text=json.dumps({"annotations": [{"x": 1}]}))
    pinned = old(rec / "pin" / "p.sigmf-data", hours=90, size=3000)
    old(rec / "pin" / "p.sigmf-meta", hours=90, text=json.dumps({"global": {"sdrbox:keep": True}}))
    folder_keep = old(rec / "keepme" / "k.cs16", hours=99, size=3000)
    old(rec / "keepme" / ".keep", text="")
    # Need 20 GB, have 20 GB minus 5000 bytes: two oldest deletable groups do it.
    total = sum(f.stat().st_size for f in data.rglob("*") if f.is_file())
    free = disk(20 - 5000 / GB, deleted_frees=(total, data))
    rep = clean.run_clean(data, state, conf, run=recorder(), free=free)
    assert not oldest.exists() and not (rec / "st" / "old.sigmf-meta").exists()
    assert not middle.exists()
    assert newest.exists() and fresh.exists() and kept.exists() and pinned.exists()
    assert folder_keep.exists()
    assert not rep.still_low and rep.freed_bytes >= 5000
    assert any("deleted 3 old recording files" in n for n in rep.notes)


def test_dry_run_deletes_nothing_and_reports_still_low(box):
    data, conf, state = box
    rec = old(data / "recordings" / "a.cs16", hours=9, size=10)
    run = recorder()
    rep = clean.run_clean(data, state, conf, dry_run=True, run=run, free=disk(1))
    assert run.calls == [] and rec.exists()
    assert rep.deleted == [str(rec)] and rep.still_low
    assert not (state / clean.REPORT).exists()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="needs root")
def test_root_owned_files_go_back_to_sdr(box, monkeypatch):
    data, conf, state = box
    monkeypatch.setattr(storage, "owner_ids", lambda: (4242, 4343))
    (state / "context").mkdir()
    (state / "context" / "log.jsonl").write_text("x")
    (data / "tiles").mkdir()
    (data / "tiles" / "1.tile").write_text("x")
    (data / "projects").mkdir()
    (data / "projects" / "mine").write_text("x")  # not sdrbox's folder: left alone
    rep = clean.run_clean(data, state, conf, run=recorder(), free=disk(50))
    for p in (state / "context" / "log.jsonl", data / "tiles" / "1.tile"):
        assert os.stat(p).st_uid == 4242
    assert os.stat(data / "projects" / "mine").st_uid == 0
    assert rep.owners_fixed >= 4


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() != 0 or not clean.backup._secure_dirfd_available(),
    reason="needs root and POSIX dir-fd APIs",
)
def test_hand_back_parent_swap_cannot_chown_outside(tmp_path, monkeypatch):
    top = tmp_path / "owned"
    child = top / "child"
    child.mkdir(parents=True)
    (child / "inside").write_text("inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "inside"
    sentinel.write_text("outside")
    outside_uid = sentinel.stat().st_uid
    parked = top / "child-parked"
    real_open = clean.os.open
    raced = False

    def swap_child(path, flags, *args, **kwargs):
        nonlocal raced
        if path == "child" and kwargs.get("dir_fd") is not None and not raced:
            raced = True
            child.rename(parked)
            child.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(clean.backup, "_secure_dirfd_available", lambda: True)
    monkeypatch.setattr(clean.os, "open", swap_child)
    clean.hand_back([top], 4242, 4343)
    assert sentinel.read_text() == "outside"
    assert sentinel.stat().st_uid == outside_uid
    assert (parked / "inside").stat().st_uid == 0


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() != 0 or not clean.backup._secure_dirfd_available(),
    reason="needs root and POSIX dir-fd APIs",
)
def test_hand_back_does_not_transfer_a_hardlinked_outside_inode(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("root-owned")
    top = tmp_path / "owned"
    top.mkdir()
    os.link(outside, top / "linked")
    clean.hand_back([top], 4242, 4343)
    assert outside.stat().st_uid == 0
    assert (top / "linked").stat().st_uid == 0


@pytest.mark.skipif(not clean.backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_recording_parent_swap_cannot_delete_outside(tmp_path):
    top = tmp_path / "recordings"
    child = top / "child"
    recording = old(child / "old.cs16", hours=10, text="inside")
    refs = clean.candidates([top])
    assert len(refs) == 1 and refs[0][2][0].path == recording
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / recording.name
    sentinel.write_text("outside")
    parked = top / "child-parked"
    child.rename(parked)
    child.symlink_to(outside, target_is_directory=True)
    assert not clean._delete_ref(refs[0][2][0])
    assert sentinel.read_text() == "outside"
    assert (parked / recording.name).read_text() == "inside"


def test_recording_changed_after_candidate_scan_is_not_deleted(tmp_path):
    top = tmp_path / "recordings"
    recording = old(top / "old.cs16", hours=10, text="inside")
    ref = clean.candidates([top])[0][2][0]
    before = recording.stat()
    next_file_tick()
    recording.write_text("beside")  # same byte length
    os.utime(recording, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert not clean._delete_ref(ref)
    assert recording.read_text() == "beside"


def test_recording_scan_has_an_entry_budget(tmp_path, monkeypatch):
    top = tmp_path / "recordings"
    old(top / "one", hours=10, text="1")
    old(top / "two", hours=10, text="2")
    monkeypatch.setattr(clean, "MAX_CLEAN_ENTRIES", 1)
    with pytest.raises(clean.CleanBoundaryError, match="after 1 entries"):
        clean.candidates([top])


@pytest.mark.parametrize(
    "metadata", ["not json", "{broken", "[]", '{"global": ["not", "a", "mapping"]}']
)
def test_corrupt_sigmf_metadata_fails_closed(tmp_path, metadata):
    top = tmp_path / "recordings"
    old(top / "capture.sigmf-data", hours=10, text="samples")
    old(top / "capture.sigmf-meta", hours=10, text=metadata)
    assert clean.candidates([top]) == []


def test_oversized_sigmf_metadata_fails_closed(tmp_path, monkeypatch):
    top = tmp_path / "recordings"
    old(top / "capture.sigmf-data", hours=10, text="samples")
    old(top / "capture.sigmf-meta", hours=10, text='{"global": {}}')
    monkeypatch.setattr(clean, "MAX_SIGMF_METADATA_BYTES", 4)
    assert clean.candidates([top]) == []


def test_cli_needs_root_unless_dry_run(box, monkeypatch):
    data, _conf, state = box
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    out = io.StringIO()
    assert cli.main(["clean", "--data", str(data)], out) == 2
    assert "sudo" in out.getvalue()
    monkeypatch.setattr(clean, "STATE", state)
    out = io.StringIO()
    assert cli.main(["clean", "--last"], out) == 0 and "no clean run yet" in out.getvalue()
    clean.save(clean.Report(notes=["hello"]), state)
    out = io.StringIO()
    cli.main(["clean", "--last"], out)
    assert "hello" in out.getvalue()


def test_cli_still_low_has_its_own_exit_code(box, monkeypatch):
    """3, not 1: sdrbox-clean.service accepts 3 and must still fail on a crash (1)."""
    data, _conf, _state = box
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    low = clean.Report(still_low=[str(data)])
    monkeypatch.setattr(clean, "run_clean", lambda *a, **k: low)
    assert cli.main(["clean", "--data", str(data)], io.StringIO()) == clean.EXIT_STILL_LOW == 3
    monkeypatch.setattr(clean, "run_clean", lambda *a, **k: clean.Report())
    assert cli.main(["clean", "--data", str(data)], io.StringIO()) == 0


@pytest.mark.checkout
def test_clean_unit_accepts_only_the_still_low_exit_code():
    unit = Path(__file__).resolve().parents[2] / "systemd/sdrbox-clean.service"
    lines = unit.read_text().splitlines()
    assert f"SuccessExitStatus={clean.EXIT_STILL_LOW}" in lines
    assert "SuccessExitStatus=1" not in lines


def test_doctor_text_mentions_the_last_run(box, monkeypatch):
    data, _conf, state = box
    monkeypatch.setattr(storage, "data_dir", lambda conf=None: data)
    assert "no `sdrbox clean` run yet" in clean.doctor_text(state)
    clean.save(clean.Report(notes=["journal trimmed"], still_low=["/"]), state)
    text = clean.doctor_text(state)
    assert "journal trimmed" in text and "WARN still low" in text


def test_save_does_not_follow_the_old_predictable_temporary_name(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    (tmp_path / f"{clean.REPORT}.tmp").symlink_to(victim)
    clean.save(clean.Report(notes=["safe"]), tmp_path)
    assert victim.read_text() == "keep me"
    assert json.loads((tmp_path / clean.REPORT).read_text())["notes"] == ["safe"]


def test_save_portable_fallback_does_not_require_fchmod(tmp_path, monkeypatch):
    monkeypatch.setattr(clean.backup, "_secure_dirfd_available", lambda: False)
    monkeypatch.delattr(clean.os, "fchmod", raising=False)
    clean.save(clean.Report(notes=["portable"]), tmp_path)
    assert json.loads((tmp_path / clean.REPORT).read_text())["notes"] == ["portable"]
