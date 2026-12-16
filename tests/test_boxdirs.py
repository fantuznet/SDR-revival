import os

import pytest

from sdrdsp import boxdirs


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="needs root")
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
    assert boxdirs.hand_back(box) == 3
    for p in (box / "context", box / "context" / "log.jsonl", box / "link"):
        st = os.lstat(p)
        assert (st.st_uid, st.st_gid) == (4242, 4343)
    assert os.stat("/etc/hostname").st_uid == 0  # the link itself, not its target


def test_nothing_happens_for_a_normal_user_or_a_root_owned_box(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    assert boxdirs.hand_back(tmp_path) == 0
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    if os.stat(tmp_path).st_uid == 0:
        assert boxdirs.hand_back(tmp_path) == 0
    assert boxdirs.hand_back(tmp_path / "missing") == 0
