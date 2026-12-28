"""A read that fails during replacement must not erase saved progress (#436)."""

import errno
from pathlib import Path

import pytest
from sdrbox.clockref import Cache, Reading
from sdrbox.guide import Done

from sdrbox import fileio


def deny_reads(monkeypatch, path, *, once):
    real = Path.open
    attempts = []

    def opened(self, mode="r", *args, **kwargs):
        if self == path and mode.startswith("r"):
            attempts.append(mode)
            if not once or len(attempts) == 1:
                raise PermissionError(errno.EACCES, "in use")
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    monkeypatch.setattr(fileio, "_IS_WINDOWS", True)
    if not once:
        monkeypatch.setattr(fileio, "WAIT_S", 0)
    return attempts


def tick(path, name):
    done = Done(path)
    done.steps[name] = {"time": 123, "by": "you"}
    done.save()


def reading(serial):
    return Reading(kind="hackrf", serial=serial, state="external", checked=123, live=True)


@pytest.mark.parametrize("once", [True, False])
def test_saved_guide_ticks_survive_a_failed_startup_read(tmp_path, monkeypatch, once):
    path = tmp_path / "guide.json"
    tick(path, "lock")
    with monkeypatch.context() as patch:
        attempts = deny_reads(patch, path, once=once)
        tick(path, "map")
    assert set(Done(path).steps) == ({"lock", "map"} if once else {"lock"})
    if once:
        assert len(attempts) == 2


@pytest.mark.parametrize("once", [True, False])
def test_unreadable_clock_cache_is_preserved_and_fallback_still_works(tmp_path, monkeypatch, once):
    primary, fallback = tmp_path / "primary.json", tmp_path / "fallback.json"
    cache = Cache([primary, fallback])
    assert cache.save([reading("1234")]) == primary
    with monkeypatch.context() as patch:
        deny_reads(patch, primary, once=once)
        saved = cache.save([reading("5678")])
    assert saved == (primary if once else fallback)
    assert {entry["serial"] for entry in cache.load().values()} == {"1234", "5678"}
    assert not list(tmp_path.glob("*.tmp"))


def test_field_results_wait_for_a_replacement_but_refuse_a_persistent_error(tmp_path, monkeypatch):
    from sdrbox.fieldtests import ResultError, Results

    path = tmp_path / "fieldtests.json"
    path.write_bytes(b'{"results":[]}')
    with monkeypatch.context() as patch:
        attempts = deny_reads(patch, path, once=True)
        assert Results(path).all() == []
        assert len(attempts) == 2
    with monkeypatch.context() as patch:
        deny_reads(patch, path, once=False)
        with pytest.raises(ResultError, match="cannot be read"):
            Results(path).drop(1)
    assert path.read_bytes() == b'{"results":[]}'


def test_bounded_json_checks_bytes_even_after_a_valid_document(tmp_path):
    path = tmp_path / "progress.json"
    body = '"°"'.encode()
    path.write_bytes(body)
    assert fileio.read_json(path, maximum=len(body)) == "°"
    path.write_bytes(body + b" ")
    with pytest.raises(OSError) as error:
        fileio.json_to_change(path, lambda p: fileio.read_json(p, maximum=len(body)))
    assert error.value.errno == errno.EFBIG
    assert path.read_bytes() == body + b" "
    with pytest.raises(ValueError, match="non-negative"):
        fileio.read_json(path, maximum=-1)
