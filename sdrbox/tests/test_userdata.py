"""The small files that the dashboard and its commands share (userdata.py): whose they are,
and what happens when one cannot be read."""

from __future__ import annotations

import os
import stat

import pytest
from sdrbox.userdata import JsonFile

from sdrbox import userdata

posix = pytest.mark.skipif(os.name == "nt", reason="files have no owner and rights there")
as_root = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() != 0, reason="needs root to give a file away"
)


@posix
def test_the_group_of_the_folder_can_read_a_new_file(tmp_path):
    path = tmp_path / "list.json"
    JsonFile(path).update("a", {"name": "A"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    path.chmod(0o664)  # somebody opened it further: it stays so
    JsonFile(path).update("b", {"name": "B"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o664


@posix
def test_root_gives_the_file_to_the_owner_of_the_folder(monkeypatch, tmp_path):
    """`sudo sdrbox ...` left a file that the dashboard could not read, for up to an hour."""
    given = []
    monkeypatch.setattr(userdata, "_is_root", lambda: True)
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: given.append((uid, gid)))
    JsonFile(tmp_path / "list.json").update("a", {"name": "A"})
    folder = tmp_path.stat()
    assert given == [(folder.st_uid, folder.st_gid)]


@as_root
def test_a_file_of_root_goes_back_to_the_service(tmp_path):
    os.chown(tmp_path, 1234, 2345)
    path = tmp_path / "list.json"
    path.write_text('{"a": {"name": "A"}}')
    path.chmod(0o600)
    JsonFile(path).update("b", {"name": "B"})
    found = path.stat()
    assert (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) == (1234, 2345, 0o640)
    assert set(JsonFile(path).load()) == {"a", "b"}


@posix
def test_root_does_not_read_through_a_link(monkeypatch, tmp_path):
    """The service owns the folder. A link there to a file of root would hand it over."""
    monkeypatch.setattr(userdata, "_is_root", lambda: True)
    monkeypatch.setattr(os, "fchown", lambda *a: None)
    secret = tmp_path / "secret.json"
    secret.write_text('{"token": {"value": "x"}}')
    path = tmp_path / "list.json"
    path.symlink_to(secret)
    with pytest.raises(OSError, match="link"):
        JsonFile(path).update("a", {"name": "A"})
    assert path.is_symlink() and secret.read_text() == '{"token": {"value": "x"}}'


def test_a_file_that_cannot_be_read_is_a_problem_and_not_an_empty_list(
    monkeypatch, tmp_path, caplog
):
    monkeypatch.setattr(userdata, "_is_root", lambda: False)
    path = tmp_path / "list.json"
    JsonFile(path).update("a", {"name": "A"})
    file = JsonFile(path)
    before = JsonFile(path)
    assert before.load() and not before.problem
    os.utime(path, (1, 1))
    with monkeypatch.context() as m:
        m.setattr(userdata.fileio, "read_json", _refused)
        assert file.load() == {}
        assert file.load() == {}
        assert before.load() == {"a": {"name": "A"}}  # what it knew goes on to count
    assert "cannot read" in file.problem and "Permission denied" in before.problem
    assert file.denied and before.denied
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 2  # once for each
    assert file.load() == {"a": {"name": "A"}} and file.problem == "" and not file.denied


def _refused(_path):
    raise PermissionError(13, "Permission denied")


def test_a_damaged_file_is_a_problem_too(tmp_path):
    path = tmp_path / "list.json"
    path.write_text('{"a": ')
    file = JsonFile(path)
    assert file.load() == {} and "damaged" in file.problem
    assert file.load() == {} and "damaged" in file.problem  # also the next time
    path.unlink()
    assert file.load() == {} and file.problem == ""


def test_without_a_path_it_is_kept_in_memory(tmp_path):
    file = JsonFile(None)
    file.update("a", {"name": "A"})
    file.update("b", {"name": "B"})
    file.update("a", None)
    assert file.load() == {"b": {"name": "B"}}


def test_a_command_means_the_list_of_the_box(monkeypatch, tmp_path):
    """Without the right to write there it used a list in the user's home instead, which the
    dashboard never reads."""
    monkeypatch.setattr(userdata, "STATE", tmp_path / "state")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(userdata, "_writable", lambda path: False)
    home = tmp_path / "home/.local/share/sdrbox/list.json"
    if os.name != "nt":
        assert userdata.box_file("list.json") == home  # no box is installed here
    (tmp_path / "state").mkdir()
    assert userdata.box_file("list.json") == tmp_path / "state/list.json"
    assert userdata.box_file("list.json", tmp_path / "mine.json") == tmp_path / "mine.json"
    if os.name != "nt":
        assert userdata.default_file("list.json") == home  # as a dashboard of one's own does
