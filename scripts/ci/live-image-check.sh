#!/usr/bin/env bash
# Check a live ISO from image/build-live.sh without booting it: partitions,
# boot records, boot menu, the SDRBOXCFG drive, and that the root filesystem
# carries the SDR box, the live tools and no password, key or host key.
#
#   scripts/ci/live-image-check.sh <image.iso> [amd64|arm64]
#
# Needs xorriso, fdisk (sfdisk), squashfs-tools, mtools.
set -euo pipefail
ISO="${1:?usage: live-image-check.sh <image.iso> [amd64|arm64]}"
ARCH="${2:-amd64}"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
FAILS=0
ok()   { printf '  ok   %s\n' "$*"; }
bad()  { printf '  FAIL %s\n' "$*"; FAILS=$((FAILS + 1)); }
chk()  { local d=$1; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
x()    { xorriso -osirrox on -indev "$ISO" -extract "$1" "$2" >/dev/null 2>&1; }

echo "== $ISO ($ARCH)"
size=$(stat -c %s "$ISO")
echo "   $(( size / 1024 / 1024 )) MiB"
chk "smaller than 2 GiB (GitHub release file limit)" test "$size" -lt 2147483648

# Partition table: MBR with the ISO, the EFI system partition and SDRBOXCFG.
sfdisk -d "$ISO" > "$W/table" 2>/dev/null || true
sed 's/^/   /' "$W/table"
chk "MBR partition table (room for a persistence partition)" grep -q '^label: dos' "$W/table"
chk "EFI system partition (type ef)" grep -qE 'type=ef' "$W/table"
chk "SDRBOXCFG partition (type c)" grep -qE 'type=c($|,| )' "$W/table"

# El Torito boot records.
xorriso -indev "$ISO" -report_el_torito plain 2>/dev/null > "$W/eltorito" || true
chk "El Torito UEFI boot image" grep -qE 'El Torito boot img : +[0-9]+ +UEFI' "$W/eltorito"
if [[ $ARCH == amd64 ]]; then
  chk "El Torito BIOS boot image" grep -qE 'El Torito boot img : +[0-9]+ +BIOS' "$W/eltorito"
fi

# Files on the ISO.
for f in /.disk/info /live/vmlinuz /live/initrd.img /live/filesystem.squashfs /boot/grub/grub.cfg; do
  chk "ISO has $f" xorriso -indev "$ISO" -find "$f" -maxdepth 0
done
case "$ARCH" in amd64) efi=BOOTX64.EFI ;; arm64) efi=BOOTAA64.EFI ;; esac
chk "ISO has /EFI/BOOT/$efi" xorriso -indev "$ISO" -find "/EFI/BOOT/$efi" -maxdepth 0
x /boot/grub/grub.cfg "$W/grub.cfg"
chk "boot menu: Try" grep -q '^menuentry "Try SDR box' "$W/grub.cfg"
chk "boot menu: persistence" grep -q 'boot=live persistence' "$W/grub.cfg"
chk "boot menu: installer" grep -q 'sdrbox.install=1' "$W/grub.cfg"

# SDRBOXCFG: the credentials template, nothing filled in.
start=$(sed -nE 's/.*start= *([0-9]+), *size= *([0-9]+), *type=c(,.*)?$/\1 \2/p' "$W/table" | head -n1)
if [[ -n "$start" ]]; then
  read -r s n <<<"$start"
  dd if="$ISO" of="$W/cfg.img" bs=512 skip="$s" count="$n" status=none
  chk "SDRBOXCFG label" sh -c "mlabel -s -i '$W/cfg.img' :: | grep -q SDRBOXCFG"
  mtype -i "$W/cfg.img" ::sdrbox-credentials.txt > "$W/cred.txt" 2>/dev/null || true
  chk "sdrbox-credentials.txt present" grep -q '#password=' "$W/cred.txt"
  chk "no password or key filled in" sh -c "! grep -qE '^(password|ssh_key)=.' '$W/cred.txt'"
else
  bad "cannot locate the SDRBOXCFG partition"
fi

