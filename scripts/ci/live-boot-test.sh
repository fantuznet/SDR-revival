#!/usr/bin/env bash
# Boot a live ISO from image/build-live.sh in QEMU and test it. amd64 (KVM):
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
# arm64 (file name with "arm64"): emulated, as GitHub's arm64 runners have no
# KVM, so the short list only: UEFI menu, UEFI menu with Secure Boot and live
# boot. SDRBOX_TEST_INSTALL=1 adds the UEFI install, 15 minutes to an hour and more.
#
#   sudo scripts/ci/live-boot-test.sh <image.iso> [workdir]
#
# Needs xorriso and, for amd64, qemu-system-x86, ovmf and /dev/kvm; for arm64
# qemu-system-arm, qemu-efi-aarch64 and ipxe-qemu. Logs: <workdir>/*.log
set -euo pipefail
ISO="$(readlink -f "${1:?usage: live-boot-test.sh <image.iso> [workdir]}")"
W="${2:-$(mktemp -d)}"; mkdir -p "$W"
FAILS=0
say() { printf '\n==> %s\n' "$*"; }
ok()  { printf '  ok   %s\n' "$*"; }
bad() { printf '  FAIL %s\n' "$*"; FAILS=$((FAILS + 1)); }

ARCH=amd64; [[ "$(basename "$ISO")" == *arm64* ]] && ARCH=arm64
if [[ $ARCH == amd64 ]]; then
  [[ -e /dev/kvm ]] || { echo "No /dev/kvm"; exit 1; }
  OVMF_CODE=/usr/share/OVMF/OVMF_CODE_4M.fd
  OVMF_VARS=/usr/share/OVMF/OVMF_VARS_4M.fd
  OVMF_SB_CODE=/usr/share/OVMF/OVMF_CODE_4M.secboot.fd
  OVMF_SB_VARS=/usr/share/OVMF/OVMF_VARS_4M.ms.fd
  CONSOLE=ttyS0; SLOW=1; EFI=(-machine q35)
  VM=(qemu-system-x86_64 -enable-kvm -cpu host -m 4096 -smp 2)
else
  OVMF_CODE=/usr/share/AAVMF/AAVMF_CODE.fd
  OVMF_VARS=/usr/share/AAVMF/AAVMF_VARS.fd
  OVMF_SB_CODE=/usr/share/AAVMF/AAVMF_CODE.ms.fd
  OVMF_SB_VARS=/usr/share/AAVMF/AAVMF_VARS.ms.fd
  # Emulated: every time limit times 3, and systemd's own ones out of the way.
  CONSOLE=ttyAMA0; SLOW=3; EFI=()
  VM=(qemu-system-aarch64 -machine virt -cpu cortex-a72 -m 4096 -smp 4)
fi

xorriso -osirrox on -indev "$ISO" -extract /live/vmlinuz "$W/vmlinuz" -extract /live/initrd.img "$W/initrd.img" >/dev/null 2>&1
chmod u+w "$W/vmlinuz" "$W/initrd.img"

# shellcheck disable=SC2054  # commas belong to the qemu options
QEMU=("${VM[@]}" -display none -monitor none -no-reboot
      -netdev user,id=n0 -device virtio-net-pci,netdev=n0)

# vm <name> <timeout s> <qemu args...>: run until it powers off or times out.
vm() {
  local name=$1 t=$(($2 * SLOW)); shift 2
  : > "$W/$name.log"
  timeout --foreground "$t" "${QEMU[@]}" -serial "file:$W/$name.log" "$@" || true
}

