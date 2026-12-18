import json
import os
import stat
from types import SimpleNamespace

import pytest

from sdrbox import fileio


def _fake_stat(**changes):
    values = {
        "st_mode": stat.S_IFREG | 0o600,
        "st_dev": 7,
        "st_ino": 11,
        "st_size": 20,
        "st_mtime_ns": 30,
        "st_ctime_ns": 40,
        "st_birthtime_ns": 10,
        "st_nlink": 1,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_windows_path_and_descriptor_stats_use_their_shared_identity(monkeypatch):
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    path_view = _fake_stat(st_ctime_ns=10)
    handle_view = _fake_stat(st_ctime_ns=99)

    # CPython 3.12 intentionally reports birth time through pathname ctime,
    # but the NTFS change time through descriptor ctime.
    assert fileio._same_open_target(path_view, handle_view)
    assert not fileio._same_open_target(path_view, _fake_stat(st_ctime_ns=99, st_birthtime_ns=12))
    # Two descriptor snapshots still retain the stronger change-time check.
    assert not fileio._same_file(handle_view, _fake_stat(st_ctime_ns=100))


@pytest.mark.skipif(os.name != "nt", reason="Windows native handle semantics")
def test_windows_open_handles_support_pinned_atomic_replacement(tmp_path):
    path = tmp_path / "state.json"
    path.write_bytes(b"old")
    replacement = tmp_path / "replacement.json"
    replacement.write_bytes(b"new")

    fd = fileio.open_readonly_shared(path, delete_access=True)
    replacement_fd = fileio.open_readonly_shared(replacement, delete_access=True)
    try:
        fileio.rename_open_file(replacement_fd, path, replace=True)
        assert path.read_bytes() == b"new"
        assert os.read(fd, 3) == b"old"
    finally:
        os.close(replacement_fd)
        os.close(fd)


@pytest.mark.skipif(os.name != "nt", reason="Windows native handle semantics")
def test_windows_change_token_and_exact_handle_deletion(tmp_path):
    path = tmp_path / "recording.bin"
    path.write_bytes(b"before")
    original = path.stat()
    fd = fileio.open_readonly_shared(path)
    try:
        before = fileio.descriptor_change_token(fd)
        path.write_bytes(b"beside")  # same size
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        assert fileio.descriptor_change_token(fd) != before
    finally:
        os.close(fd)

    fd = fileio.open_readonly_shared(path, delete_access=True)
    try:
        with pytest.raises(OSError):
            path.write_bytes(b"writer")
        staged = tmp_path / ".recording.bin.delete"
        fileio.rename_open_file(fd, staged)
        assert not path.exists() and staged.exists()
        fileio.delete_open_file(fd)
        assert not staged.exists()
    finally:
        os.close(fd)


def test_bounded_json_object_returns_pinned_identity(tmp_path):
    path = tmp_path / "decoder.json"
    path.write_text(json.dumps({"aircraft": [{"hex": "abc"}]}))

    value, identity = fileio.read_json_object(path, 1024)

    assert value == {"aircraft": [{"hex": "abc"}]}
    assert identity.st_ino == path.stat().st_ino


@pytest.mark.parametrize(
    "payload",
    [b"{broken", b'"not an object"', b'{"value":"\xff"}'],
)
def test_bounded_json_rejects_malformed_nonobject_and_invalid_utf8(tmp_path, payload):
    path = tmp_path / "decoder.json"
    path.write_bytes(payload)

    with pytest.raises(fileio.FileBoundaryError):
        fileio.read_json_object(path, 1024)


def test_regular_reader_rejects_sparse_oversize_and_symlink(tmp_path):
    huge = tmp_path / "huge.json"
    with huge.open("wb") as fh:
        fh.seek(1024 * 1024 * 1024)
        fh.write(b"}")
    with pytest.raises(fileio.FileBoundaryError, match="exceeds"):
        fileio.read_regular_bytes(huge, 1024)

    target = tmp_path / "target.json"
    target.write_text("{}")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable on this platform")
    with pytest.raises(fileio.FileBoundaryError, match="regular file"):
        fileio.read_regular_bytes(link, 1024)


@pytest.mark.skipif(not fileio.dirfd_available(), reason="POSIX dirfd APIs are unavailable")
def test_regular_reader_parent_swap_stays_on_held_directory(tmp_path, monkeypatch):
    parent = tmp_path / "decoder"
    parent.mkdir()
    source = parent / "state.json"
    source.write_bytes(b"inside")
    parked = tmp_path / "parked"
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / source.name
    victim.write_bytes(b"outside")
    real_open = fileio.os.open
    swapped = False

    def race_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal swapped
        if path == source.name and dir_fd is not None and not swapped:
            swapped = True
            parent.rename(parked)
            parent.symlink_to(outside, target_is_directory=True)
        if dir_fd is None:
            return real_open(path, flags, mode)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(fileio.os, "open", race_open)
    assert fileio.read_regular_bytes(source, 64).data == b"inside"
    assert victim.read_bytes() == b"outside"


@pytest.mark.skipif(not fileio.dirfd_available(), reason="POSIX dirfd APIs are unavailable")
def test_regular_reader_rejects_symlinked_parent(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "state.json").write_text("{}")
    linked = tmp_path / "linked"
    linked.symlink_to(outside, target_is_directory=True)

    with pytest.raises(fileio.FileBoundaryError, match="safely open"):
        fileio.read_regular_bytes(linked / "state.json", 64)


def test_portable_regular_reader_fallback_remains_available(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b"portable")
    monkeypatch.setattr(fileio, "dirfd_available", lambda: False)

    assert fileio.read_regular_bytes(path, 64).data == b"portable"


def test_anchored_reader_rejects_lexical_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "inside.bin"
    inside.write_bytes(b"inside")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")

    assert fileio.read_regular_bytes_rooted(root, inside, 64).data == b"inside"
    with pytest.raises(fileio.FileBoundaryError, match="outside trusted root"):
        fileio.read_regular_bytes_rooted(root, outside, 64)


def test_portable_rooted_reader_rebuilds_only_below_trusted_root(tmp_path, monkeypatch):
    root = tmp_path / "root"
    inside = root / "nested" / "inside.bin"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"inside")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    monkeypatch.setattr(fileio, "dirfd_available", lambda: False)

    assert fileio.read_regular_bytes_rooted(root, inside, 64).data == b"inside"
    with pytest.raises(fileio.FileBoundaryError, match="outside trusted root"):
        fileio.read_regular_bytes_rooted(root, outside, 64)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are not available")
def test_regular_reader_rejects_fifo_without_opening_it(tmp_path):
    fifo = tmp_path / "decoder.json"
    os.mkfifo(fifo)

    with pytest.raises(fileio.FileBoundaryError, match="regular file"):
        fileio.read_regular_bytes(fifo, 1024)


def test_tail_reader_bounds_sparse_file_and_keeps_newest_complete_lines(tmp_path):
    path = tmp_path / "hunt.jsonl"
    with path.open("wb") as fh:
        fh.seek(1024 * 1024 * 1024)
        fh.write(b"discard this partial record\nold\nnew-1\n\xffbad\nnew-2")

    assert fileio.read_tail_lines(path, 64, 3) == [b"new-1", b"\xffbad", b"new-2"]
    assert fileio.read_tail_lines(path, 64, 2) == [b"\xffbad", b"new-2"]