# Root filesystem.
x /live/filesystem.squashfs "$W/fs.sq"
unsquashfs -l "$W/fs.sq" > "$W/list"
for f in usr/bin/sdrbox usr/bin/rtl_433 usr/bin/multimon-ng usr/sbin/sdrbox-live usr/lib/systemd/system/sdrbox-firstboot.service \
         etc/systemd/system/sdr-live-credentials.service etc/systemd/system/sdr-live-installer.service \
         etc/systemd/system/sdr-ssh-hostkeys.service var/lib/sdr-box-live/debs/efi \
         etc/systemd/system/sysinit.target.wants/sdr-live-credentials.service \
         etc/sudoers.d/010-sdr-box-live usr/sbin/sshd usr/sbin/nft \
         usr/lib/sdrdsp/libsdrdsp-vk.so usr/bin/vulkaninfo \
         etc/systemd/system/multi-user.target.wants/sdrbox-profile.service \
         etc/systemd/system/multi-user.target.wants/sdrbox-profile-packages.service \
         usr/lib/systemd/system/sdr-box-storage@.service usr/lib/udev/rules.d/61-sdr-box-storage.rules \
         usr/lib/systemd/zram-generator.conf.d/50-sdr-box.conf usr/lib/systemd/system-generators/zram-generator \
         usr/local/bin/readsb usr/local/bin/airspy_adsb usr/local/bin/bladeRF_adsb \
         var/lib/sdrbox/bladerf-adsb/adsbx40.rbf var/lib/sdrbox/bladerf-adsb/adsbx115.rbf \
         usr/etc/Nuand/bladeRF/hostedx115.rbf \
         usr/bin/unattended-upgrade etc/apt/apt.conf.d/52sdr-box-security-updates \
         etc/apt/sources.list.d/sdr-box.sources usr/share/keyrings/sdr-box-archive-keyring.asc \
         etc/systemd/system/timers.target.wants/apt-daily-upgrade.timer \
         etc/systemd/system/multi-user.target.wants/sdrbox-find-radios.path \
         usr/bin/hackrf_spiflash usr/bin/airspy_spiflash usr/bin/bladeRF-cli usr/bin/dfu-util; do
  chk "rootfs has /$f" grep -qx "squashfs-root/$f" "$W/list"
done
chk "no Vulkan build tools left (glslang)" sh -c "! grep -qx 'squashfs-root/usr/bin/glslangValidator' '$W/list'"
chk "no C compiler left (image/purge-build-tools.sh)" sh -c "! grep -qE '^squashfs-root/usr/bin/(gcc|make|x86_64-linux-gnu-gcc|aarch64-linux-gnu-gcc)\$' '$W/list'"
chk "no build headers left (librtlsdr, libbladeRF)" sh -c "! grep -qE '^squashfs-root/usr/include/(rtl-sdr|libbladeRF)\.h\$' '$W/list'"
x /live/filesystem.comp "$W/comp" 2>/dev/null || true
echo "   squashfs compression: $(cat "$W/comp" 2>/dev/null || echo unknown)"
chk "rootfs has a live-boot initramfs hook" grep -q 'squashfs-root/usr/share/initramfs-tools/scripts/live' "$W/list"
chk "rootfs has no SSH host keys" sh -c "! grep -q 'squashfs-root/etc/ssh/ssh_host_' '$W/list'"
chk "rootfs has no dashboard token" sh -c "! grep -qx 'squashfs-root/etc/sdrbox/token' '$W/list'"
chk "rootfs has no authorized_keys" sh -c "! grep -q '/.ssh/authorized_keys' '$W/list'"
chk "rootfs has no build media" sh -c "! grep -qx 'squashfs-root/opt/sdr-box/media' '$W/list'"
unsquashfs -q -n -d "$W/root" "$W/fs.sq" etc/shadow etc/machine-id etc/hostname >/dev/null
chk "no password hash in /etc/shadow" sh -c "! cut -d: -f2 '$W/root/etc/shadow' | grep -q '[\$]'"
chk "root account locked" sh -c "grep '^root:' '$W/root/etc/shadow' | cut -d: -f2 | grep -q '^[!*]'"
chk "live user sdr has an empty password" sh -c "grep -q '^sdr::' '$W/root/etc/shadow'"
chk "empty machine-id (made at boot)" test ! -s "$W/root/etc/machine-id"
echo "   hostname: $(cat "$W/root/etc/hostname")"

echo
if [[ $FAILS -gt 0 ]]; then echo "$FAILS check(s) failed"; exit 1; fi
echo "All checks passed"
