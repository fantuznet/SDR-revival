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
    (etc / "transmitters.json").write_text('{"0011": "HB9XYZ"}\n')
    (src / "accounts.json").write_text('{"accounts": ["scrypt$15"]}\n')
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
        backup.Item("accounts", src / "accounts.json", "file"),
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
    (box.etc / "tx-enabled").write_text("enabled\n")
    out = box.tmp / "p.tar.gz"
    manifest = profile.export(
        Path("x"), out, name="shack", packages=["htop"], run=fake_run(["sdrdsp-vulkan"])
    )
    files = members(out)
    assert "items/sdrbox-etc/stations.yaml" in files
    assert "items/sdrbox-etc/token" not in files
    assert "items/sdrbox-etc/node-a.token" not in files
    assert "items/sdrbox-etc/tx-enabled" not in files
    assert not any(n.startswith("items/openwebrx") for n in files)
    assert not any(
        s in data
        for data in files.values()
        for s in (b"secret-token", b"other-secret", b"$6$", b"HB9XYZ", b"scrypt")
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
    assert "items/accounts" in files and "items/sdrbox-etc/transmitters.json" in files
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
    pending = root / "var/lib/sdrbox-profile/packages.pending"
    assert pending.read_text() == "gqrx-sdr\n"
    assert pending.stat().st_mode & 0o777 == 0o600
    assert pending.parent.stat().st_mode & 0o777 == 0o700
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


def test_automatic_profile_has_a_tighter_budget_than_manual_apply(box, monkeypatch):
    archive = box.tmp / "large-for-auto.tar.gz"
    profile.export(Path("x"), archive, run=fake_run())
    assert profile.read_archive(archive)[0]["format"] == profile.FORMAT
    monkeypatch.setattr(profile, "MAX_AUTOMATIC_MEMBER_BYTES", 1)
    with pytest.raises(profile.ProfileError, match=r"member .* limit"):
        profile.read_archive(archive, automatic=True)


def test_automatic_destinations_are_exact_and_non_overlapping():
    allowed = profile.automatic_items()
    identities = {(item.name, item.path, item.kind) for item in allowed}
    assert len(identities) == len(allowed)
    directories = [item.path for item in allowed if item.kind == "dir"]
    assert not any(
        item.path != directory and item.path.is_relative_to(directory)
        for item in allowed
        for directory in directories
    )
    assert "sdrbox-defaults" not in {item.name for item in allowed}


def test_profile_items_leave_host_local_defaults_out(monkeypatch):
    monkeypatch.setattr(
        backup,
        "default_items",
        lambda path: [
            backup.Item("sdrbox-defaults", Path("/etc/default/sdrbox"), "file"),
            backup.Item("box-settings", Path("/etc/sdr-box.conf"), "file"),
        ],
    )
    monkeypatch.setattr(profile, "login_user", lambda root=Path("/"): ("sdr", Path("/home/sdr")))
    # The login user's public authorized_keys remains portable; only the
    # machine-local service defaults are excluded.
    assert [item.name for item in profile.items(Path("x"))] == [
        "box-settings",
        "ssh-keys",
    ]


def test_automatic_profile_rejects_host_local_tx_switch(monkeypatch):
    item = backup.Item("sdrbox-etc", Path("/etc/sdrbox"), "dir")
    monkeypatch.setattr(profile, "automatic_items", lambda: [item])
    manifest = {
        "items": [{"name": item.name, "path": str(item.path), "kind": item.kind}],
        "checksums": {"items/sdrbox-etc/./tx-enabled": "0" * 64},
    }
    with pytest.raises(profile.ProfileError, match="TX enablement"):
        profile._check_automatic_destinations(manifest)


def test_profile_resource_fields_are_bounded(monkeypatch):
    base = {"format": 1, "system": {}, "features": {}, "packages": []}
    monkeypatch.setattr(profile, "MAX_PROFILE_PACKAGES", 2)
    assert any(
        "at most" in error for error in profile.validate({**base, "packages": ["aa", "bb", "cc"]})
    )
    assert any(
        "features" in error
        for error in profile.validate({**base, "features": ["not", "a", "mapping"]})
    )


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_authorized_keys_merge_stays_in_held_directory(tmp_path, monkeypatch):
    ssh = tmp_path / "home/.ssh"
    ssh.mkdir(parents=True)
    target = ssh / "authorized_keys"
    target.write_text("profile-key\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "authorized_keys").write_text("outside-key\n")
    parked = ssh.with_name(".ssh-parked")
    real_temporary = backup._temporary_at

    def swap_parent(parent_fd, name):
        ssh.rename(parked)
        ssh.symlink_to(outside, target_is_directory=True)
        return real_temporary(parent_fd, name)

    monkeypatch.setattr(backup, "_temporary_at", swap_parent)
    profile.merge_keys(target, "existing-key\n")
    assert (outside / "authorized_keys").read_text() == "outside-key\n"
    assert (parked / "authorized_keys").read_text().splitlines() == [
        "existing-key",
        "profile-key",
    ]


def test_authorized_keys_merge_caps_line_count(tmp_path, monkeypatch):
    target = tmp_path / ".ssh/authorized_keys"
    target.parent.mkdir()
    target.write_text("profile-key\n")
    monkeypatch.setattr(profile, "MAX_AUTHORIZED_KEYS_LINES", 2)
    with pytest.raises(profile.ProfileError, match="more than 2 lines"):
        profile.merge_keys(target, "one\ntwo\n")


def test_autoapply_pending_profile(box, monkeypatch):
    state = box.tmp / "state"
    state.mkdir()
    pending = state / "pending-profile.tar.gz"
    applied_archive = state / "profile-applied.tar.gz"
    profile.export(Path("x"), pending, run=fake_run())
    monkeypatch.setattr(profile, "PENDING", pending)
    monkeypatch.setattr(profile, "APPLIED_ARCHIVE", applied_archive)
    monkeypatch.setattr(profile, "is_live", lambda: False)
    monkeypatch.setattr(profile, "configured", lambda: True)
    monkeypatch.setattr(profile, "automatic_items", lambda: profile.items(Path("x"), True, True))
    monkeypatch.setattr(profile, "_private_automatic_source", lambda path, where: False)
    applied = []

    def apply_staged(path, run=None, _snapshot=True):
        assert path != pending
        assert not _snapshot
        applied.append(path.read_bytes())
        return ["ok"]

    monkeypatch.setattr(profile, "apply", apply_staged)
    monkeypatch.setattr(profile, "already_applied", lambda path, root=Path("/"): False)
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run()) == 0
    assert applied == [applied_archive.read_bytes()] and "pending" in out.getvalue()
    assert not pending.exists() and applied_archive.exists()


def test_autoapply_rejects_custom_destinations_for_pending_and_removable(box, monkeypatch):
    archive = box.tmp / "custom.tar.gz"
    profile.export(Path("x"), archive, run=fake_run())
    monkeypatch.setattr(profile, "candidates", lambda run=None: [(archive, "test input")])
    monkeypatch.setattr(profile, "already_applied", lambda path, root=Path("/"): False)
    monkeypatch.setattr(profile, "automatic_items", lambda: [])
    called = []
    monkeypatch.setattr(profile, "apply", lambda *a, **k: called.append(1))
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run()) == 1
    assert "custom profile destinations require manual review" in out.getvalue()
    assert called == []