# until_seen <name> <timeout s> <pattern> <qemu args...>: run until the serial
# log shows the pattern, then stop the VM. Returns 0 when seen.
until_seen() {
  local name=$1 t=$(($2 * SLOW)) pat=$3 pid i; shift 3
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
  local step=$1 extra=$2 t0 t=900; shift 2
  [[ $SLOW == 1 ]] || extra+=" systemd.default_timeout_start_sec=900"
  # Copying Ubuntu to the disk takes far longer in emulation than booting it.
  [[ $SLOW == 1 || $step != install-* ]] || t=1800
  extra+=" sdrbox.selftest-limit=$((t * SLOW - 60))"   # it reports before the VM is stopped
  say "live self-test: $step"
  t0=$(date +%s)
  vm "selftest-$step" "$t" -kernel "$W/vmlinuz" -initrd "$W/initrd.img" \
    -append "boot=live $extra console=$CONSOLE,115200n8 systemd.unit=multi-user.target sdrbox.selftest=$step" "$@"
  printf 'SDRBOX-METRIC vm_wall_s=%s\n' "$(( $(date +%s) - t0 ))" >> "$W/selftest-$step.log"
  # The console can duplicate lines. A timeout can also race a normal exit.
  # Use the same prefixes for the diagnostic report and the exact PASS
  # check. A failure in either order wins, even outside the printed excerpt.
  if LC_ALL=C awk -v marker="SDRBOX-SELFTEST $step: " '
    index($0, marker "FAIL") { failed = 1 }
    {
      # Ubuntu may emit terminal setup (CSI and palette reset) before
      # /dev/console output. The journal can also echo the service line.
      # Keep the palette terminator (backslash) out of the awk regexp.
      palette = sprintf("%c]104%c%c", 27, 27, 92)
      sub(/^(\033\[[0-?]*[ -/]*[@-~])+/, "")
      if (index($0, palette) == 1) {
        $0 = substr($0, length(palette) + 1)
        sub(/^(\033\[[0-?]*[ -/]*[@-~])+/, "")
      }
      sub(/^\[ *[0-9]+\.[0-9]+\] sdrbox-live\[[0-9]+\]: /, "")
      sub(/\r+$/, "")
      if ($0 == marker "PASS") passed = 1
      if (index($0, "SDRBOX-SELFTEST") || /^  (ok|FAIL|failed unit:|unit result:|sdrbox:|ssh:) /)
        print "    " substr($0, 1, 1024)
    }
    END { exit !(passed && !failed) }
  ' "$W/selftest-$step.log"; then ok "$step"
  else bad "$step (log: $W/selftest-$step.log)"; tail -n 40 "$W/selftest-$step.log" | sed 's/^/    | /'; fi
}

stick() { cp --sparse=always "$ISO" "$W/stick.img"; truncate -s 8G "$W/stick.img"; }
uefi_vars() { cp "$1" "$W/$2"; }

# ------------------------------------------------------------------ 1. menus
MENU='Try SDR box'
stick
if [[ $ARCH == amd64 ]]; then
  say "GRUB menu, BIOS, from DVD"
  if until_seen menu-bios-dvd 120 "$MENU" -cdrom "$ISO" -boot d; then ok "BIOS DVD"; else bad "BIOS DVD"; fi
  say "GRUB menu, BIOS, from the stick"
  if until_seen menu-bios-stick 120 "$MENU" -drive "file=$W/stick.img,format=raw,if=virtio"; then ok "BIOS stick"; else bad "BIOS stick"; fi
  say "GRUB menu, UEFI, from DVD"
  uefi_vars "$OVMF_VARS" vars-dvd.fd
  if until_seen menu-uefi-dvd 180 "$MENU" "${EFI[@]}" \
      -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" -drive "if=pflash,format=raw,file=$W/vars-dvd.fd" \
      -cdrom "$ISO"; then ok "UEFI DVD"; else bad "UEFI DVD"; fi
else
  say "GRUB menu, UEFI, from the stick"
  uefi_vars "$OVMF_VARS" vars-stick.fd
  if until_seen menu-uefi-stick 180 "$MENU" "${EFI[@]}" \
      -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" -drive "if=pflash,format=raw,file=$W/vars-stick.fd" \
      -drive "file=$W/stick.img,format=raw,if=virtio"; then ok "UEFI stick"; else bad "UEFI stick"; fi
fi
if [[ -f "$OVMF_SB_CODE" && -f "$OVMF_SB_VARS" ]]; then
  say "GRUB menu, UEFI with Secure Boot (Microsoft keys), from the stick"
  uefi_vars "$OVMF_SB_VARS" vars-sb.fd
  SB=(); [[ $ARCH == amd64 ]] && SB=(-machine "q35,smm=on" -global "driver=cfi.pflash01,property=secure,value=on")
  if until_seen menu-uefi-sb 180 "$MENU" "${SB[@]}" \
      -drive "if=pflash,format=raw,readonly=on,file=$OVMF_SB_CODE" -drive "if=pflash,format=raw,file=$W/vars-sb.fd" \
      -drive "file=$W/stick.img,format=raw,if=virtio"; then ok "UEFI Secure Boot stick"
  else bad "UEFI Secure Boot stick (signed shim/GRUB missing or refused?)"; fi
else
  echo "  (no Secure Boot OVMF; skipped)"
fi

# ------------------------------------------------------------------ 2.-3. live + persistence
stick
DISK=(-drive "file=$W/stick.img,format=raw,if=virtio")
LIVE=("${DISK[@]}")
if [[ $ARCH == arm64 ]]; then
  # Ubuntu's arm64 kernel file is a UEFI program: QEMU needs firmware to start it.
  uefi_vars "$OVMF_VARS" vars-live.fd
  LIVE+=(-drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" -drive "if=pflash,format=raw,file=$W/vars-live.fd")
fi
selftest boot "" "${LIVE[@]}"
if [[ $ARCH == amd64 ]]; then # persistence, data disk and the BIOS install need KVM's speed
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
fi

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
finish() {
  echo
  if [[ $FAILS -gt 0 ]]; then echo "$FAILS boot test(s) failed (logs in $W)"; exit 1; fi
  echo "All boot tests passed"; exit 0
}
if [[ $ARCH == arm64 && "${SDRBOX_TEST_INSTALL:-0}" != 1 ]]; then rm -f "$W/stick.img"; finish; fi
stick
if [[ $ARCH == amd64 ]]; then
  truncate -s 16G "$W/target-bios.img"
  selftest install-bios "" "${DISK[@]}" -drive "file=$W/target-bios.img,format=raw,if=virtio"
  if installed_has "$W/target-bios.img" install-profile-marker; then ok "live session's stations carried to the install (profile)"
  else bad "installed system lacks the live session's stations (profile)"; fi
  say "boot the BIOS install"
  if until_seen installed-bios 300 'sdrbox-ci login:' -drive "file=$W/target-bios.img,format=raw,if=virtio"; then
    ok "installed system (BIOS) reaches its login prompt"
  else bad "installed system (BIOS) did not reach a login prompt (log: $W/installed-bios.log)"; tail -n 30 "$W/installed-bios.log" | sed 's/^/    | /'; fi
  rm -f "$W/target-bios.img"
fi

truncate -s 16G "$W/target-efi.img"
uefi_vars "$OVMF_VARS" vars-install.fd
UEFI=("${EFI[@]}" -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" -drive "if=pflash,format=raw,file=$W/vars-install.fd")
selftest install-efi "" "${UEFI[@]}" "${DISK[@]}" -drive "file=$W/target-efi.img,format=raw,if=virtio"
say "boot the UEFI install"
if until_seen installed-efi 300 'sdrbox-ci login:' "${UEFI[@]}" -drive "file=$W/target-efi.img,format=raw,if=virtio"; then
  ok "installed system (UEFI) reaches its login prompt"
else bad "installed system (UEFI) did not reach a login prompt (log: $W/installed-efi.log)"; tail -n 30 "$W/installed-efi.log" | sed 's/^/    | /'; fi
rm -f "$W/target-efi.img" "$W/stick.img"
finish
