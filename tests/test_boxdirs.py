import os

import pytest

from sdrdsp import boxdirs

ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
needs_root = pytest.mark.skipif(
    not ROOT or not boxdirs._dirfd_available(), reason="needs root and POSIX dir-fd APIs"
)


@needs_root
def test_root_created_entries_go_back_to_the_folder_owner(tmp_path):
    box = tmp_path / "sdrbox"
    box.mkdir()
    os.chown(box, 4242, 4343)
    (box / "context").mkdir()
    (box / "context" / "log.jsonl").write_text("x")
    mine = box / "kept"
    mine.write_text("y")
    os.chown(mine, 4242, 4343)
    os.symlink("/etc/hostname", box / "link")
    assert boxdirs.hand_back(box) == 2
    for p in (box / "context", box / "context" / "log.jsonl"):
        st = os.lstat(p)
        assert (st.st_uid, st.st_gid) == (4242, 4343)
    assert os.lstat(box / "link").st_uid == 0  # links are left alone
    assert os.stat("/etc/hostname").st_uid == 0


@needs_root
def test_links_to_outside_are_not_followed(tmp_path):
    box = tmp_path / "sdrbox"
    box.mkdir()
    os.chown(box, 4242, 4343)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("root's")
    os.symlink(outside, box / "dir-link")
    assert boxdirs.hand_back(box) == 0
    assert (outside / "secret").stat().st_uid == 0 and outside.stat().st_uid == 0


@needs_root
def test_a_hardlinked_outside_file_is_not_handed_over(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("root-owned")
    box = tmp_path / "sdrbox"
    box.mkdir()
    os.chown(box, 4242, 4343)
    os.link(outside, box / "linked")
    assert boxdirs.hand_back(box) == 0
    assert outside.stat().st_uid == 0


@needs_root
def test_a_folder_swapped_during_the_walk_cannot_redirect_it(tmp_path, monkeypatch):
    box = tmp_path / "sdrbox"
    child = box / "child"
    child.mkdir(parents=True)
    os.chown(box, 4242, 4343)
    (child / "inside").write_text("inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "inside"
    sentinel.write_text("outside")
    parked = box / "child-parked"
    real_open = os.open
    raced = False

    def swap_child(path, flags, *args, **kwargs):
        nonlocal raced
        if path == "child" and kwargs.get("dir_fd") is not None and not raced:
            raced = True
            child.rename(parked)
            child.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(boxdirs, "_dirfd_available", lambda: True)
    monkeypatch.setattr(boxdirs.os, "open", swap_child)
    boxdirs.hand_back(box)
    assert raced
    assert sentinel.stat().st_uid == 0 and sentinel.read_text() == "outside"


@needs_root
def test_a_linked_box_path_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    os.chown(real, 4242, 4343)
    (real / "cache").write_text("x")
    os.symlink(real, tmp_path / "sdrbox")
    assert boxdirs.hand_back(tmp_path / "sdrbox") == 0
    assert (real / "cache").stat().st_uid == 0


def _fake_root(monkeypatch):
    """Run the walk unprivileged: pretend to be root and record the chowns."""
    calls = []
    monkeypatch.setattr(boxdirs.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(boxdirs.os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)))
    return calls


@pytest.mark.skipif(not boxdirs._dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_walk_hands_back_and_budgets_stop_it(tmp_path, monkeypatch):
    """Runs as any user: pretend to be root, see the box as owned by 4242 and
    everything in it as root's, and record the chowns instead of making them."""
    calls = _fake_root(monkeypatch)
    box = tmp_path / "sdrbox"
    (box / "sub").mkdir(parents=True)
    for i in range(4):
        (box / f"f{i}").write_text("x")
    box_ino = box.stat().st_ino
    real_fstat = os.fstat

    def fstat(fd):
        st = real_fstat(fd)
        uid, gid = (4242, 4343) if st.st_ino == box_ino else (0, 0)
        return os.stat_result((*st[:4], uid, gid, *st[6:]))

    monkeypatch.setattr(boxdirs.os, "fstat", fstat)
    assert boxdirs.hand_back(box) == 5 and calls == [(4242, 4343)] * 5
    monkeypatch.setattr(boxdirs, "MAX_ENTRIES", 2)
    calls.clear()
    assert boxdirs.hand_back(box) == 0 and calls == []
    monkeypatch.setattr(boxdirs, "MAX_ENTRIES", 100)
    monkeypatch.setattr(boxdirs, "MAX_DEPTH", 0)
    calls.clear()
    assert boxdirs.hand_back(box) == 4  # the files before sub/; sub/ is too deep


def test_nothing_happens_for_a_normal_user_or_a_root_owned_box(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    assert boxdirs.hand_back(tmp_path) == 0
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    if os.stat(tmp_path).st_uid == 0:
        assert boxdirs.hand_back(tmp_path) == 0
    assert boxdirs.hand_back(tmp_path / "missing") == 0


def test_no_dirfd_support_means_no_walk(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(boxdirs, "_dirfd_available", lambda: False)
    assert boxdirs.hand_back(tmp_path) == 0
