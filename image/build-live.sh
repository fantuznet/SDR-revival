#!/usr/bin/env bash
# Build a live USB image of the SDR box: boot it to try everything without
# installing, keep changes on the stick (optional persistence), and install it
# to a disk from there when you are happy.
#
#   sudo image/build-live.sh <debian|ubuntu> [options]
#
# The image is built from scratch with mmdebstrap: Debian 13 "trixie" or
# Ubuntu 26.04 "resolute", the full SDR box software (scripts/01-install.sh
# --with-debs, without Docker), an Xfce desktop with SDR++, Gqrx and a browser
# for the dashboard, live-boot, and a hybrid ISO that boots from a USB stick
# or DVD on BIOS and UEFI PCs (Secure Boot through the distribution's signed
# shim and GRUB). See image/README.md, section "Live USB image".
#
# No password, key or token is baked in: the live user "sdr" has an empty
# password (console and desktop only; SSH refuses empty passwords), and the
# small SDRBOXCFG partition on the stick holds sdrbox-credentials.txt for SSH
# and for the installed system, as on the Raspberry Pi images.
#
# Building needs root (chroot, mounts) on a Debian or Ubuntu host with
# mmdebstrap, squashfs-tools, xorriso, mtools and dosfstools, and network
# access to the distribution mirror. Build arm64 images on an arm64 host.
# The GitHub workflow live-image.yml builds inside debian:trixie and
# ubuntu:26.04 containers.
#
# Options:
#   --arch ARCH            amd64 (default: this machine) or arm64 (UEFI only)
#   --no-desktop           console only (smaller; the dashboard is reached from
#                          another computer)
#   --mirror URL           distribution mirror (default: deb.debian.org,
#                          archive.ubuntu.com or ports.ubuntu.com)
#   --out DIR              output directory (default: dist/image)
#   --work DIR             parent for a private scratch directory (~12 GB)
#   --hostname NAME        default: sdrbox
#   --user NAME            default: sdr
#   --comp auto|xz|zstd    squashfs compression. auto (default): zstd, which
#                          unpacks several times faster (boot, toram, every
#                          program start), unless the image would come near
#                          GitHub's 2 GiB file limit; then xz, the smallest
#   --keep-work            keep the scratch directory (rootfs, ISO tree)
#   -h, --help
set -euo pipefail

HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

say()  { printf '==> %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*" >&2; }
die()  { printf '[FAIL] %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
usage() { sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; }

DISTRO="${1:-}"
case "$DISTRO" in
  debian|ubuntu) shift ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
DESKTOP=1; MIRROR=""; OUT_DIR="$REPO/dist/image"; WORK=""; KEEP_WORK=0
HOSTNAME_="sdrbox"; USERNAME="sdr"; COMP=auto
while [[ $# -gt 0 ]]; do
  case "$1" in
    --arch) ARCH="${2:?}"; shift ;;
    --no-desktop) DESKTOP=0 ;;
    --mirror) MIRROR="${2:?}"; shift ;;
    --out) OUT_DIR="${2:?}"; shift ;;
    --work) WORK="${2:?}"; shift ;;
    --hostname) HOSTNAME_="${2:?}"; shift ;;
    --user) USERNAME="${2:?}"; shift ;;
    --comp) COMP="${2:?}"; shift ;;
    --keep-work) KEEP_WORK=1 ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1 (see --help)" ;;
  esac
  shift
done

