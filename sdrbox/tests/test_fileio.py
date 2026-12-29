import ctypes
import errno
import json
import os
import re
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


def _fake_windows_usn_api(raw: bytes = b"", *, error: int = 0):
    class FakeCtypes:
        create_string_buffer = staticmethod(ctypes.create_string_buffer)
        byref = staticmethod(ctypes.byref)

        @staticmethod
        def get_last_error():
            return error

    def device_io_control(
        _handle,
        _code,
        _input,
        _input_size,
        output,
        output_size,
        returned,
        _overlapped,
    ):
        if error:
            return False
        assert len(raw) <= output_size
        ctypes.memmove(output, raw, len(raw))
        ctypes.cast(returned, ctypes.POINTER(ctypes.c_uint32))[0] = len(raw)
        return True

    return SimpleNamespace(
        ctypes=FakeCtypes,
        DWORD=ctypes.c_uint32,
        msvcrt=SimpleNamespace(get_osfhandle=lambda fd: fd),
        device_io_control=device_io_control,
    )


def _usn_record(major: int, usn: int) -> bytes:
    length = 64 if major == 2 else 80
    offset = 24 if major == 2 else 40
    raw = bytearray(length)
    raw[0:4] = length.to_bytes(4, "little")
    raw[4:6] = major.to_bytes(2, "little")
    raw[offset : offset + 8] = usn.to_bytes(8, "little", signed=True)
    return bytes(raw)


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


def test_bounded_fingerprint_detects_same_size_rewrite_and_preserves_position(tmp_path):
    path = tmp_path / "recording.bin"
    path.write_bytes(b"before")
    fd = fileio.open_readonly_shared(path)
    try:
        os.lseek(fd, 3, os.SEEK_SET)
        before = fileio._bounded_content_fingerprint(fd, os.fstat(fd))
        assert os.lseek(fd, 0, os.SEEK_CUR) == 3
        path.write_bytes(b"beside")
        after = fileio._bounded_content_fingerprint(fd, os.fstat(fd))
        assert after != before
        assert os.lseek(fd, 0, os.SEEK_CUR) == 3
    finally:
        os.close(fd)


def test_large_file_fingerprint_fails_before_reading_past_budget(tmp_path, monkeypatch):
    path = tmp_path / "large.bin"
    with path.open("wb") as stream:
        stream.seek(1024 * 1024 * 1024)
        stream.write(b"tail")
    fd = os.open(path, os.O_RDONLY)
    real_read = fileio.os.read
    requested = 0

    def bounded_read(target_fd, amount):
        nonlocal requested
        if target_fd == fd:
            requested += amount
        return real_read(target_fd, amount)

    monkeypatch.setattr(fileio.os, "read", bounded_read)
    try:
        with pytest.raises(OSError, match="bounded hash budget"):
            fileio._bounded_content_fingerprint(fd, os.fstat(fd))
    finally:
        os.close(fd)
    assert requested == 0


@pytest.mark.parametrize("major", [2, 3])
def test_windows_usn_parses_supported_record_versions(monkeypatch, major):
    monkeypatch.setattr(
        fileio, "_windows_api", lambda: _fake_windows_usn_api(_usn_record(major, 42))
    )

    assert fileio._windows_usn(7) == 42


@pytest.mark.parametrize("usn", [0, -1])
def test_windows_usn_treats_nonpositive_records_as_unavailable(monkeypatch, usn):
    monkeypatch.setattr(fileio, "_windows_api", lambda: _fake_windows_usn_api(_usn_record(2, usn)))

    assert fileio._windows_usn(7) is None


def test_windows_usn_distinguishes_unsupported_from_malformed_and_io_errors(monkeypatch):
    monkeypatch.setattr(fileio, "_windows_api", lambda: _fake_windows_usn_api(error=50))
    assert fileio._windows_usn(7) is None

    malformed = bytearray(_usn_record(2, 42))
    malformed[4:6] = (99).to_bytes(2, "little")
    monkeypatch.setattr(fileio, "_windows_api", lambda: _fake_windows_usn_api(bytes(malformed)))
    with pytest.raises(OSError, match="invalid file USN record"):
        fileio._windows_usn(7)

    monkeypatch.setattr(fileio, "_windows_api", lambda: _fake_windows_usn_api(error=5))
    monkeypatch.setattr(fileio, "_windows_error", lambda _path=None: OSError(5, "access denied"))
    with pytest.raises(OSError, match="access denied"):
        fileio._windows_usn(7)


