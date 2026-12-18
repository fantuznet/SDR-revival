import json
import os

import pytest

from sdrbox import fileio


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
