#!/bin/bash
# Make the live ISO's initramfs lean: it only has to find the stick and mount
# the squashfs. Runs inside the image (chroot) from image/build-live.sh, on a
# copy; the root filesystem keeps no initramfs (the installer makes the usual
# one for the installed system).
#
#   slim-initrd.sh <initrd in> <initrd out>
#
# Left out: graphics, network, InfiniBand, media and sound drivers, SCSI host
# adapters for servers (the drivers in subfolders of drivers/scsi; sd, sr,
# virtio, VMware and Hyper-V stay), firmware (except USB card readers and
# Renesas USB 3), the udev hardware database, and Ubuntu's 12 MB Rust
# md5sum. All of it loads from the root filesystem moments later.
#
# Hooks cannot do this: live-boot's kms hook and others queue drivers that
# mkinitramfs adds after the last hook. So unpack, prune and pack again: CPU
# microcode first (uncompressed, for the early loader), then the rest in one
# zstd-compressed part. Needs unmkinitramfs, cpio, zstd and depmod.
set -euo pipefail
IN="${1:?usage: slim-initrd.sh <in> <out>}"; OUT="${2:?usage: slim-initrd.sh <in> <out>}"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
unmkinitramfs "$IN" "$W/x"
# One tree, whichever way unmkinitramfs laid the parts out (early*/main
# folders, or everything in one folder).
R="$W/root"; mkdir -p "$R"
if [[ -d "$W/x/main" ]]; then
  while IFS= read -r part; do cp -a "$part/." "$R/"; done \
    < <(find "$W/x" -mindepth 1 -maxdepth 1 -type d -name 'early*' | sort -V; echo "$W/x/main")
else
  cp -a "$W/x/." "$R/"
fi
before=$(du -sk "$R" | cut -f1)

for k in "$R"/usr/lib/modules/*/kernel "$R"/lib/modules/*/kernel; do
  [[ -d "$k" && ! -L "$k" ]] || continue
  rm -rf "$k/drivers/gpu" "$k/drivers/net" "$k/drivers/infiniband" "$k/drivers/media" \
    "$k/drivers/staging" "$k/drivers/iio" "$k/drivers/target" "$k/drivers/ntb" \
    "$k/sound" "$k/net/bluetooth" "$k/net/wireless" "$k/net/mac80211"
  if [[ -d "$k/drivers/scsi" ]]; then
    find "$k/drivers/scsi" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
  fi
  depmod -a -b "$R" "$(basename "$(dirname "$k")")"
done
for fw in "$R"/usr/lib/firmware "$R"/lib/firmware; do
  [[ -d "$fw" && ! -L "$fw" ]] || continue
  find "$fw" -mindepth 1 -maxdepth 1 ! -name 'ene-ub6250*' ! -name 'renesas*' -exec rm -rf {} +
done
rm -f "$R"/usr/lib/udev/hwdb.bin "$R"/etc/udev/hwdb.bin
if [[ ! -L "$R/lib" ]]; then rm -f "$R"/lib/udev/hwdb.bin; fi
# md5sum serves only live-boot's verify-checksums option, which this image
# neither offers nor has checksum files for. Ubuntu's is a 12 MB Rust binary:
# BusyBox's applet when it has one, else none.
bb="$R/usr/bin/busybox"; [[ -x "$bb" ]] || bb="$R/bin/busybox"
while IFS= read -r -d '' f; do
  rm -f "$f"
  if [[ -x "$bb" ]] && "$bb" --list 2>/dev/null | grep -x md5sum >/dev/null; then ln -s /usr/bin/busybox "$f"; fi
done < <(find "$R" -name md5sum -type f -size +1M -print0)
find "$R" -name md5sum -xtype l -delete
after=$(du -sk "$R" | cut -f1)

# CPU microcode must come first, uncompressed, for the kernel's early
# loader; everything else in one zstd-compressed part.
pack() { find "$@" -print0 | LC_ALL=C sort -z | cpio --null -o -H newc -R 0:0 --quiet; }
: > "$OUT"
if [[ -d "$R/kernel" ]]; then
  (cd "$R" && pack kernel) >> "$OUT"
  mv "$R/kernel" "$W/microcode"
fi
(cd "$R" && pack .) | zstd -q -19 -T0 >> "$OUT"
echo "initramfs: content $((before / 1024)) -> $((after / 1024)) MiB, file $(( $(stat -c %s "$IN") / 1048576 )) -> $(( $(stat -c %s "$OUT") / 1048576 )) MiB"