[[ "$ARCH" == amd64 || "$ARCH" == arm64 ]] || die "Bad --arch: $ARCH (amd64 or arm64)"
[[ "$HOSTNAME_" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "Bad --hostname: $HOSTNAME_"
[[ "$USERNAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "Bad --user: $USERNAME"
[[ "$COMP" == auto || "$COMP" == xz || "$COMP" == zstd ]] || die "Bad --comp: $COMP"
[[ -z "$MIRROR" || "$MIRROR" =~ ^https?://[A-Za-z0-9./_-]+$ ]] || die "Bad --mirror: $MIRROR"

# ------------------------------------------------------------------ distro
case "$DISTRO" in
  debian)
    SUITE=trixie; DISTRO_VERSION=13; PRETTY="Debian 13"
    COMPONENTS="main contrib non-free-firmware"
    MIRROR="${MIRROR:-http://deb.debian.org/debian}"
    SOURCES=(
      "deb $MIRROR $SUITE $COMPONENTS"
      "deb $MIRROR $SUITE-updates $COMPONENTS"
      "deb http://security.debian.org/debian-security $SUITE-security $COMPONENTS"
    )
    KERNEL="linux-image-$ARCH"
    KEYRING_PKG=debian-archive-keyring
    ;;
  ubuntu)
    SUITE=resolute; DISTRO_VERSION=26.04; PRETTY="Ubuntu 26.04"
    COMPONENTS="main restricted universe"
    if [[ $ARCH == amd64 ]]; then
      MIRROR="${MIRROR:-http://archive.ubuntu.com/ubuntu}"; SECURITY="http://security.ubuntu.com/ubuntu"
    else
      MIRROR="${MIRROR:-http://ports.ubuntu.com/ubuntu-ports}"; SECURITY="$MIRROR"
    fi
    SOURCES=(
      "deb $MIRROR $SUITE $COMPONENTS"
      "deb $MIRROR $SUITE-updates $COMPONENTS"
      "deb $SECURITY $SUITE-security $COMPONENTS"
    )
    KERNEL="linux-image-generic"
    KEYRING_PKG=ubuntu-keyring
    ;;
esac

case "$ARCH" in
  amd64) EFI_ARCH=x64;  GRUB_EFI=x86_64-efi; EFI_BOOT=BOOTX64.EFI ;;
  arm64) EFI_ARCH=aa64; GRUB_EFI=arm64-efi;  EFI_BOOT=BOOTAA64.EFI ;;
esac

# Must install, or the build stops. mmdebstrap's "important" variant adds
# systemd, apt and the usual base tools.
MUST=(
  systemd-sysv udev dbus initramfs-tools live-boot live-boot-initramfs-tools
  "$KERNEL" sudo locales console-setup keyboard-configuration tzdata
  network-manager openssh-server ca-certificates curl python3
  squashfs-tools rsync dosfstools e2fsprogs fdisk efibootmgr
  grub-common grub2-common "grub-efi-$ARCH-bin"
)
[[ $ARCH == amd64 ]] && MUST+=(grub-pc-bin)

# ------------------------------------------------------------------ host checks
[[ $EUID -eq 0 ]] || die "Building the image needs root (chroot, mounts): run it with sudo"
for t in mmdebstrap mksquashfs xorriso mkfs.vfat mcopy mmd chroot mount umount sha256sum git; do
  have "$t" || die "Missing $t (apt install mmdebstrap squashfs-tools xorriso mtools dosfstools git $KEYRING_PKG)"
done
HOST_ARCH="$(dpkg --print-architecture 2>/dev/null || echo unknown)"
[[ "$HOST_ARCH" == "$ARCH" ]] || warn "Building $ARCH on a $HOST_ARCH host: needs qemu-user-static and is much slower"

REPO_VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$REPO/sdrbox/pyproject.toml" | head -n1)"
NAME="sdr-box-${REPO_VERSION:-dev}-live-${DISTRO}-${DISTRO_VERSION}-${ARCH}"
[[ $DESKTOP == 1 ]] || NAME+="-console"
OUT="$OUT_DIR/$NAME.iso"

# Only remove a directory we created. --work may already contain other builds.
WORK_PARENT="${WORK:-/var/tmp}"
mkdir -p -- "$WORK_PARENT" "$OUT_DIR"
WORK="$(mktemp -d -- "$WORK_PARENT/sdr-box-live.XXXXXXXX")"
ROOT="$WORK/rootfs"; ISO_DIR="$WORK/iso"

cleanup() {
  set +e
  if [[ -d "$ROOT" ]]; then
    [[ -e "$ROOT/etc/resolv.conf.sdrbox" || -L "$ROOT/etc/resolv.conf.sdrbox" ]] && mv -fT "$ROOT/etc/resolv.conf.sdrbox" "$ROOT/etc/resolv.conf"
    rm -f "$ROOT/usr/sbin/policy-rc.d"
    for m in run tmp sys proc dev/pts dev; do
      if mountpoint -q "$ROOT/$m"; then
        umount "$ROOT/$m" || { warn "Could not unmount $ROOT/$m. Keeping $WORK"; return; }
      fi
    done
  fi
  if [[ $KEEP_WORK == 0 ]]; then rm -rf --one-file-system -- "$WORK"; else say "Scratch kept in $WORK"; fi
}
trap cleanup EXIT

# ------------------------------------------------------------------ rootfs
say "Building the $PRETTY $ARCH root filesystem with mmdebstrap"
mmdebstrap --mode=root --variant=important --architectures="$ARCH" \
  --components="${COMPONENTS// /,}" \
  --aptopt='APT::Install-Recommends "false"' \
  --aptopt='Acquire::Retries "5"' \
  --include="$(IFS=,; echo "${MUST[*]}")" \
  "$SUITE" "$ROOT" "${SOURCES[@]}"

# ------------------------------------------------------------------ chroot setup
MEDIA="$ROOT/opt/sdr-box/media"
mkdir -p "$MEDIA" "$ROOT/opt/sdr-box/src"
if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  git -C "$REPO" archive --format=tar HEAD | tar -x -C "$ROOT/opt/sdr-box/src"
else
  tar -c -C "$REPO" --exclude=./dist --exclude=./.git . | tar -x -C "$ROOT/opt/sdr-box/src"
fi
cp "$HERE/live/chroot-setup.sh" "$HERE/live/sdrbox-live.sh" "$HERE/live/slim-initrd.sh" "$MEDIA/"
cp -r "$HERE/live/files" "$MEDIA/files"
cat > "$MEDIA/image.env" <<EOF
SDRBOX_IMAGE_USER=$USERNAME
SDRBOX_IMAGE_HOSTNAME=$HOSTNAME_
SDRBOX_IMAGE_DISTRO=$DISTRO
SDRBOX_IMAGE_ARCH=$ARCH
SDRBOX_IMAGE_DESKTOP=$DESKTOP
SDRBOX_IMAGE_NAME=$NAME
SDRBOX_IMAGE_PRETTY="SDR box ${REPO_VERSION:-dev} live ($PRETTY $ARCH)"
EOF

for d in dev dev/pts proc sys; do mount --bind "/$d" "$ROOT/$d"; done
mount -t tmpfs tmpfs "$ROOT/run"
mount -t tmpfs tmpfs "$ROOT/tmp"
mv -fT "$ROOT/etc/resolv.conf" "$ROOT/etc/resolv.conf.sdrbox" 2>/dev/null || true
cp -L /etc/resolv.conf "$ROOT/etc/resolv.conf"
# Packages must not start services inside the build.
printf '#!/bin/sh\nexit 101\n' > "$ROOT/usr/sbin/policy-rc.d"; chmod 0755 "$ROOT/usr/sbin/policy-rc.d"

say "Installing the SDR box software inside the image"
# A clean environment inside the image: only the proxy settings pass.
CHROOT_ENV=(env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root TERM=dumb)
for v in http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY; do
  [[ -n "${!v:-}" ]] && CHROOT_ENV+=("$v=${!v}")
done
# Only the package crosses into the build's tmpfs. Never copy credentials
# into the chroot or add the downloaded .deb to the resulting filesystem.
if [[ -n ${SDRBOX_SDRPP_DEB:-} ]]; then
  install -m 0644 "$SDRBOX_SDRPP_DEB" "$ROOT/run/sdrpp.deb"
  CHROOT_ENV+=(SDRBOX_SDRPP_DEB=/run/sdrpp.deb)
fi
"${CHROOT_ENV[@]}" chroot "$ROOT" /bin/bash /opt/sdr-box/media/chroot-setup.sh

# The ISO's own lean initramfs (image/live/slim-initrd.sh, run with the
# image's tools). The root filesystem keeps none: the ISO has it, and the
# installer makes the usual one for the installed system.
KVER="$(find "$ROOT/boot" -maxdepth 1 -name 'vmlinuz-*' -printf '%f\n' | sed 's/^vmlinuz-//' | sort -V | tail -n1)"
[[ -n "$KVER" && -f "$ROOT/boot/initrd.img-$KVER" ]] || die "No kernel or initrd in the image"
cp "$HERE/live/slim-initrd.sh" "$ROOT/tmp/slim-initrd.sh"
say "Making the live initramfs lean"
"${CHROOT_ENV[@]}" chroot "$ROOT" /bin/bash /tmp/slim-initrd.sh "/boot/initrd.img-$KVER" /tmp/initrd.live
mkdir -p "$WORK/boot"
mv "$ROOT/tmp/initrd.live" "$WORK/boot/initrd.img"
rm -f "$ROOT/boot/initrd.img-"* "$ROOT/boot/initrd.img" "$ROOT/boot/initrd.img.old"

# Unsigned GRUB images, built with the GRUB of the image itself.
GRUB_MODS="part_msdos part_gpt iso9660 fat ext2 normal search search_label search_fs_file configfile linux echo test ls cat all_video gfxterm font serial terminal sleep reboot halt"
EARLY='search --no-floppy --file --set=root /.disk/info
set prefix=($root)/boot/grub
configfile $prefix/grub.cfg'
printf '%s\n' "$EARLY" > "$ROOT/tmp/early.cfg"
if [[ $ARCH == amd64 ]]; then
  # shellcheck disable=SC2086
  "${CHROOT_ENV[@]}" chroot "$ROOT" grub-mkimage -O i386-pc-eltorito -p /boot/grub -o /tmp/bios.img biosdisk $GRUB_MODS
fi
# shellcheck disable=SC2086
"${CHROOT_ENV[@]}" chroot "$ROOT" grub-mkimage -O "$GRUB_EFI" -p /boot/grub -c /tmp/early.cfg -o /tmp/grub-unsigned.efi $GRUB_MODS efi_gop
mkdir -p "$WORK/grub"
cp "$ROOT/tmp/"{early.cfg,grub-unsigned.efi} "$WORK/grub/"
[[ $ARCH == amd64 ]] && cp "$ROOT/tmp/bios.img" "$WORK/grub/"

# The signed boot files were unpacked inside the image; keep them out of it.
rm -rf "$WORK/signed"
if [[ -d "$ROOT/var/tmp/sdr-box-signed/root" ]]; then mv "$ROOT/var/tmp/sdr-box-signed/root" "$WORK/signed"; fi
rm -rf "$ROOT/var/tmp/sdr-box-signed"

# Leave the image: restore resolv.conf, allow services, unmount.
mv -fT "$ROOT/etc/resolv.conf.sdrbox" "$ROOT/etc/resolv.conf" 2>/dev/null || rm -f "$ROOT/etc/resolv.conf"
rm -f "$ROOT/usr/sbin/policy-rc.d"
for m in tmp run sys proc dev/pts dev; do umount -l "$ROOT/$m"; done

# ------------------------------------------------------------------ ISO tree
say "Assembling the ISO tree"
mkdir -p "$ISO_DIR/live" "$ISO_DIR/boot/grub" "$ISO_DIR/.disk" "$ISO_DIR/EFI/BOOT"
cp "$ROOT/boot/vmlinuz-$KVER" "$ISO_DIR/live/vmlinuz"
cp "$WORK/boot/initrd.img" "$ISO_DIR/live/initrd.img"
printf '%s\n' "SDR box ${REPO_VERSION:-dev} live - $PRETTY $ARCH - $(date -u +%Y%m%d)" > "$ISO_DIR/.disk/info"
"${CHROOT_ENV[@]}" chroot "$ROOT" dpkg-query -W -f='${Package}\t${Version}\n' > "$ISO_DIR/live/filesystem.packages"
cp "$ISO_DIR/live/filesystem.packages" "$OUT_DIR/$NAME.packages.txt"

# GRUB menu (the same file for BIOS and UEFI).
TITLE="SDR box ${REPO_VERSION:-dev} ($PRETTY, $ARCH)"
sed -e "s|@TITLE@|$TITLE|g" "$HERE/live/grub.cfg.in" > "$ISO_DIR/boot/grub/grub.cfg"
grep -qE '@[A-Z_]+@' "$ISO_DIR/boot/grub/grub.cfg" && die "Unrendered placeholder in grub.cfg"
if [[ $ARCH == amd64 ]]; then
  cp -r "$ROOT/usr/lib/grub/i386-pc" "$ISO_DIR/boot/grub/i386-pc"
  cp "$WORK/grub/bios.img" "$ISO_DIR/boot/grub/bios.img"
fi
cp -r "$ROOT/usr/lib/grub/$GRUB_EFI" "$ISO_DIR/boot/grub/$GRUB_EFI"
rm -f "$ISO_DIR/boot/grub/"*/*.{module,image,exec} 2>/dev/null || true

# UEFI: the distribution's signed shim + signed GRUB when present (Secure
# Boot), else our unsigned GRUB (Secure Boot must then be off).
EFI_STAGE="$WORK/efi/EFI/BOOT"; mkdir -p "$EFI_STAGE"
first() { local f; for f in "$@"; do [[ -f "$f" ]] && { echo "$f"; return 0; }; done; return 1; }
SIGNED="$WORK/signed"
SHIM="$(first "$SIGNED/usr/lib/shim/shim$EFI_ARCH.efi.signed.latest" "$SIGNED/usr/lib/shim/shim$EFI_ARCH.efi.signed" || true)"
MOK="$(first "$SIGNED/usr/lib/shim/mm$EFI_ARCH.efi.signed" "$SIGNED/usr/lib/shim/mm$EFI_ARCH.efi" || true)"
GCD="$(first "$SIGNED/usr/lib/grub/$GRUB_EFI-signed/gcd$EFI_ARCH.efi.signed" || true)"
if [[ -n "$SHIM" && -n "$GCD" ]]; then
  cp "$SHIM" "$EFI_STAGE/$EFI_BOOT"
  cp "$GCD" "$EFI_STAGE/grub$EFI_ARCH.efi"
  [[ -n "$MOK" ]] && cp "$MOK" "$EFI_STAGE/mm$EFI_ARCH.efi"
  SECURE_BOOT=yes
  say "UEFI: signed shim and GRUB (Secure Boot works)"
else
  cp "$WORK/grub/grub-unsigned.efi" "$EFI_STAGE/$EFI_BOOT"
  SECURE_BOOT=no
  warn "UEFI: no signed shim/GRUB in the image; turn Secure Boot off to boot it"
fi
cp "$EFI_STAGE"/* "$ISO_DIR/EFI/BOOT/"
EFI_IMG="$WORK/efi.img"
efi_kib=$(( $(du -sk "$WORK/efi" | cut -f1) + 2048 ))
mkfs.vfat -C -n SDRBOXEFI "$EFI_IMG" "$efi_kib" >/dev/null
mmd -i "$EFI_IMG" ::/EFI ::/EFI/BOOT
mcopy -i "$EFI_IMG" "$EFI_STAGE"/* ::/EFI/BOOT/

# SDRBOXCFG: a small FAT partition any computer can open after the image is
# written to a stick, for sdrbox-credentials.txt (as on the Pi boot partition).
CFG_IMG="$WORK/cfg.img"
mkfs.vfat -C -n SDRBOXCFG "$CFG_IMG" 16384 >/dev/null
sed "s/@USERNAME@/$USERNAME/g" "$HERE/live/sdrbox-credentials.txt" | sed 's/$/\r/' > "$WORK/sdrbox-credentials.txt"
sed 's/$/\r/' "$HERE/live/README.txt" > "$WORK/README.txt"
mcopy -i "$CFG_IMG" "$WORK/sdrbox-credentials.txt" "$WORK/README.txt" ::/

# ------------------------------------------------------------------ squashfs
# zstd unpacks 3-5x faster than xz (boot, toram copy, every first program
# start) for ~10 % more size; auto keeps zstd while the ISO stays well under
# GitHub's 2 GiB limit for release files.
ZSTD_MAX_MIB=1700
squash() {  # squash xz|zstd
  local comp=(-comp "$1")
  if [[ $1 == xz ]]; then
    comp+=(-b 1M)
    [[ $ARCH == amd64 ]] && comp+=(-Xbcj x86)
  else
    comp+=(-Xcompression-level 19 -b 1M)
  fi
  say "Compressing the root filesystem ($1)"
  mksquashfs "$ROOT" "$ISO_DIR/live/filesystem.squashfs" -noappend "${comp[@]}" \
    -wildcards -e 'proc/*' 'sys/*' 'dev/*' 'run/*' 'tmp/*' 'var/cache/apt/archives/*.deb'
}
if [[ $COMP == auto ]]; then
  squash zstd
  COMP=zstd
  sq_mib=$(( $(stat -c %s "$ISO_DIR/live/filesystem.squashfs") / 1048576 ))
  if (( sq_mib > ZSTD_MAX_MIB )); then
    say "zstd root filesystem is $sq_mib MiB (> $ZSTD_MAX_MIB): using xz instead"
    squash xz
    COMP=xz
  fi
else
  squash "$COMP"
fi
echo "$COMP" > "$ISO_DIR/live/filesystem.comp"
du -sx --block-size=1 "$ROOT" | cut -f1 > "$ISO_DIR/live/filesystem.size"

# ------------------------------------------------------------------ ISO
say "Writing $OUT"
rm -f "$OUT"
xargs_bios=()
if [[ $ARCH == amd64 ]]; then
  xargs_bios=(
    -eltorito-boot boot/grub/bios.img -no-emul-boot -boot-load-size 4 -boot-info-table
    --eltorito-catalog boot/grub/boot.cat --grub2-boot-info
    --grub2-mbr "$ROOT/usr/lib/grub/i386-pc/boot_hybrid.img"
    -eltorito-alt-boot
  )
fi
# MBR partition table (no GPT), so a persistence partition can be added
# behind the image on the stick later: 1 = the ISO, 2 = EFI system
# partition, 3 = SDRBOXCFG.
xorriso -as mkisofs -iso-level 3 -full-iso9660-filenames -joliet -joliet-long -rational-rock \
  -volid "SDRBOX_LIVE" -appid "SDR box live" -publisher "fantuznet/sdr-revival" \
  "${xargs_bios[@]}" \
  -e --interval:appended_partition_2:all:: -no-emul-boot \
  -partition_offset 16 --mbr-force-bootable \
  -append_partition 2 0xef "$EFI_IMG" \
  -append_partition 3 0x0c "$CFG_IMG" \
  -o "$OUT" "$ISO_DIR"
(cd "$OUT_DIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")

size=$(stat -c %s "$OUT")
echo
say "Done: $OUT ($(( size / 1024 / 1024 )) MiB, Secure Boot: $SECURE_BOOT)"
say "Packages: $OUT_DIR/$NAME.packages.txt"
say "Write it to a stick (8 GB or more for persistence): see image/README.md, \"Live USB image\""
# GitHub refuses release files of 2 GiB or more.
if (( size >= 2147483648 )); then warn "The ISO is 2 GiB or larger: GitHub releases cannot hold it"; fi