def test_windows_change_token_uses_journal_without_content_read(tmp_path, monkeypatch):
    path = tmp_path / "recording.bin"
    path.write_bytes(b"small recording")
    fd = os.open(path, os.O_RDONLY)
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    monkeypatch.setattr(fileio, "_windows_change_time", lambda _fd: 101)
    monkeypatch.setattr(fileio, "_windows_usn", lambda _fd: 202)

    def unexpected_hash(_fd, _stat):
        raise AssertionError("journal-backed files must not be read for a fingerprint")

    monkeypatch.setattr(fileio, "_bounded_content_fingerprint", unexpected_hash)
    try:
        assert fileio.descriptor_change_token(fd) == "windows:101:202:journal"
    finally:
        os.close(fd)


def test_windows_change_token_falls_back_to_exact_small_digest(tmp_path, monkeypatch):
    path = tmp_path / "recording.bin"
    path.write_bytes(b"before")
    fd = os.open(path, os.O_RDONLY)
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    monkeypatch.setattr(fileio, "_windows_change_time", lambda _fd: 101)
    monkeypatch.setattr(fileio, "_windows_usn", lambda _fd: None)
    try:
        before = fileio.descriptor_change_token(fd)
        path.write_bytes(b"beside")
        assert fileio.descriptor_change_token(fd) != before
    finally:
        os.close(fd)


def test_windows_change_token_rejects_large_file_without_journal(tmp_path, monkeypatch):
    path = tmp_path / "recording.bin"
    path.write_bytes(b"x" * (fileio.VERSION_FULL_HASH_BYTES + 1))
    fd = os.open(path, os.O_RDONLY)
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    monkeypatch.setattr(fileio, "_windows_change_time", lambda _fd: 101)
    monkeypatch.setattr(fileio, "_windows_usn", lambda _fd: None)
    try:
        with pytest.raises(OSError, match="file-change journal"):
            fileio.descriptor_change_token(fd)
    finally:
        os.close(fd)


def test_windows_change_token_rejects_journal_availability_transition(tmp_path, monkeypatch):
    path = tmp_path / "recording.bin"
    path.write_bytes(b"small recording")
    fd = os.open(path, os.O_RDONLY)
    values = iter([None, 202])
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    monkeypatch.setattr(fileio, "_windows_change_time", lambda _fd: 101)
    monkeypatch.setattr(fileio, "_windows_usn", lambda _fd: next(values))
    try:
        with pytest.raises(OSError, match="changed while its version token"):
            fileio.descriptor_change_token(fd)
    finally:
        os.close(fd)


@pytest.mark.skipif(os.name != "nt", reason="Windows native handle semantics")
def test_windows_open_handles_support_pinned_atomic_replacement(tmp_path):
    path = tmp_path / "state.json"
    path.write_bytes(b"old")
    replacement = tmp_path / "replacement.json"
    replacement.write_bytes(b"new")

    fd = fileio.open_readonly_shared(path, delete_access=True)
    replacement_fd = fileio.open_readonly_shared(replacement, delete_access=True)
    replacement_open = True
    try:
        fileio.rename_open_file(replacement_fd, path, replace=True)
        # The renamed source handle still requests DELETE access. An ordinary
        # CRT reader does not share that access, so inspect it through the pin
        # and close only this source handle first. The replaced destination's
        # distinct old-file snapshot remains pinned throughout.
        assert os.read(replacement_fd, 3) == b"new"
        os.close(replacement_fd)
        replacement_open = False
        assert path.read_bytes() == b"new"
        assert os.read(fd, 3) == b"old"
    finally:
        if replacement_open:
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
    fd_open = True
    try:
        with pytest.raises(OSError):
            path.write_bytes(b"writer")
        staged = tmp_path / ".recording.bin.delete"
        fileio.rename_open_file(fd, staged)
        assert not path.exists() and staged.exists()
        fileio.delete_open_file(fd)
        # FileDispositionInfoEx can defer namespace removal until the exact
        # pinned handle closes. Production callers close before reporting the
        # transaction complete.
        os.close(fd)
        fd_open = False
        assert not staged.exists()
    finally:
        if fd_open:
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


