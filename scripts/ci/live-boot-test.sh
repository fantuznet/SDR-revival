#!/usr/bin/env bash
# Boot an amd64 live ISO from image/build-live.sh in QEMU (KVM) and test it:
#
#   1. boot menu shown by GRUB: BIOS from DVD, BIOS from the stick, UEFI from
#      DVD, UEFI with Secure Boot from the stick (when OVMF has the MS keys)
#   2. live boot: SDR box, SSH, dashboard, no password hash   (sdrbox.selftest=boot)
#      and the same boot copied to RAM (toram), both timed: boot time, RAM in
#      use and the slowest units: scripts/ci/live-perf-report.sh
#   3. persistence: create the partition, write, reboot, read back
#   3b. data disk (FAT, label SDRBOX-DATA): mounted on /srv/sdr, profile and
#      a persistence file saved on it; a fresh RAM-only boot gets the profile
#      back; a boot with persistence uses the file on the disk
#   4. installer: install to an empty disk (BIOS, then UEFI), check that the
#      live session's settings came along (profile), and boot the installed
#      system to its login prompt
#
#   sudo scripts/ci/live-boot-test.sh <image.iso> [workdir]
#
# Needs qemu-system-x86, ovmf, xorriso and /dev/kvm. Logs: <workdir>/*.log
set -euo pipefail
ISO="$(readlink -f "${1:?usage: live-boot-test.sh <image.iso> [workdir]}")"
W="${2:-$(mktemp -d)}"; mkdir -p "$W"
FAILS=0
say() { printf '\n==> %s\n' "$*"; }
ok()  { printf '  ok   %s\n' "$*"; }
bad() { printf '  FAIL %s\n' "$*"; FAILS=$((FAILS + 1)); }

[[ -e /dev/kvm ]] || { echo "No /dev/kvm"; exit 1; }
OVMF_CODE=/usr/share/OVMF/OVMF_CODE_4M.fd
OVMF_VARS=/usr/share/OVMF/OVMF_VARS_4M.fd
OVMF_SB_CODE=/usr/share/OVMF/OVMF_CODE_4M.secboot.fd
OVMF_SB_VARS=/usr/share/OVMF/OVMF_VARS_4M.ms.fd

xorriso -osirrox on -indev "$ISO" -extract /live/vmlinuz "$W/vmlinuz" -extract /live/initrd.img "$W/initrd.img" >/dev/null 2>&1
chmod u+w "$W/vmlinuz" "$W/initrd.img"

# shellcheck disable=SC2054  # commas belong to the qemu options
QEMU=(qemu-system-x86_64 -enable-kvm -cpu host -m 4096 -smp 2 -display none -monitor none -no-reboot
      -netdev user,id=n0 -device virtio-net-pci,netdev=n0)

# vm <name> <timeout s> <qemu args...>: run until it powers off or times out.
vm() {
  local name=$1 t=$2; shift 2
  : > "$W/$name.log"
  timeout --foreground "$t" "${QEMU[@]}" -serial "file:$W/$name.log" "$@" || true
}

# until_seen <name> <timeout s> <pattern> <qemu args...>: run until the serial
# log shows the pattern, then stop the VM. Returns 0 when seen.
until_seen() {
  local name=$1 t=$2 pat=$3 pid i; shift 3
  : > "$W/$name.log"
  "${QEMU[@]}" -serial "file:$W/$name.log" "$@" & pid=$!
  for ((i = 0; i < t; i += 2)); do
    if grep -aqE "$pat" "$W/$name.log"; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null || true; return 0; fi
    kill -0 "$pid" 2>/dev/null || break
    sleep 2
  done
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null || true
  return 1
}

# selftest <step> <extra kernel args> <qemu args...>: direct kernel boot of
# the live system with sdrbox.selftest=<step>; passes on its PASS line.
selftest() {
  local step=$1 extra=$2 t0; shift 2
  say "live self-test: $step"
  t0=$(date +%s)
  vm "selftest-$step" 900 -kernel "$W/vmlinuz" -initrd "$W/initrd.img" \
    -append "boot=live $extra console=ttyS0,115200n8 systemd.unit=multi-user.target sdrbox.selftest=$step" "$@"
  printf 'SDRBOX-METRIC vm_wall_s=%s\n' "$(( $(date +%s) - t0 ))" >> "$W/selftest-$step.log"
  grep -a 'SDRBOX-SELFTEST\|^  \(ok\|FAIL\) ' "$W/selftest-$step.log" | sed 's/^/    /' || true
  if grep -aq "SDRBOX-SELFTEST $step: PASS" "$W/selftest-$step.log"; then ok "$step"
  else bad "$step (log: $W/selftest-$step.log)"; tail -n 40 "$W/selftest-$step.log" | sed 's/^/    | /'; fi
}

stick() { cp --sparse=always "$ISO" "$W/stick.img"; truncate -s 8G "$W/stick.img"; }
uefi_vars() { cp "$1" "$W/$2"; }