def test_installed_autoapply_rejects_service_owned_data_disk_profile(box, monkeypatch):
    archive = box.tmp / "service-owned.tar.gz"
    profile.export(Path("x"), archive, run=fake_run())
    archive.chmod(0o660)
    monkeypatch.setattr(profile, "candidates", lambda run=None: [(archive, "data disk")])
    monkeypatch.setattr(profile, "is_live", lambda: False)
    called = []
    monkeypatch.setattr(profile, "apply", lambda *args, **kwargs: called.append(1))
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run()) == 1
    assert "root-owned and private" in out.getvalue()
    assert called == []


def test_live_opt_in_treats_physical_data_disk_as_trusted(box, monkeypatch):
    archive = box.tmp / "live-media.tar.gz"
    profile.export(Path("x"), archive, run=fake_run())
    monkeypatch.setattr(profile, "candidates", lambda run=None: [(archive, "data disk")])
    monkeypatch.setattr(profile, "is_live", lambda: True)
    monkeypatch.setattr(profile, "automatic_items", lambda: profile.items(Path("x"), True, True))
    monkeypatch.setattr(profile, "already_applied", lambda path, root=Path("/"): False)
    called = []

    def apply_staged(path, run=None, _snapshot=True):
        assert not _snapshot and path != archive
        called.append(path.read_bytes())
        return ["ok"]

    monkeypatch.setattr(profile, "apply", apply_staged)
    out = io.StringIO()
    assert profile.autoapply(out, run=fake_run()) == 0
    assert called and "data disk" in out.getvalue()