def test_tail_says_where_its_first_line_begins(tmp_path):
    path = tmp_path / "ALL.TXT"
    path.write_bytes(b"first\r\nsecond\r\nthird\nfourth")
    whole = path.read_bytes()
    for maximum, limit in ((100, 9), (100, 2), (15, 9), (4, 9), (0, 9)):
        start, lines = fileio.read_tail(path, maximum, limit)
        assert whole[start:].splitlines() == lines or not lines
    assert fileio.read_tail(path, 100, 2) == (15, [b"third", b"fourth"])


def test_a_line_is_found_from_the_end_back(tmp_path, monkeypatch):
    path = tmp_path / "ALL.TXT"
    path.write_bytes(b"1 MHz a\nx MHz b\n2 MHz c\nlong " + b"z" * 90 + b"\n3 MHz d\nend\n")
    size = path.stat().st_size
    form = re.compile(rb"(\d) MHz (\w)")

    def find(maximum, before=None):
        found = fileio.find_line_back(path, b" MHz ", form, maximum, before)
        return found and found[2].decode()

    for chunk in (1, 3, 7, 8, 64, 65536):  # wherever a chunk ends, inside a line or between two
        monkeypatch.setattr(fileio, "READ_CHUNK", chunk)
        assert find(size) == "d" and find(size, size - 12) == "c"
        assert find(size, 17) == "a"  # the line in between has the marker, not the form
        assert find(20) == "d" and find(11) is None  # its first byte is out of reach
        assert find(100, size - 12) is None and find(size, 0) is None
        assert find(size, size + 1) is None  # a new file took the place of the old


def test_tail_reader_reads_a_log_that_grows_meanwhile(tmp_path, monkeypatch):
    path = tmp_path / "ALL.TXT"
    path.write_bytes(b"one\ntwo\n")
    real_read = fileio.os.read

    def growing(fd, amount):
        with path.open("ab") as log:
            log.write(b"more\n")
        return real_read(fd, min(amount, 8))

    monkeypatch.setattr(fileio.os, "read", growing)
    lines = fileio.read_tail_lines(path, 64, 100)
    assert lines[:2] == [b"one", b"two"]
    assert sum(len(line) + 1 for line in lines) <= 64 + 1  # still no more than asked for


def test_tail_reader_refuses_a_log_that_keeps_changing(tmp_path, monkeypatch):
    path = tmp_path / "ALL.TXT"
    path.write_bytes(b"one\ntwo\n")
    real_read = fileio.os.read
    reads = []

    def shrinking(fd, amount):
        reads.append(1)
        data = real_read(fd, amount)
        path.write_bytes(b"x" * (100 - len(reads)))
        return data

    path.write_bytes(b"x" * 100)
    monkeypatch.setattr(fileio.os, "read", shrinking)
    with pytest.raises(fileio.FileBoundaryError, match="changed while its tail was read"):
        fileio.read_tail_lines(path, 1000, 100)
    assert len(reads) < 50


# -- files that are changed and written back --------------------------------------------


def _failing(monkeypatch, name, times, error=PermissionError):
    """`os.replace` or the reading of a file fails that often, as while another has it open."""
    real, left = getattr(os if name == "replace" else fileio.Path, name), [times]

    def call(*args, **kwargs):
        if left[0]:
            left[0] -= 1
            # 13 would make a PermissionError of a plain OSError: that one is waited for.
            raise error(errno.EIO if error is OSError else errno.EACCES, "in use")
        return real(*args, **kwargs)

    monkeypatch.setattr(os if name == "replace" else fileio.Path, name, call)


@pytest.mark.parametrize("windows", [False, True])
def test_a_file_that_somebody_reads_is_replaced_a_moment_later(monkeypatch, tmp_path, windows):
    monkeypatch.setattr(fileio, "_IS_WINDOWS", windows)
    path, new = tmp_path / "a.json", tmp_path / "new"
    path.write_text("old")
    new.write_text("new")
    _failing(monkeypatch, "replace", 3)
    if windows:
        fileio.replace(new, path)
        assert path.read_text() == "new"
    else:  # there it means what it says, at once
        with pytest.raises(PermissionError):
            fileio.replace(new, path)


