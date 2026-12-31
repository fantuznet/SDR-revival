# External data disk and box profiles

Two features that work the same on every SDR box: a PC installed from the
packages, the Debian and Ubuntu live USB images, the USB installer images
and the Raspberry Pi SD cards (Raspberry Pi OS and Ubuntu). Both come with
the `sdrbox` package, so an `apt upgrade` brings them to boxes that are
already installed.

- **Data disk**: plug in a disk labelled `SDRBOX-DATA` and recordings,
  workbench captures, validation results, backups and profiles go onto it.
- **Profile**: one small file with a box's settings (stations, SSH public
  keys, time zone, keyboard, extra packages, no passwords) that sets up
  another box, a permanent install or the next RAM-only live boot the same
  way.

## The data disk

Use one unmounted partition on a separate disk. Check its identity before
setting the label. Only one partition labelled `SDRBOX-DATA` may be present.
The first mount refuses existing folders with the names below to keep your
files out of automatic retention. The format option erases the partition.

```sh
sudo sdrbox storage prepare /dev/sdb1                 # keep the files, only set the label
sudo sdrbox storage prepare /dev/sdb1 --format exfat --yes   # or erase it (exfat, ext4 or vfat)
```

Pick the filesystem by where else the disk goes:

| Filesystem | Good for | Notes |
| --- | --- | --- |
| ext4 | Linux only, the fastest and safest | Linux owners and permissions; group `plugdev` may write |
| exFAT | Windows and macOS read it too | no 4 GiB file limit; mounted with user `sdr`, group `plugdev` as owners |
| FAT32 (vfat) | anything | files up to 4 GiB (a 10 MS/s IQ recording passes that in about 50 s) |
| NTFS | Windows disks | kernel `ntfs3` driver |

From then on, plugging the disk in mounts it on the data folder (`SDR_DATA`
in `/etc/sdr-box.conf`, `/srv/sdr` by default): the udev rule
`61-sdr-box-storage.rules` starts `sdr-box-storage@<disk>.service`, which
runs `sdrbox storage mount`. The stations, the health check's disk test,
the workbench, TDOA, fox hunt and the other panels use the same folder
unless `--data-dir` says otherwise. The desktop does not also mount it under
`/media`. At the first mount the disk gets this layout:

```text
iq/ decoded/ audio/ satellites/ projects/   what the stations and their jobs write
captures/                                   workbench captures (sdrbox captures list)
validation/<host>/                          bench reports and calibration logs
backups/                                    sdrbox backup archives
profiles/                                   profiles; sdrbox-profile.tar.gz is the boot profile
.sdrbox-data                                marks the disk as an SDR box data disk
```

Everyday commands:

```sh
sdrbox storage status        # which disk, mounted where, how full, boot profile or not
sudo sdrbox storage save     # backup + profile + validation results onto the disk
sudo sdrbox storage eject    # flush and unmount: safe to unplug
sudo sdrbox storage umount   # unmount only (what the unit runs when the disk goes away)
```

`sdrbox storage save` exports the profile into `profiles/`, makes it the
disk's boot profile, and copies reports and logs to `validation/<host>/`.
On filesystems with Linux permissions it also writes a private backup to
`backups/` and keeps the newest eight for this host. FAT, exFAT and NTFS
skip the private archive. Export profiles that include secrets or message
data directly to a private file. Keep the disk connected if it hosts the
running system's persistence or if the eject command reports an error.

Plug the disk in before starting long recordings: a job that already has a
file open keeps writing to the folder underneath until it opens the next
file. On a live USB session without a data disk, `/srv/sdr` is in RAM and is
gone at power-off; `sdrbox-live status` says so.

## Profiles

```sh
sdrbox profile export                       # ./sdrbox-profile-<host>-<time>.tar.gz
sdrbox profile export --package gqrx-sdr --package gpredict
sudo sdrbox profile export --to-disk        # onto the data disk, as its boot profile
sudo sdrbox profile export --to-stick       # onto the live stick (SDRBOXCFG partition)
sdrbox profile show FILE                    # what is inside
sudo sdrbox profile apply FILE --dry-run    # what would change
sudo sdrbox profile apply FILE              # set this box up from it
sdrbox profile find                         # profiles a boot would look at
```

What a profile holds:

| Part | From |
| --- | --- |
| stations and the rest of `/etc/sdrbox` | the stations file, regions, TDOA node lists, receivers files |
| portable box settings | `/etc/sdr-box.conf`, `/etc/sdrdsp/tx-bands.toml` |
| logs that describe the hardware | calibration log (ppm per device), TDOA fixes |
| SSH public keys | `~sdr/.ssh/authorized_keys` (added to the keys already there, never replacing them) |
| `profile.yaml` | hostname, time zone, keyboard, locale, extra packages, what the source box had (GPU accelerator, Docker, ADS-B, desktop) |

What it never holds: passwords or password hashes. The dashboard login token
(`/etc/sdrbox/token`, and any `*token*`, `*.key`, `*.pem`, `*secret*`,
`*password*` or `*.psk` file under `/etc/sdrbox`) the [accounts](accounts.md) of people
who log in by name, and OpenWebRX+'s users file (password hashes) are left out
unless you ask with `--with-secrets`; keep such a file private. The
decoded-message database comes only with `--with-data`.

Two host-local authorization choices are never exported, even with
`--with-secrets`: `/etc/default/sdrbox` (which can enable open-network, TX and
automatic disk import) and `/etc/sdrbox/tx-enabled`. Configure those choices
deliberately on each destination after reviewing its network and radio setup.

Applying a profile writes its files (an identical file is left alone; a
different one is kept as `<name>.before-restore-<time>`), sets hostname,
time zone, keyboard and locale (a zone or locale this system lacks is
skipped and reported), enables `sdrbox.service` when the box was already
configured, and installs the extra packages: right away when online,
otherwise at the next boot with network (`sdrbox-profile-packages.service`;
names that fail stay queued in the root-only
`/var/lib/sdrbox-profile/packages.pending`).
Features the source had and this box lacks are listed with how to add them
(for example the GPU accelerator: `01-install.sh --gpu`).

### Where a boot finds a profile

`sdrbox-profile.service` runs before first-boot setup, sdrbox and the desktop.
It applies the first profile it finds, once (the sha256 of the applied file
is kept in the root-only `/var/lib/sdrbox-profile/profile.applied`):

| Where | Used on |
| --- | --- |
| `/var/lib/sdrbox-profile/pending-profile.tar.gz` | every box (`sudo install -m 0600 FILE /var/lib/sdrbox-profile/pending-profile.tar.gz`, then reboot) |
| data disk: `profiles/sdrbox-profile.tar.gz` | Live boots with `sdrbox.profile-from-disk=1` on the kernel command line, or systems with `SDRBOX_PROFILE_FROM_DISK=1` in `/etc/default/sdrbox` |
| live stick, SDRBOXCFG partition: `sdrbox-profile.tar.gz` | Live sessions when the unique configuration partition can be matched to the boot stick |
| `/boot/firmware/sdrbox-profile.tar.gz` | a box not yet configured (a fresh Raspberry Pi card) |

The units run `sdrbox profile autoapply` at boot and
`sdrbox profile packages` for the queued extra packages, once online; you
can run both by hand.

A data disk can supply settings and SSH keys. Only enable automatic import
with a trusted disk connected. A checksum detects corruption but does not
identify who made the profile. For custom destination paths, review the
archive first with `sdrbox profile apply FILE --dry-run` and apply it manually.
Every boot-time profile is first copied into root-owned staging and may write
only the standard sdrbox destinations; the manual command remains the explicit
route for a profile containing custom paths. Automatic profiles are limited to
512 MiB compressed, 1 GiB per member, 2 GiB expanded and 10,000 members. This
is ample for settings and logs while keeping an unattended Raspberry Pi boot
bounded; use the reviewed manual command for a larger data-bearing profile.
File contents are streamed during verify and restore rather than loaded whole
into memory.

On an installed system, unattended data-disk import additionally requires a
POSIX filesystem whose `profiles/` directory and boot profile are root-owned
and not group/other-writable. Filesystems such as exFAT cannot express that
trust boundary: inspect their profile with `--dry-run`, then apply it manually
or restage it with the root-only `sudo install` command above. Live media can
still use an explicitly opted-in physical data disk because that session is
already treating the attached disk as its configuration source.

The former `/var/lib/sdrbox/pending-profile.tar.gz` location is intentionally
not migrated or read: its parent belongs to the `sdr` service account, which
could replace a root service's input. Restage an old pending profile explicitly
with the `sudo install` command above after reviewing it.

### Three ways to use it