def test_pending_candidate_must_not_be_a_symlink(monkeypatch, tmp_path):
    target = tmp_path / "profile.tar.gz"
    target.write_bytes(b"profile")
    pending = tmp_path / "pending-profile.tar.gz"
    pending.symlink_to(target)
    monkeypatch.setattr(profile, "PENDING", pending)
    monkeypatch.setattr(profile, "is_live", lambda: False)
    monkeypatch.setattr(profile, "configured", lambda: True)
    assert profile.candidates(run=fake_run()) == []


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


def test_publish_refuses_destination_link(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"profile")
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    destination = tmp_path / "profile.tar.gz"
    destination.symlink_to(victim)
    with pytest.raises(profile.ProfileError, match="non-regular profile destination"):
        profile._publish(source, destination)
    assert victim.read_bytes() == b"keep"


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_publish_stays_in_held_directory_during_parent_swap(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"profile")
    destination_dir = tmp_path / "profiles"
    destination_dir.mkdir()
    parked = tmp_path / "profiles-parked"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "saved.tar.gz").write_bytes(b"outside")
    real_copy = profile.shutil.copyfileobj

    def swap_after_copy(src, dst, *args, **kwargs):
        result = real_copy(src, dst, *args, **kwargs)
        destination_dir.rename(parked)
        destination_dir.symlink_to(outside, target_is_directory=True)
        return result

    monkeypatch.setattr(profile.shutil, "copyfileobj", swap_after_copy)
    profile._publish(source, destination_dir / "saved.tar.gz")
    assert (parked / "saved.tar.gz").read_bytes() == b"profile"
    assert (outside / "saved.tar.gz").read_bytes() == b"outside"


def test_private_state_write_refuses_existing_link(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    state = tmp_path / "state"
    state.mkdir()
    destination = state / "packages.pending"
    destination.symlink_to(victim)
    with pytest.raises(profile.ProfileError, match="non-regular state destination"):
        profile._write_private(destination, "curl\n")
    assert victim.read_text() == "keep"


def test_mark_applied_remains_best_effort_for_unprivileged_export(tmp_path, monkeypatch):
    archive = tmp_path / "profile.tar.gz"
    archive.write_bytes(b"profile")
    monkeypatch.setattr(profile, "sha256", lambda path: "digest")
    monkeypatch.setattr(
        profile,
        "_write_private",
        lambda *args, **kwargs: (_ for _ in ()).throw(profile.ProfileError("not permitted")),
    )
    profile.mark_applied(archive)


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


def test_packages_without_root_says_so(monkeypatch, tmp_path):
    pending = tmp_path / "packages.pending"
    pending.write_text("htop\n")
    monkeypatch.setattr(profile, "PACKAGES_PENDING", pending)

    def refuse(self, *a, **k):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_text", refuse)
    out = io.StringIO()
    assert profile.cmd_packages(None, out) == 1 and "sudo" in out.getvalue()
    assert pending.exists()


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