def test_waiting_for_a_reader_has_an_end(monkeypatch, tmp_path):
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    monkeypatch.setattr(fileio, "WAIT_S", 0.05)
    _failing(monkeypatch, "replace", 10**9)
    with pytest.raises(PermissionError):
        fileio.replace(tmp_path / "new", tmp_path / "a.json")


def test_a_file_that_cannot_be_read_is_not_an_empty_one(monkeypatch, tmp_path):
    path = tmp_path / "a.json"
    assert fileio.json_to_change(path) is None
    path.write_text('{"a": 1}')
    with monkeypatch.context() as m:
        _failing(m, "read_text", 1, OSError)
        with pytest.raises(OSError):
            fileio.json_to_change(path)
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    with monkeypatch.context() as m:
        _failing(m, "read_text", 3)
        assert fileio.json_to_change(path) == {"a": 1}
    path.write_text('{"a": 1')  # damaged: kept for somebody who can repair it
    assert fileio.json_to_change(path) is None
    assert not path.exists() and (tmp_path / "a.json.broken").read_text() == '{"a": 1'


def _notes(folder):
    from sdrbox.userdata import JsonFile

    def add(key):
        JsonFile(folder / "notes.json").update(key, {"note": key})

    return add, lambda: set(JsonFile(folder / "notes.json").load())


def _gains(folder):
    from sdrbox.gainstore import Store

    def add(key):
        with Store(folder / "gain.json").edit() as data:
            data["radios"][key] = {"driver": "rtlsdr", "bands": {}}

    return add, lambda: set(Store(folder / "gain.json").read()["radios"])


def _checks(folder):
    from sdrbox.pointing import Checks

    def add(key):
        Checks(folder).add({"key": key, "error": 1, "by": "sun"})

    return add, lambda: {r["key"] for r in Checks(folder).all()}


def _passes(folder):
    from datetime import UTC, datetime

    from sdrbox.satplan import Choices

    when, now = datetime(2026, 12, 27, 6, tzinfo=UTC), lambda: datetime(2026, 12, 27, tzinfo=UTC)

    def add(key):
        Choices(folder / "passes.json", now).set(key, when, True)

    return add, lambda: {c["satellite"] for c in Choices(folder / "passes.json", now).items}


@pytest.mark.parametrize("store", [_notes, _gains, _checks, _passes])
def test_no_store_forgets_the_rest_when_its_file_could_not_be_read(monkeypatch, tmp_path, store):
    """It took that for an empty file, and wrote back the new entry alone."""
    add, names = store(tmp_path)
    add("first")
    with monkeypatch.context() as m:
        _failing(m, "read_text", 10**9, OSError)
        m.setattr("sdrbox.userdata._is_root", lambda: False)  # root reads in a way of its own
        with pytest.raises(OSError):
            add("second")
    assert names() == {"first"}
    add("second")
    assert names() == {"first", "second"}


def test_retry_rooted_metadata_reopens_after_windows_sharing_failure(tmp_path, monkeypatch):
    path = tmp_path / "recording.sigmf-meta"
    real = fileio.read_regular_bytes_rooted
    attempts = []

    def read(*args):
        attempts.append(args)
        if len(attempts) == 1:
            raise fileio.FileBoundaryError("busy") from PermissionError()
        return real(*args)

    path.write_bytes(b"{}")
    with monkeypatch.context() as patch:
        patch.setattr(fileio, "_IS_WINDOWS", True)
        patch.setattr(fileio, "read_regular_bytes_rooted", read)

        # Restore the native opener on the second attempt on non-Windows hosts.
        def retry(_seconds):
            patch.setattr(fileio, "_IS_WINDOWS", os.name == "nt")

        patch.setattr(fileio.time, "sleep", retry)
        assert fileio.read_shared_rooted(tmp_path, path, 2).data == b"{}"
    assert attempts == [(tmp_path, path, 2)] * 2