# ------------------------------------------------------------------ 1. menus
MENU='Try SDR box'
say "GRUB menu, BIOS, from DVD"
if until_seen menu-bios-dvd 120 "$MENU" -cdrom "$ISO" -boot d; then ok "BIOS DVD"; else bad "BIOS DVD"; fi
stick
say "GRUB menu, BIOS, from the stick"
if until_seen menu-bios-stick 120 "$MENU" -drive "file=$W/stick.img,format=raw,if=virtio"; then ok "BIOS stick"; else bad "BIOS stick"; fi
say "GRUB menu, UEFI, from DVD"
uefi_vars "$OVMF_VARS" vars-dvd.fd
if until_seen menu-uefi-dvd 180 "$MENU" -machine q35 \
    -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" -drive "if=pflash,format=raw,file=$W/vars-dvd.fd" \
    -cdrom "$ISO"; then ok "UEFI DVD"; else bad "UEFI DVD"; fi
if [[ -f "$OVMF_SB_CODE" && -f "$OVMF_SB_VARS" ]]; then
  say "GRUB menu, UEFI with Secure Boot (Microsoft keys), from the stick"
  uefi_vars "$OVMF_SB_VARS" vars-sb.fd
  if until_seen menu-uefi-sb 180 "$MENU" -machine q35,smm=on -global driver=cfi.pflash01,property=secure,value=on \
      -drive "if=pflash,format=raw,readonly=on,file=$OVMF_SB_CODE" -drive "if=pflash,format=raw,file=$W/vars-sb.fd" \
      -drive "file=$W/stick.img,format=raw,if=virtio"; then ok "UEFI Secure Boot stick"
  else bad "UEFI Secure Boot stick (signed shim/GRUB missing or refused?)"; fi
else
  echo "  (no Secure Boot OVMF; skipped)"
fi

# ------------------------------------------------------------------ 2.-3. live + persistence
stick
DISK=(-drive "file=$W/stick.img,format=raw,if=virtio")
selftest boot "" "${DISK[@]}"
selftest toram toram "${DISK[@]}"
selftest persist-create "" "${DISK[@]}"
sfdisk -d "$W/stick.img" 2>/dev/null | sed 's/^/    /'
selftest persist-write persistence "${DISK[@]}"
selftest persist-check persistence "${DISK[@]}"

# ------------------------------------------------------------------ 3b. data disk + profile
# A 2 GiB disk with one FAT partition labelled SDRBOX-DATA, as from a shop.
stick
truncate -s 2G "$W/data.img"
echo 'start=2048, type=c' | sfdisk -q "$W/data.img"
mkfs.vfat -F 32 -n SDRBOX-DATA --offset 2048 "$W/data.img" $(( (2048 - 1) * 1024 )) >/dev/null
DATA=(-drive "file=$W/data.img,format=raw,if=virtio")
selftest data-save "" "${DISK[@]}" "${DATA[@]}"
selftest data-check sdrbox.profile-from-disk=1 "${DISK[@]}" "${DATA[@]}"
selftest data-persist persistence "${DISK[@]}" "${DATA[@]}"
rm -f "$W/data.img"

# installed_has <disk image> <text>: /etc/sdrbox/stations.yaml of the installed
# system (root = partition 3) contains the text.
installed_has() {
  local loop rc=0
  loop=$(losetup -P -f --show "$1")
  udevadm settle 2>/dev/null || true
  debugfs -R "cat /etc/sdrbox/stations.yaml" "${loop}p3" 2>/dev/null | grep "$2" >/dev/null || rc=1
  losetup -d "$loop"
  return $rc
}

# ------------------------------------------------------------------ 4. installer
stick
truncate -s 16G "$W/target-bios.img"
selftest install-bios "" "${DISK[@]}" -drive "file=$W/target-bios.img,format=raw,if=virtio"
if installed_has "$W/target-bios.img" install-profile-marker; then ok "live session's stations carried to the install (profile)"
else bad "installed system lacks the live session's stations (profile)"; fi
say "boot the BIOS install"
if until_seen installed-bios 300 'sdrbox-ci login:' -drive "file=$W/target-bios.img,format=raw,if=virtio"; then
  ok "installed system (BIOS) reaches its login prompt"
else bad "installed system (BIOS) did not reach a login prompt (log: $W/installed-bios.log)"; tail -n 30 "$W/installed-bios.log" | sed 's/^/    | /'; fi
rm -f "$W/target-bios.img"

truncate -s 16G "$W/target-efi.img"
uefi_vars "$OVMF_VARS" vars-install.fd
UEFI=(-machine q35 -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" -drive "if=pflash,format=raw,file=$W/vars-install.fd")
selftest install-efi "" "${UEFI[@]}" "${DISK[@]}" -drive "file=$W/target-efi.img,format=raw,if=virtio"
say "boot the UEFI install"
if until_seen installed-efi 300 'sdrbox-ci login:' "${UEFI[@]}" -drive "file=$W/target-efi.img,format=raw,if=virtio"; then
  ok "installed system (UEFI) reaches its login prompt"
else bad "installed system (UEFI) did not reach a login prompt (log: $W/installed-efi.log)"; tail -n 30 "$W/installed-efi.log" | sed 's/^/    | /'; fi
rm -f "$W/target-efi.img" "$W/stick.img"

echo
if [[ $FAILS -gt 0 ]]; then echo "$FAILS boot test(s) failed (logs in $W)"; exit 1; fi
echo "All boot tests passed"
