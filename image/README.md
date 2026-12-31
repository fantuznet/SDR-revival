# USB images

Three kinds of image live here: the **USB installer** (below), which installs
the SDR box unattended and erases the disk; the **live USB image**
([Live USB image](#live-usb-image)), to try it without installing, keep
changes on the stick and install from there; and the **Raspberry Pi SD-card
images** ([Raspberry Pi SD-card images](#raspberry-pi-sd-card-images)).

## USB installer

A USB stick that installs Debian 13 or Ubuntu 26.04 on the SDR box PC and
sets it up by itself: hostname `sdrbox`, user `sdr`, SSH on, our `.deb`
packages installed and the first-boot wizard armed. Built for the day the i5
comes out of storage.

> [!CAUTION]
> **This stick ERASES THE WHOLE DISK of the PC it installs on.** Everything on
> that disk is lost: partitions, other systems, data. Unplug every disk you
> want to keep (and other USB drives) before you boot it, and never leave the
> stick in a PC you do not mean to wipe.
>
> Three guards stand in the way of an accident:
>
> 1. `build-iso.sh` refuses to build without `--erase-disk-ok`.
> 2. Nothing installs unless you pick the boot entry named
>    **SDR box: automatic install (ERASES DISK)**. The menu waits for Enter;
>    it has no countdown.
> 3. Review the disk before confirming. Debian asks *Write the changes to
>    disks?* and can ask separately about RAID, LVM or a new partition
>    table. Ubuntu asks *Continue with autoinstall? (yes/no)*. Decline
>    if you are unsure which disk will be erased.
>
> A `--no-confirm` build removes guards 2 and 3 (5-second countdown, no
> question). Use it only for a stick that stays in a drawer labelled as such.

## Build

Needs `xorriso`, `curl`, `openssl` and, for Debian, `gpg` (no root needed):

```sh
sudo apt install xorriso curl openssl gpg
scripts/build-debs.sh                       # optional: our packages into dist/
image/build-iso.sh debian --erase-disk-ok --ssh-key ~/.ssh/id_ed25519.pub
image/build-iso.sh ubuntu --erase-disk-ok --ssh-key ~/.ssh/id_ed25519.pub --keymap ch --timezone Europe/Zurich
```

The ISO, its `.sha256` and (when the password was generated) a
`.credentials.txt` land in `dist/image/`:

```text
dist/image/sdr-box-0.1.0-debian-13.8.0-amd64.iso
dist/image/sdr-box-0.1.0-ubuntu-26.04.1-amd64.iso
```

What the script does:

1. Downloads the pinned upstream ISO into `~/.cache/sdr-box-iso` and verifies it:
   Ubuntu against the SHA-256 pinned in the script (from
   `releases.ubuntu.com/26.04/SHA256SUMS`); Debian against `SHA256SUMS` whose
   GPG signature must come from the Debian CD signing key
   (`DF9B 9C49 EAA9 2984 3258 9D76 DA87 E80D 6294 BE9B`). Set
   `SDRBOX_DEBIAN_SHA256` to pin the Debian hash as well.
2. Renders the unattended config from the templates here, with your hostname,
   user, password hash, keymap and timezone.
3. Adds `/sdrbox/` to the ISO: the `.deb` files from `dist/` (or `--debs DIR`),
   a `git archive` of this repository, and the two late-install scripts.
4. Adds the boot entry and rebuilds the ISO with `xorriso ... -boot_image any
   replay`, which keeps the upstream BIOS and UEFI boot records and the hybrid
   MBR/GPT layout, so the same file boots from DVD or USB on either firmware.

| Option | Default | Meaning |
| --- | --- | --- |
| `--erase-disk-ok` | required | you have read the caution above |
| `--no-confirm` | off | zero-touch stick, see above; asks you to type `erase` |
| `--debs DIR` | `dist/` | `.deb` files to install; without any, first boot runs `scripts/01-install.sh` |
| `--build-debs` | off | run `scripts/build-debs.sh` first |
| `--ssh-key FILE` | none | public key(s) for `sdr`; recommended. With a key, SSH password login is turned off (the console still takes the password) |
| `--password-hash HASH` | generated | `openssl passwd -6`; without it a random password is printed, saved next to the ISO and expires at first login |
| `--hostname`, `--user` | `sdrbox`, `sdr` | |
| `--keymap`, `--timezone`, `--country` | `us`, `Etc/UTC`, `CH` | |
| `--iso FILE` | download | use an ISO you already have (still verified) |
| `--out DIR`, `--cache DIR` | `dist/image`, `~/.cache/sdr-box-iso` | where the ISO goes; where downloads are kept |
| `--render-only DIR` | | write the rendered config only (used by CI) |

## Write it to a USB stick

The ISO is a hybrid image: copy it byte for byte to the whole stick (not to
a partition). Any stick of 4 GB or more works.

Linux:

```sh
lsblk -d -o NAME,SIZE,MODEL,TRAN          # find the stick, e.g. /dev/sdX
sha256sum -c dist/image/sdr-box-*.iso.sha256
sudo dd if=dist/image/sdr-box-0.1.0-debian-13.8.0-amd64.iso of=/dev/sdX bs=4M conv=fsync status=progress
```

macOS: `diskutil list`, `diskutil unmountDisk /dev/diskN`, then
`sudo dd if=sdr-box-....iso of=/dev/rdiskN bs=4m`.
Windows, or if you prefer a GUI: balenaEtcher, Raspberry Pi Imager
("Use custom") or Rufus in **DD mode**.

## Install

1. Unplug every disk you want to keep. Plug in Ethernet (the installer and
   the `.deb` dependencies come from the distro mirror).
2. Boot from the stick (F12, F11 or Esc for the boot menu on most i5 boards).
   Secure Boot can stay on: the upstream signed boot loaders are kept.
3. Pick **SDR box: automatic install (ERASES DISK)** and press Enter.
4. Review each disk prompt (see the caution above). The rest runs unattended.
   about 10 to 20 minutes, then the PC reboots. Remove the stick.
5. `ssh sdr@sdrbox.local` (or the address your router shows). With a
   generated password you must change it at the first login.

After the install:

| Where | What |
| --- | --- |
| `/opt/sdr-box/src` | this repository, as built into the image |
| `/opt/sdr-box/media` | the payload copied from the stick (`.debs`, scripts) |
| `/var/log/sdr-box/install-image.log` | what the late-install step did |
| `sdrbox-firstboot.service` | the first-boot wizard (`sdrbox setup --firstboot`), when the `.debs` were on the stick |
| `sdr-box-components.service` | with the `.debs`: installs the PC's default components once at the first boot with network (`scripts/components.sh install-defaults`, without OpenWebRX+ and the desktop apps), log in `/var/log/sdr-box/firstboot.log` |
| `sdr-box-image-firstboot.service` | fallback when they were not: runs `scripts/01-install.sh` once, log in `/var/log/sdr-box/firstboot.log` |

Then plug in the radios and run the smoke test:
`/opt/sdr-box/src/scripts/05-smoke-test.sh` (receive only).

## Files

| File | Purpose |
| --- | --- |
| [build-iso.sh](build-iso.sh) | downloads, verifies, injects, rebuilds |
| [debian/preseed.cfg.in](debian/preseed.cfg.in) | Debian installer answers (preseed) |
| [ubuntu/autoinstall.yaml.in](ubuntu/autoinstall.yaml.in) | Subiquity autoinstall, placed at `/autoinstall.yaml` on the ISO |
| [common/late-command.sh](common/late-command.sh) | runs at the end of either installer, copies the payload in |
| [common/target-setup.sh](common/target-setup.sh) | runs inside the new system: `.debs`, source, first boot, SSH, keys |

How each distro is driven:

- **Debian**: the boot entry passes `auto=true priority=critical
  preseed/file=/cdrom/sdrbox/preseed.cfg` plus locale and keymap (asked before
  the file is read). The entry is added to GRUB (UEFI) and isolinux (BIOS).
  `preseed/late_command` runs `late-command.sh`, which uses `in-target`.
- **Ubuntu**: Subiquity reads `/autoinstall.yaml` from the root of the install
  media. Without `autoinstall` on the kernel command line it asks for
  confirmation first; a `--no-confirm` build adds it. Note that the stock
  *Try or Install Ubuntu Server* entry also finds the file and asks the same
  question. `late-commands` runs `late-command.sh`, which uses `curtin
  in-target`.

## CI

Every pull request renders both configs and checks them
(`debconf-set-selections -c` in a Debian 13 container for the preseed;
YAML, required keys and Subiquity's JSON schema for the autoinstall file),
and shellchecks the scripts. Building the ISOs downloads about 4 GB, so it is
not done on every pull request: the [image workflow](../.github/workflows/image.yml)
builds both on installer changes, on demand (**Actions → USB installer image →
Run workflow**) and for each release tag (started by
[Start release](../.github/workflows/start-release.yml)). These builds use a disposable hash.
CI checks the checksums, boot records and confirmation menu, then discards
the ISOs. Build a personal installer locally and keep its answer file and
ISO private. The public live images below are ready to download.

## Live USB image

`build-live.sh` makes a **live** stick: boot it on any PC to try the whole SDR
box without touching the PC's disk, keep your changes on the stick if you
like, and install it to a disk from there once you are happy. One image per
distribution and architecture; releases carry all four, built by the
[live image workflow](../.github/workflows/live-image.yml), which also
boots each one. The amd64 images are installed to an empty disk there too; the
arm64 ones run in slow emulation, and a failure of that on a release run is
reported but does not hold back the image:

| Image | Boots on |
| --- | --- |
| `sdr-box-X.Y.Z-live-debian-13-amd64.iso` | Intel/AMD 64-bit PCs, BIOS or UEFI, Secure Boot on or off |
| `sdr-box-X.Y.Z-live-ubuntu-26.04-amd64.iso` | the same |
| `sdr-box-X.Y.Z-live-debian-13-arm64.iso` | 64-bit ARM machines with UEFI (not the Raspberry Pi: use the SD-card images) |
| `sdr-box-X.Y.Z-live-ubuntu-26.04-arm64.iso` | the same |

Inside: the packages of `scripts/01-install.sh --with-debs` (drivers,
SoapySDR, GNU Radio, decoders, `sdrbox`, `sdrdsp`, the dashboard and the
first-boot wizard), SDR++ and Gqrx on a light Xfce desktop with a browser
for the dashboard, the firewall, SSH, the `sdrbox-live` tool, and the GPU
accelerator: `sdrdsp-vulkan` with the Vulkan loader and Mesa's drivers
(Intel, AMD, NVIDIA through nouveau/NVK, and lavapipe on the CPU), so
`sdrdsp accel` and `sdrdsp multi --accel auto` work out of the box
([docs/gpu.md](../docs/gpu.md)). Not inside: Docker and OpenWebRX+ (run
`sudo ./scripts/01-install.sh` from `/opt/sdr-box/src` on the installed
system to add them), NVIDIA's own driver and CUDA (see
[docs/gpu.md](../docs/gpu.md#live-images-and-cuda)).

Live sessions are built for running from RAM: the root filesystem is
zstd-compressed (several times faster to unpack than xz), compressed swap
in RAM (zram) stretches the memory, a data disk labelled `SDRBOX-DATA`
takes recordings and validation results, and a **profile** brings your
stations, keys and settings into a fresh RAM-only boot or a permanent install.
To use a trusted data disk profile on a live boot, add
`sdrbox.profile-from-disk=1` to the kernel command line. See
[docs/storage-and-profiles.md](../docs/storage-and-profiles.md).

Kept lean, so the image boots faster, copies to RAM sooner and leaves more
memory for the radios:

- **Small initramfs**: only what finding the stick and mounting the system
  needs (USB, disk, DVD and virtual machine drivers, file systems); graphics,
  network and server storage drivers and all firmware load a moment later
  from the system itself ([`slim-initrd.sh`](live/slim-initrd.sh)). Less for
  the PC's firmware to read from a slow stick.
- **SDR++ fallback**. GitHub Actions fetches the pinned release asset using
  the job's read-only token before starting the build container. Only the
  package enters the build. The installer checks the pinned SHA-256, package
  name and architecture before use. Local builds can still download the
  pinned package directly.
- **No duplicate or build-only files**: the root filesystem carries no second
  initramfs (the installer makes one for the installed system), no C
  compiler or build headers when nothing else needs them (they built the
  GPU accelerator, readsb and `bladeRF_adsb`; today the SDR++ package
  depends on the compiler, so it stays;
  [purge-build-tools.sh](purge-build-tools.sh)), no documentation
  (copyright notices stay), translations only for English, German, French
  and Italian, no wallpaper collection. Manual pages stay. dpkg keeps these
  paths out on upgrades too (`/etc/dpkg/dpkg.cfg.d/sdr-box-slim`; delete it
  to get them back).
- **Nothing rebuilt at every boot**: the hardware database, library cache
  and journal catalog are made when the image is built.
- **Live session only** (a systemd generator, never on an installed
  system): no package-list, man-db, fstrim or e2scrub timers, and the
  journal capped at 64 MB, since it lives in RAM (or on the stick). Boot
  with `sdrbox.live-tune=0` to turn this off. With a data disk plugged in,
  the journal is kept on it (`sdr-sd-card journal-link`, as on the Pi).

**Use a USB disk for data.** A live session writes into RAM, or into the
stick with persistence; sticks are slow and wear out. A USB disk (an SSD is
best) labelled `SDRBOX-DATA` takes recordings, decoded messages, logs,
caches and the settings profile, and is mounted on `/srv/sdr` as soon as
it is plugged in. Double-click **Use a USB disk for data**, or run
`sudo sdrbox-live data-disk`: it lists the file systems on other disks
(never the boot stick) and labels the one you pick, keeping its files.
Plug it into a different USB controller from the radios where you can.

### Write it to a stick

Any stick of 4 GB or more; 8 GB or more to keep changes. The stick is
overwritten. The first line below finds a damaged download;
[more checks](../docs/release-integrity.md#verify-a-download) say who built the file.

```sh
sha256sum --check sdr-box-*-live-debian-13-amd64.iso.sha256
lsblk                                   # find the stick, e.g. /dev/sdX
sudo dd if=sdr-box-X.Y.Z-live-debian-13-amd64.iso of=/dev/sdX bs=4M conv=fsync status=progress
```

On Windows or macOS use balenaEtcher or Rufus (DD mode). Afterwards the
stick shows a small drive called **SDRBOXCFG**.

### Log in

The image has no password and no key inside. In the live session the
desktop and the console log in as `sdr` without a password, and `sudo`
needs none; SSH refuses empty passwords, so it stays closed until you
open `sdrbox-credentials.txt` on the SDRBOXCFG drive (any computer can) and
fill in:

```text
password=your password            # SSH and sudo; also the installed system's login
ssh_key=ssh-ed25519 AAAA... you@laptop   # repeat for more keys; with a key, SSH takes keys only
```

Every live boot reads the file again. It stays on the stick, so prefer a
key if others may borrow it. The console shows the encrypted dashboard address
(`https://<hostname>:8080`), reachable from your LAN only (firewall). Verify
the displayed box's self-signed certificate before trusting it.

### Boot menu

| Entry | What it does |
| --- | --- |
| Try SDR box | the live system; nothing is kept at power-off |
| Try with persistence | the same, with changes kept on the stick (see below) |
| Try, copied to RAM | loads the whole system into memory (needs the image size plus about 2 GB of RAM, so 4 GB or more), so the stick can be pulled and its USB bandwidth goes to the radios |
| Try, safe graphics | `nomodeset`, for graphics cards that show a black screen |
| Install SDR box to a disk | starts the text installer on the first console |
| Try, console only | no desktop; also logs to the serial port |

The menu waits 5 seconds, and is also on the first serial port (115200
baud) for headless PCs.

### Keep changes on the stick (persistence)

In the live session double-click **Keep changes on this stick**, or run:

```sh
sudo sdrbox-live persistence            # asks once; --yes to skip the question
```

It adds a fourth partition labelled `persistence` in the free space behind
the image (1 GB or more needed) and leaves the image and SDRBOXCFG alone.
Then reboot and pick **Try with persistence**: stations, recordings,
installed packages and settings survive reboots. `sdrbox-live status` shows
whether persistence is on. Rewriting the image with `dd` removes it.

No room on the stick, or want it elsewhere? `sudo sdrbox-live persistence
--file /srv/sdr` puts a persistence file on the data disk (or any disk
with ext4, FAT or NTFS) instead. For the lighter option, a profile that
rebuilds your settings at each RAM-only boot, see
[docs/storage-and-profiles.md](../docs/storage-and-profiles.md).

### Install to a disk

Pick **Install SDR box to a disk** in the boot menu, double-click the
desktop icon, or run `sudo sdrbox-live install`. The installer:

1. lists the disks that can take it, numbered, with size, model, serial
   number, bus and what is on them (empty, or which file systems), and
   asks which one. It never offers the stick it runs from (also after a
   "copied to RAM" boot, when the stick is no longer mounted), an
   `SDRBOX-DATA` or persistence disk, a read-only disk or one too small
   for the system (twice its unpacked size, at least 8 GB); a disk named
   with `--disk` gets the same checks. On a PC with several disks, check the
   serial number against the disk's label;
2. shows the chosen disk again (model, size, serial, `/dev/disk/by-id`
   name, a note when it is a USB disk, and its partitions when it is not
   empty) and asks you to type the disk's name to confirm that
   **everything on it is erased**;
3. takes the password and keys from `sdrbox-credentials.txt`, or asks for a
   password; with neither, it makes a random one, shows it once and
   requires a change at the first login;
4. partitions the disk (GPT: BIOS boot, 512 MB EFI system partition, ext4
   root), copies the system exactly as shipped on the stick, removes the
   live-only parts (password-less sudo, desktop auto-login, live-boot), and
   installs GRUB for UEFI (signed shim for Secure Boot, plus the fallback
   path `EFI/BOOT`) or BIOS, with no network needed;
5. carries the live session's settings over as a profile: stations, SSH
   public keys, time zone, keyboard, extra packages (installed at the first
   boot). `--profile FILE` uses a saved profile, `--profile none` skips it.

Options for scripted installs: `--disk /dev/nvme0n1 --yes-erase
--password-file FILE --ssh-key FILE --hostname NAME --serial-console
--profile auto|none|FILE`. Unattended (`--yes-erase`), a disk that already
has partitions or file systems is refused unless you add
`--erase-existing`. `sudo sdrbox-live install-candidates` prints the disks
the installer would offer.
The installed system keeps hostname `sdrbox`, user `sdr`, SSH, the firewall
and the first-boot wizard, like a box set up with `01-install.sh`. It installs
security updates by itself, which the live session never does
([docs/security.md](../docs/security.md#updates)).

### Build it yourself

As root on a Debian 13 or Ubuntu 26.04 machine (or container) of the target
architecture, with network access to the mirror; about 12 GB of scratch
space and 20-40 minutes:

```sh
sudo apt install mmdebstrap squashfs-tools xorriso mtools dosfstools git debian-archive-keyring ubuntu-keyring
sudo image/build-live.sh debian                     # or: ubuntu
sudo image/build-live.sh ubuntu --arch arm64 --no-desktop
```

Results land in `dist/image/`: the ISO, its `.sha256` and the package list
(`.packages.txt`). Options: `--arch amd64|arm64` (default: this machine's),
`--no-desktop` (console only, smaller), `--out DIR`,
`--mirror URL`, `--comp xz|zstd` (default `auto`: zstd unless the ISO
would come near 2 GiB, then xz), `--hostname`,
`--user`, `--work DIR`, `--keep-work`.

How it is put together: `mmdebstrap` builds the root filesystem with
`live-boot` (on Ubuntu too, so both images behave the same),
`image/live/chroot-setup.sh` installs the software inside it, `mksquashfs`
packs it, and `xorriso` writes a hybrid ISO with an MBR partition table:
the ISO, the EFI system partition (the distribution's signed shim and
GRUB), and SDRBOXCFG. MBR rather than GPT leaves room to add the
persistence partition on the stick.

### Tests in CI

Pull requests that touch the live image build all four images. The
[static check](../scripts/ci/live-image-check.sh) looks at the partitions,
boot records, menu, SDRBOXCFG and the root filesystem (no password hash, no
SSH host keys, no token, root locked, size under GitHub's 2 GiB limit for
release files). On amd64 the [boot test](../scripts/ci/live-boot-test.sh)
runs the image in QEMU with KVM: the GRUB menu from DVD and stick under BIOS,
UEFI and UEFI with Secure Boot; the live session (SDR box, SSH, dashboard
on simulated radios, Vulkan accelerator, zram swap); persistence created,
written and read back across reboots; a FAT data disk labelled
`SDRBOX-DATA` mounted on `/srv/sdr`, a profile and a persistence file saved
on it, a fresh RAM-only boot that gets the profile back, and a boot that
uses the persistence file; a boot copied to RAM (toram); the installer
refusing the boot stick and the data disk; and installs to an empty disk
under BIOS and UEFI that carry the live session's settings over, each
booted to its login prompt. GitHub's arm64 runners have no KVM, so the arm64
images run in plain emulation, with the short list only: the GRUB menu under
UEFI and Secure Boot, and the live session.

If an SDR box or SSH unit fails, the job log includes its name and the
result reported by systemd. The check lists up to 16 such failures and
up to 16 other failed units. A failure to read the unit list also fails
the boot check. Each live step needs a complete serial console line
reporting `PASS`. The check accepts terminal setup codes and the journal
copy from the live service. A `FAIL` for the same step takes precedence even if a
timeout races the final result.

Each run also writes a performance report to the job summary
([`live-perf-report.sh`](../scripts/ci/live-perf-report.sh)): ISO, root
filesystem and initramfs sizes, the largest directories and the initramfs
content, and for the normal and the toram boot the time to the live root
and to `multi-user.target`, the RAM in use, and the slowest units and the
last ones the boot waited for. Compare it across pull requests before
adding anything big to the image.

## Raspberry Pi SD-card images

`build-pi.sh` makes a ready-to-boot microSD image for a Raspberry Pi 3 or 4
running as an *edge node*: a few radios with light decoders, and the
wideband radios lent to the main box over the network. What a Pi can carry,
first boot and use from the main box: [docs/raspberry-pi.md](../docs/raspberry-pi.md).
Nothing here erases a disk: you write the image to a card yourself.

```sh
sudo image/build-pi.sh raspios --ssh-key ~/.ssh/id_ed25519.pub   # Raspberry Pi OS Lite 64-bit
sudo image/build-pi.sh ubuntu  --ssh-key ~/.ssh/id_ed25519.pub   # Ubuntu Server 26.04 for Pi
```

Needs root, `curl xz-utils fdisk e2fsprogs git openssl`, and an arm64 host
(a Pi 4, an arm64 server or GitHub's arm64 runner), or `qemu-user-static` on
x86 (slow). Output in `dist/image/`:

```text
dist/image/sdr-box-0.4.0-pi-raspios-2026-12-24-arm64.img.xz
dist/image/sdr-box-0.4.0-pi-ubuntu-26.04.1-arm64.img.xz
```

What the script does:

1. Downloads the pinned upstream image into `~/.cache/sdr-box-iso` and checks
   its SHA-256: Raspberry Pi OS Lite from raspberrypi.com, Ubuntu from
   `cdimage.ubuntu.com/releases/26.04.1/release/SHA256SUMS`.
2. Grows the root partition by `--grow` MiB, loop-mounts the image and,
   in a chroot, runs [pi/chroot-setup.sh](pi/chroot-setup.sh): creates the
   login user (password hash, SSH key), then `scripts/01-install.sh --edge
   --with-debs` and `scripts/06-adsb.sh --no-map --airspy --bladerf`
   (readsb, `airspy_adsb`, `bladeRF_adsb` and the bladeRF 1 ADS-B FPGA
   images), then removes the compiler and headers that only the build needed
   ([purge-build-tools.sh](purge-build-tools.sh)). It also enables the
   first-boot wizard, automatic security updates
   ([common/security-updates.sh](common/security-updates.sh)), the
   [apt repository](../docs/apt-repository.md) for new releases and the firewall, installs SoapyRemote disabled until an
   exact management/VPN peer is configured, and removes the SSH host keys (the
   Pi makes its own at first boot).
3. Writes `user-data`, `network-config` and `meta-data` for cloud-init to the
   boot partition (hostname, time zone, keyboard, Wi-Fi). Both systems read
   them at first boot, and you can edit them on the card before that.
4. Trims, compresses with xz and writes the `.sha256` (plus a
   `.credentials.txt` when the password was generated).

| Option | Default | Meaning |
| --- | --- | --- |
| `raspios` or `ubuntu` | required | which upstream image |
| `--ssh-key FILE` | none | public key(s) for the user; turns SSH password login off |
| `--password-hash HASH` | generated | `openssl passwd -6`; without it a random password is printed, saved next to the image and expires at first login |
| `--hostname`, `--user` | `sdrbox-pi`, `sdr` | |
| `--timezone`, `--keymap` | `Etc/UTC`, `us` | |
| `--wifi-ssid`, `--wifi-password-file` | none | join a Wi-Fi network (stored in clear text in `network-config` on the card) |
| `--country CC` | `CH` | Wi-Fi regulatory domain |
| `--first-boot-credentials` | off | for published images: no password or key inside; the owner fills in `sdrbox-credentials.txt` on the boot partition before the first boot (else a random password is made and shown) |
| `--no-packages` | off | leave the software out; the Pi installs it at first boot over the network |
| `--no-adsb` | off | do not build readsb into the image |
| `--no-kiosk` | off | leave the touch kiosk out (cage, WebKitGTK, `sdr-kiosk.service`); with it, `sdrbox-kiosk.txt` on the boot partition sets it up ([docs/kiosk.md](../docs/kiosk.md)) |
| `--grow MIB` | 2048 | extra space for the software |
| `--img FILE` | download | use an upstream `.img.xz` you already have (still verified) |
| `--no-compress` | off | keep the plain `.img` |
| `--render-only DIR` | | write the cloud-init files only (used by CI) |

CI: every pull request renders the cloud-init files and validates them with
`cloud-init schema` on Debian 13 and Ubuntu 26.04 ("Pi image configs"), and
runs `01-install.sh --edge` natively on arm64 ("Pi edge install"). The
[Pi image workflow](../.github/workflows/pi-image.yml) builds both images on
an arm64 runner and checks what is inside them
([scripts/ci/pi-image-check.sh](../scripts/ci/pi-image-check.sh)). It then
boots each one on QEMU's emulated Pi 3 and logs in over SSH with a password
from `sdrbox-credentials.txt`
([scripts/ci/pi-boot-test.sh](../scripts/ci/pi-boot-test.sh); it works on a
downloaded image too, on any Linux PC). The emulator has no Pi firmware,
radios, Wi-Fi or touch screen, so those still need a real Pi. The workflow runs
for pull requests that touch them (test build of the release variant,
nothing kept), for every release (called by release.yml, built with
`--first-boot-credentials` and attached to the release), and on demand
(**Actions → Raspberry Pi image → Run workflow**). With *release_tag* the
images attach to that release. Without it, the same first-boot variant
is kept as an artifact for 14 days. Build personal images locally.

## Updating the pins

A weekly check ([`scripts/ci/base_images.py`](../scripts/ci/base_images.py))
compares the pins with the vendors' lists and opens an issue with the new file
names and checksums. Run it by hand to see the state of today.

- Ubuntu: take the new file name and hash from
  `https://releases.ubuntu.com/26.04/SHA256SUMS` and update `UBUNTU_VERSION`
  and `UBUNTU_SHA256`.
- Debian: set `DEBIAN_VERSION` to the new point release (for example 13.9.0);
  the signed `SHA256SUMS` is checked automatically.
- Raspberry Pi OS: take the newest *Raspberry Pi OS Lite (64-bit)* file name
  and SHA-256 from `https://www.raspberrypi.com/software/operating-systems/`
  and update `RASPIOS_DATE`, `RASPIOS_IMG` and `RASPIOS_SHA256` in
  `build-pi.sh`.
- Ubuntu for Raspberry Pi: `UBUNTU_PI_VERSION` and `UBUNTU_PI_SHA256` from
  `https://cdimage.ubuntu.com/releases/<version>/release/SHA256SUMS`
  (the `preinstalled-server-arm64+raspi` line).
