import io
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from sdrbox import backup, profile, storage


def fake_run(installed=(), locales="C.UTF-8\nen_US.utf8\n"):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out, rc = "", 0
        if cmd[0] == "dpkg-query":
            ok = cmd[-1] in installed
            out, rc = ("ii " if ok else ""), (0 if ok else 1)
        elif cmd[:2] == ["locale", "-a"]:
            out = locales
        return subprocess.CompletedProcess(cmd, rc, out, "")

    run.calls = calls
    return run


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A source box: /etc/sdrbox with a token, OpenWebRX+ users, SSH keys."""
    src = tmp_path / "src"
    etc = src / "etc" / "sdrbox"
    etc.mkdir(parents=True)
    (etc / "stations.yaml").write_text("devices: {}\nstations: {}\n")
    (etc / ".configured").write_text("")
    (etc / "token").write_text("secret-token\n")
    (etc / "node-a.token").write_text("other-secret\n")
    owrx = src / "owrx"
    owrx.mkdir()
    (owrx / "users.json").write_text('[{"password": "$6$hash"}]')
    ssh = src / "home" / "sdr" / ".ssh"
    ssh.mkdir(parents=True)
    (ssh / "authorized_keys").write_text("ssh-ed25519 AAAAprofile me@laptop\n")
    db = src / "messages.db"
    db.write_bytes(b"")
    items = [
        backup.Item("sdrbox-etc", etc, "dir"),
        backup.Item("openwebrx", owrx, "dir"),
        backup.Item("ssh-keys", ssh / "authorized_keys", "file"),
    ]

    def fake_items(config_path, with_data=False, with_secrets=False):
        return [i for i in items if i.name != "openwebrx" or with_secrets]

    monkeypatch.setattr(profile, "items", fake_items)
    monkeypatch.setattr(
        profile,
        "read_system",
        lambda root=Path("/"): {
            "hostname": "shack",
            "timezone": "Europe/Zurich",
            "keyboard": {"layout": "ch", "variant": "fr"},
            "locale": "en_US.UTF-8",
        },
    )
    monkeypatch.setattr(profile, "ETC_COPY", tmp_path / "nowhere" / "profile.yaml")
    return SimpleNamespace(src=src, etc=etc, ssh=ssh, tmp=tmp_path)


def members(path):
    with tarfile.open(path) as tar:
        return {
            m.name: (tar.extractfile(m).read() if m.isfile() else b"") for m in tar.getmembers()
        }


def test_export_leaves_secrets_out(box):
    out = box.tmp / "p.tar.gz"
    manifest = profile.export(
        Path("x"), out, name="shack", packages=["htop"], run=fake_run(["sdrdsp-vulkan"])
    )
    files = members(out)
    assert "items/sdrbox-etc/stations.yaml" in files
    assert "items/sdrbox-etc/token" not in files
    assert "items/sdrbox-etc/node-a.token" not in files
    assert not any(n.startswith("items/openwebrx") for n in files)
    assert not any(
        s in data for data in files.values() for s in (b"secret-token", b"other-secret", b"$6$")
    )
    prof = yaml.safe_load(files["profile.yaml"])
    assert prof["name"] == "shack" and prof["packages"] == ["htop"]
    assert prof["features"]["gpu"] is True and prof["features"]["docker"] is False
    assert prof["system"]["timezone"] == "Europe/Zurich"
    assert manifest["kind"] == "profile" and manifest["problems"] == []
    assert out.stat().st_mode & 0o777 == 0o600


def test_export_with_secrets_keeps_them(box):
    out = box.tmp / "p.tar.gz"
    profile.export(Path("x"), out, with_secrets=True, run=fake_run())
    files = members(out)
    assert files["items/sdrbox-etc/token"] == b"secret-token\n"
    assert "items/openwebrx/users.json" in files


def make_root(tmp):
    root = tmp / "root"
    for d in ("etc/default", "usr/share/zoneinfo/Europe"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "usr/share/zoneinfo/Europe/Zurich").write_bytes(b"TZif")
    (root / "etc/hostname").write_text("sdrbox\n")
    (root / "etc/hosts").write_text("127.0.0.1\tlocalhost\n127.0.1.1\tsdrbox\n")
    (root / "etc/default/keyboard").write_text('XKBMODEL="pc105"\nXKBLAYOUT="us"\nXKBVARIANT=""\n')
    return root


def test_apply_to_a_mounted_system(box, monkeypatch):
    out = box.tmp / "p.tar.gz"
    profile.export(Path("x"), out, packages=["htop", "gqrx-sdr"], run=fake_run(["htop"]))
    root = make_root(box.tmp)
    monkeypatch.setattr(profile, "ETC_COPY", Path("/etc/sdrbox/profile.yaml"))
    # The target already has a key from the stick's credentials file.
    keys = root / str(box.ssh / "authorized_keys").lstrip("/")
    keys.parent.mkdir(parents=True)
    keys.write_text("ssh-ed25519 AAAAstick me@phone\n")
    run = fake_run(["htop"])
    done = profile.apply(out, root=root, run=run)
    etc = root / str(box.etc).lstrip("/")
    assert (etc / "stations.yaml").exists() and not (etc / "token").exists()
    assert (root / "etc/hostname").read_text() == "shack\n"
    assert "127.0.1.1\tshack" in (root / "etc/hosts").read_text()
    assert (root / "etc/localtime").readlink() == Path("/usr/share/zoneinfo/Europe/Zurich")
    kb = (root / "etc/default/keyboard").read_text()
    assert 'XKBLAYOUT="ch"' in kb and 'XKBVARIANT="fr"' in kb and 'XKBMODEL="pc105"' in kb
    assert 'LANG="en_US.UTF-8"' in (root / "etc/default/locale").read_text()
    assert keys.read_text().splitlines() == [
        "ssh-ed25519 AAAAstick me@phone",
        "ssh-ed25519 AAAAprofile me@laptop",
    ]
    # htop is there; gqrx-sdr waits for the first boot of the installed system.
    assert (root / "var/lib/sdrbox/profile-packages.pending").read_text() == "gqrx-sdr\n"
    assert (
        yaml.safe_load((root / "etc/sdrbox/profile.yaml").read_text())["system"]["hostname"]
        == "shack"
    )
    assert profile.already_applied(out, root)
    assert any("next boot" in d for d in done)
    assert not any(c[0] == "hostname" for c in run.calls)  # not the running system's name


def test_apply_keep_hostname(box):
    out = box.tmp / "p.tar.gz"
    profile.export(Path("x"), out, run=fake_run())
    root = make_root(box.tmp)
    profile.apply(out, root=root, keep_hostname=True, run=fake_run())
    assert (root / "etc/hostname").read_text() == "sdrbox\n"


def test_unknown_locale_and_zone_are_skipped(box):
    out = box.tmp / "p.tar.gz"
    profile.export(Path("x"), out, run=fake_run())
    root = make_root(box.tmp)
    (root / "usr/share/zoneinfo/Europe/Zurich").unlink()
    done = profile.apply(out, root=root, run=fake_run(locales="C.UTF-8\n"))
    assert not (root / "etc/default/locale").exists()
    assert any("time zone Europe/Zurich unknown" in d for d in done)


@pytest.mark.parametrize(
    "change, error",
    [
        ({"system": {"hostname": "Bad_Name"}}, "hostname"),
        ({"system": {"timezone": "../../etc/passwd"}}, "timezone"),
        ({"packages": ["ok", "rm -rf /"]}, "packages"),
        ({"system": {"keyboard": {"layout": "ch;reboot"}}}, "keyboard"),
        ({"format": 9}, "format"),
    ],
)
def test_validate_rejects(change, error):
    prof = {"format": 1, "system": {}, "packages": []}
    prof.update(change)
    assert any(error in e for e in profile.validate(prof))


def test_a_backup_is_not_a_profile(box):
    arc = box.tmp / "b.tar.gz"
    backup.create([backup.Item("sdrbox-etc", box.etc, "dir")], arc)
    with pytest.raises(profile.ProfileError, match="not an sdrbox profile"):
        profile.read_archive(arc)


def test_autoapply_pending_profile(box, monkeypatch):
    state = box.tmp / "state"
    state.mkdir()
    pending = state / "pending-profile.tar.gz"
    profile.export(Path("x"), pending, run=fake_run())
    monkeypatch.setattr(profile, "STATE", state)
    monkeypatch.setattr(profile, "PENDING", pending)
    monkeypatch.setattr(profile, "is_live", lambda: False)
    monkeypatch.setattr(profile, "configured", lambda: True)
    applied = []
    monkeypatch.setattr(profile, "apply", lambda path, run=None: applied.append(path) or ["ok"])
    monkeypatch.setattr(profile, "already_applied", lambda path, root=Path("/"): False)
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run()) == 0
    assert applied == [pending] and "pending" in out.getvalue()
    assert not pending.exists() and (state / "profile-applied.tar.gz").exists()


def test_candidates_order_on_a_live_boot(box, monkeypatch, tmp_path):
    data = tmp_path / "data"
    (data / "profiles").mkdir(parents=True)
    (data / storage.MARK).write_text("")
    (data / "profiles" / storage.BOOT_PROFILE).write_bytes(b"x")
    pi = tmp_path / "boot"
    pi.mkdir()
    (pi / storage.BOOT_PROFILE).write_bytes(b"x")
    monkeypatch.setattr(profile, "PENDING", tmp_path / "none")
    monkeypatch.setattr(profile, "PI_BOOT", pi)
    monkeypatch.setattr(profile, "is_live", lambda: True)
    monkeypatch.setattr(profile, "configured", lambda: False)
    monkeypatch.setattr(profile, "cfg_partition", lambda run=None: None)
    monkeypatch.setattr(storage, "find_device", lambda *a, **k: "/dev/sdz1")
    monkeypatch.setattr(storage, "data_dir", lambda *a: data)
    monkeypatch.setattr(storage, "mounted_device", lambda *a, **k: "/dev/sdz1")
    monkeypatch.setattr(profile, "from_disk_allowed", lambda: False)
    monkeypatch.setattr(profile, "_read", lambda path: "boot=live")
    assert [w for _, w in profile.candidates(run=fake_run())] == ["boot partition"]
    monkeypatch.setattr(profile, "_read", lambda path: "boot=live sdrbox.profile-from-disk=1")
    assert [w for _, w in profile.candidates(run=fake_run())] == ["data disk", "boot partition"]
    monkeypatch.setattr(storage, "mounted_device", lambda *a, **k: "/dev/sdy1")
    assert [w for _, w in profile.candidates(run=fake_run())] == ["boot partition"]
    # An installed box ignores removable disks unless allowed.
    monkeypatch.setattr(profile, "is_live", lambda: False)
    monkeypatch.setattr(profile, "from_disk_allowed", lambda: False)
    assert [w for _, w in profile.candidates(run=fake_run())] == ["boot partition"]


def test_cfg_partition_requires_one_matching_boot_stick(monkeypatch):
    monkeypatch.setattr(profile, "is_live", lambda: True)
    results = {"blkid": "/dev/vda2\n", "findmnt": "/dev/vda1\n", "lsblk": "vda\n"}

    def run(cmd):
        return subprocess.CompletedProcess(cmd, 0, results.get(cmd[-1], results[cmd[0]]), "")

    assert profile.cfg_partition(run) == "/dev/vda2"
    results["/dev/vda2"] = "sdb\n"
    assert profile.cfg_partition(run) is None
    results["blkid"] = "/dev/vda2\n/dev/sdb2\n"
    assert profile.cfg_partition(run) is None


def test_busy_config_volume_is_never_recursively_removed(monkeypatch, tmp_path):
    mnt = tmp_path / "mount"
    mnt.mkdir()
    existing = mnt / "settings"
    existing.write_text("keep")
    monkeypatch.setattr(profile.tempfile, "mkdtemp", lambda **kw: str(mnt))

    def run(cmd):
        return subprocess.CompletedProcess(cmd, int(cmd[0] == "umount"), "", "")

    with (
        pytest.raises(profile.ProfileError, match="cannot unmount"),
        profile._config_mount("/dev/fake", run, writable=True),
    ):
        pass
    assert existing.read_text() == "keep"


def test_copy_failure_keeps_last_good_profile(monkeypatch, tmp_path):
    source, dest = tmp_path / "source", tmp_path / "saved"
    source.write_bytes(b"new")
    dest.write_bytes(b"previous")
    monkeypatch.setattr(profile.shutil, "copyfileobj", lambda src, dst: dst.write(b"incomplete"))
    with pytest.raises(profile.ProfileError, match="verify"):
        profile._publish(source, dest)
    assert dest.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {source, dest}


def test_install_packages_keeps_the_failures(tmp_path):
    pending = tmp_path / "pending"
    pending.write_text("htop\nnot-a-package\n")

    def run(cmd, **kw):
        bad = cmd[:2] == ["apt-get", "install"] and "not-a-package" in cmd
        return subprocess.CompletedProcess(cmd, 100 if bad else 0, "", "")

    ok, msg = profile.install_packages(run, pending)
    assert not ok and "not-a-package" in msg
    assert pending.read_text() == "not-a-package\n"
    pending.write_text("htop\n")
    assert profile.install_packages(run, pending)[0] and not pending.exists()


def test_cli_export_show_apply(box, tmp_path, monkeypatch):
    from sdrbox.cli import main

    monkeypatch.setattr(profile, "detect_features", lambda root=Path("/"), run=None: {"gpu": False})
    monkeypatch.setattr(profile, "installed", lambda *a, **k: True)
    arc = tmp_path / "cli.tar.gz"
    out = io.StringIO()
    assert main(["profile", "export", str(arc), "--package", "htop"], out) == 0
    assert "Wrote" in out.getvalue()
    out = io.StringIO()
    assert main(["profile", "show", str(arc)], out) == 0 and "Europe/Zurich" in out.getvalue()
    out = io.StringIO()
    assert main(["profile", "export", str(arc), "--package", "bad;name"], out) == 2
    root = make_root(tmp_path)
    out = io.StringIO()
    assert main(["profile", "apply", str(arc), "--root", str(root), "--dry-run"], out) == 0
    assert "would write" in out.getvalue() and not (root / "etc/sdrbox").exists()


def test_autoapply_waits_only_for_opted_in_disk_profiles(monkeypatch):
    calls = []
    monkeypatch.setattr(profile, "candidates", lambda run=None: calls.append(1) or [])
    monkeypatch.setattr(profile, "is_live", lambda: True)
    monkeypatch.setattr(profile.time, "sleep", lambda s: None)
    monkeypatch.setattr(profile, "disk_profiles_enabled", lambda live=None: False)
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run(), wait=5) == 0
    assert calls == [1] and "no profile to apply" in out.getvalue()
    calls.clear()
    monkeypatch.setattr(profile, "disk_profiles_enabled", lambda live=None: True)
    ticks = iter(range(100))
    monkeypatch.setattr(profile.time, "monotonic", lambda: next(ticks))
    assert profile.autoapply(io.StringIO(), run=fake_run(), wait=3) == 0
    assert len(calls) > 1


def test_disk_profiles_enabled(monkeypatch):
    monkeypatch.setattr(profile, "from_disk_allowed", lambda: False)
    monkeypatch.setattr(profile, "_read", lambda p: "boot=live quiet")
    assert not profile.disk_profiles_enabled(True)
    monkeypatch.setattr(profile, "_read", lambda p: "boot=live sdrbox.profile-from-disk=1")
    assert profile.disk_profiles_enabled(True) and not profile.disk_profiles_enabled(False)
    monkeypatch.setattr(profile, "from_disk_allowed", lambda: True)
    assert profile.disk_profiles_enabled(False)


def test_small_commands(monkeypatch, tmp_path):
    monkeypatch.setattr(profile, "candidates", lambda run=None, mount_disk=True: [])
    out = io.StringIO()
    assert profile.cmd_find(None, out) == 0 and "no profile" in out.getvalue()
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run()) == 0 and "no profile to apply" in out.getvalue()
    monkeypatch.setattr(profile, "cfg_partition", lambda run=None: None)
    with pytest.raises(profile.ProfileError, match="SDRBOXCFG"):
        profile.copy_to_stick(tmp_path / "x")
    monkeypatch.setattr(profile, "PACKAGES_PENDING", tmp_path / "none")
    out = io.StringIO()
    assert profile.cmd_packages(None, out) == 0 and "nothing" in out.getvalue()
    out = io.StringIO()
    assert profile.cmd_show(SimpleNamespace(file=str(tmp_path / "missing")), out) == 2


def test_export_to_disk_needs_a_data_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "data_dir", lambda *a: tmp_path)
    monkeypatch.setattr(storage, "mounted_device", lambda *a, **k: None)
    args = SimpleNamespace(
        name="x",
        to_disk=True,
        file=None,
        package=None,
        config="c",
        with_data=False,
        with_secrets=False,
        to_stick=False,
    )
    out = io.StringIO()
    assert profile.cmd_export(args, out) == 1 and "no data disk" in out.getvalue()