**RAM-only live boots that come back the same.** Boot the live stick (any
menu entry, also "copied to RAM"), plug in the data disk, set the box up,
then `sudo sdrbox storage save`. On a later boot with the trusted disk
connected, edit the GRUB entry and append `sdrbox.profile-from-disk=1` to
the kernel line. This applies the boot profile before sdrbox starts, so a fresh RAM
session has your stations, keys, time zone and keyboard, and installs your
extra packages once online. Nothing is written to the stick. Without a data
disk, `sudo sdrbox profile export --to-stick` puts the profile on the
stick's small SDRBOXCFG partition instead (16 MiB, enough without
`--with-data`).

**A permanent install with the same settings.** The live installer
(`sudo sdrbox-live install`, or the boot menu entry) carries the running live
session's profile over to the installed system by default
(`--profile auto`). Use `--profile FILE` for a saved one, or `--profile none`
for a plain install. Extra packages are installed at the first boot of the
installed system. On a PC installed another way, run
`sudo sdrbox profile apply FILE`.

**A Raspberry Pi card.** Write the image, then copy `sdrbox-profile.tar.gz`
onto the card's boot partition next to `sdrbox-credentials.txt`. The first
boot applies it before the setup wizard, which then leaves your stations
alone.

## Persistence on the data disk

Live sessions can also keep all changes (installed packages, home folder,
everything) in a file on the data disk instead of a partition on the stick:

```sh
sudo sdrbox-live persistence --file /srv/sdr --size 8192
```

This makes `/srv/sdr/persistence` (an ext4 image) at the top of the disk.
Boot "Try with persistence" with the disk plugged in and live-boot uses it.
On FAT the file is at most 4 GiB; on ext4 or NTFS up to 64 GiB. Prefer an
ext4 data disk for this: live-boot mounts the disk itself before sdrbox
does, and on FAT, exFAT or NTFS that mount belongs to root, so jobs running
as `sdr` cannot write recordings to it during persistence boots. A profile is
lighter (a few KiB, rebuilt at each boot) and survives image upgrades; a
persistence file keeps everything, including things a profile does not
know about, but belongs to one image version.

## What moves to the data disk

When the system runs from an SD card, eMMC or a live session (RAM), the
data disk also takes the busy writers the system would otherwise keep on
the card or lose at power-off (`SDR_OFFLOAD=auto` in `/etc/sdr-box.conf`;
`1` does it on any box, `0` never):

| What | On the data disk | Without it |
| --- | --- | --- |
| Recordings, decoder output, captures | the data folder itself | the system disk, card or RAM |
| Decoded-message database, and beside it `reception.db` ([3D reception map](reception-3d.md)), `networks.db` ([network history](network-watch.md#history-over-days)), `occupancy.db` ([band occupancy](band-occupancy.md)) and `radiohistory.db` ([radio history](monitoring.md#radio-history)) | `state/<hostname>/messages.db` (copied from the old one the first time) | `/var/lib/sdrbox/messages.db` |
| System journal | `state/<hostname>/journal`, on ext4, xfs, btrfs or f2fs | RAM |

The journal moves only where `/var/log/journal` links to
`/run/sdr-box-journal`, which the SD-card low-write mode sets up
(`sudo sdr-sd-card install`, built into the Raspberry Pi images; `sudo
sdr-sd-card journal-link` does just this part). `sdrbox storage mount`
binds the disk's journal folder there and asks journald to write to it;
`umount` and `eject` give it back to RAM first.

sdrbox restarts once after the disk is mounted so the database follows it;
`sdrbox storage eject` stops sdrbox, unmounts and starts it again, and a disk
pulled out without eject makes sdrbox restart on the system disk's
database. The two databases are never merged: each keeps what was decoded
while it was in use. `sdrbox storage status` and `sdrbox doctor` show where
each of these is now, and warn when a card or live session has no data disk
(`SDR_DISK_HINT=0` to silence it; the dashboard and kiosk show the same
warning in the health table).

## Memory and speed on live sessions

- The root filesystem is compressed with zstd, which unpacks several times
  faster than xz: quicker boots, program starts and "copied to RAM" copies.
  An image that would come near GitHub's 2 GiB release file limit falls back
  to xz (`sdrbox-live status` shows which).
- Every SDR box has compressed swap in RAM (zram, zstd, half the RAM up to
  4 GiB, from `systemd-zram-generator`), so a live session or a 1 GB Pi runs
  longer before memory runs out, without writing to the stick or card.
- "Try, copied to RAM" (`toram`) needs the image size plus about 2 GiB of
  RAM; it frees the stick's USB bandwidth for the radios.
- The usbfs buffer limit is lifted and USB autosuspend is off on every box
  (tmpfiles rule of the `sdrbox` package), so several radios stream at once.
