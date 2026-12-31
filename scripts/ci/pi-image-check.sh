#!/usr/bin/env bash
# CI: look inside a Raspberry Pi image built by image/build-pi.sh and check
# that it is ready to boot as an SDR box edge node. Needs root and an arm64
# host (it runs the image's own sdrbox in a chroot).
#
#   sudo scripts/ci/pi-image-check.sh dist/image/sdr-box-*-pi-raspios-*.img.xz [user] [first-boot]
#
# "first-boot": the image was built with --first-boot-credentials (published
# images); the check also runs the first-boot login step in the image copy.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"
need_root
IMG="${1:?image file}"; USERNAME="${2:-sdr}"; MODE="${3:-}"
FAILS=0
check() { # check <description> <command...>
  local what="$1"; shift
  if "$@" >/tmp/check.out 2>&1; then ok "$what"
  else fail "$what"; sed 's/^/    /' /tmp/check.out | tail -n 30; FAILS=$((FAILS + 1)); fi
}

WORK="$(mktemp -d)"; MNT="$WORK/mnt"; mkdir -p "$MNT"; LOOP=""
cleanup() {
  set +e
  mountpoint -q "$MNT" && umount -R "$MNT"
  [[ -n "$LOOP" ]] && losetup -d "$LOOP"
  rm -rf "$WORK"
}
trap cleanup EXIT

RAW="$IMG"
if [[ "$IMG" == *.xz ]]; then
  check "checksum file matches" bash -c "cd '$(dirname "$IMG")' && sha256sum -c '$(basename "$IMG").sha256'"
  RAW="$WORK/image.img"; xz -dc -T0 "$IMG" > "$RAW"
fi
# Read-only, except for the first-boot test, which works on the temporary copy.
RO=(--read-only); MO=(-o ro)
if [[ "$MODE" == first-boot ]]; then
  [[ "$RAW" != "$IMG" ]] || { RAW="$WORK/image.img"; cp --sparse=always "$IMG" "$RAW"; }
  RO=(); MO=()
fi
LOOP="$(losetup --find --show --partscan "${RO[@]}" "$RAW")"
for _ in $(seq 20); do [[ -b "${LOOP}p2" ]] && break; sleep 0.5; done
mount "${MO[@]}" "${LOOP}p2" "$MNT"
mount "${MO[@]}" "${LOOP}p1" "$MNT/boot/firmware"
for d in dev proc sys; do mount --bind "/$d" "$MNT/$d"; done
mount -t tmpfs tmpfs "$MNT/tmp"

R="$MNT"
info "Boot partition"
check "cloud-init user-data names the box" grep -q '^hostname: sdrbox-pi' "$R/boot/firmware/user-data"
check "network-config and meta-data present" test -s "$R/boot/firmware/network-config" -a -s "$R/boot/firmware/meta-data"
check "Raspberry Pi firmware and kernel present" bash -c "ls '$R/boot/firmware/' | grep -qE '^(start4?\.elf|vmlinuz|kernel8\.img)$' || ls '$R/boot/firmware/' | grep -q '^bcm27'"

info "Root file system"
check "login user $USERNAME, in groups sudo and plugdev" \
  bash -c "chroot '$R' id -nG '$USERNAME' | tr ' ' '\n' | grep -qx plugdev && chroot '$R' id -nG '$USERNAME' | tr ' ' '\n' | grep -qx sudo"
check "no build secrets left in the image" \
  bash -c "! test -e '$R/opt/sdr-box/media/image.env' && ! test -e '$R/opt/sdr-box/media/authorized_keys'"
check "no SSH host keys baked in (made at first boot)" bash -c "! ls '$R'/etc/ssh/ssh_host_* 2>/dev/null"
for u in ssh sdr-ssh-hostkeys sdrbox-firstboot sdrbox-profile sdr-box-firewall; do
  check "$u.service enabled" bash -c "ls '$R'/etc/systemd/system/*.wants/$u.service '$R'/etc/systemd/system/*.wants/$u.socket 2>/dev/null | grep -q ."
done
check "sdrbox-find-radios.path enabled (the dashboard's Find radios button)" \
  test -L "$R/etc/systemd/system/multi-user.target.wants/sdrbox-find-radios.path"
check "security updates install by themselves (unattended-upgrades and its timer)" bash -c \
  "chroot '$R' apt-config dump | grep -qx 'APT::Periodic::Unattended-Upgrade \"1\";' && test -x '$R/usr/bin/unattended-upgrade' &&
   test -L '$R/etc/systemd/system/timers.target.wants/apt-daily-upgrade.timer'"
check "new releases come with apt upgrade (docs/apt-repository.md)" \
  test -s "$R/etc/apt/sources.list.d/sdr-box.sources" -a -s "$R/usr/share/keyrings/sdr-box-archive-keyring.asc"
check "only security updates do (docs/security.md)" bash -c \
  "chroot '$R' apt-config dump | grep -E '^Unattended-Upgrade::(Origins-Pattern|Allowed-Origins)::' > /tmp/origins.txt; cat /tmp/origins.txt
   grep -qi security /tmp/origins.txt && ! grep -q 'label=Debian\"' /tmp/origins.txt"
# networkd on Ubuntu (off, its first boot has no network), NetworkManager on Raspberry Pi OS.
NET=NetworkManager; grep -q '^ID=ubuntu' "$R/etc/os-release" && NET=systemd-networkd
check "$NET.service enabled (network on the first boot)" test -L "$R/etc/systemd/system/multi-user.target.wants/$NET.service"
check "SoapyRemote disabled until an exact management peer is configured" bash -c \
  "! ls '$R'/etc/systemd/system/*.wants/sdr-soapyremote.service 2>/dev/null | grep -q ."
check "SoapyRemote exact-peer guard installed and default policy refuses activation" bash -c \
  "test -x '$R/usr/lib/sdr-box/scripts/soapyremote-guard.sh' && ! chroot '$R' /usr/lib/sdr-box/scripts/soapyremote-guard.sh --quiet --require-peer"
check "health-check timer enabled" test -L "$R/etc/systemd/system/timers.target.wants/sdr-healthcheck.timer"
check "no Raspberry Pi OS 'set up a user first' SSH banner" test ! -e "$R/etc/ssh/sshd_config.d/rename_user.conf"
check "no policy-rc.d left behind" test ! -e "$R/usr/sbin/policy-rc.d"
check "resolv.conf restored" bash -c "! test -e '$R/etc/resolv.conf.sdrbox' && ! test -L '$R/etc/resolv.conf.sdrbox'"
check "repository source in /opt/sdr-box/src" test -x "$R/opt/sdr-box/src/scripts/01-install.sh"
check "usbfs limit lifted at boot" test -f "$R/etc/tmpfiles.d/sdr-edge.conf"
check "zram swap (generator + config)" bash -c "test -f '$R/usr/lib/systemd/zram-generator.conf.d/50-sdr-box.conf' && ls '$R'/usr/lib/systemd/system-generators/zram-generator >/dev/null"
check "data disk rule" test -f "$R/usr/lib/udev/rules.d/61-sdr-box-storage.rules"
# SD-card low-write mode (scripts/09-sd-card.sh)
check "journal in RAM, linked for the USB data disk" bash -c "test -f '$R/etc/systemd/journald.conf.d/zz-sdr-box-sd-card.conf' && test \"\$(readlink '$R/var/log/journal')\" = /run/sdr-box-journal"
check "root filesystem mounted noatime,commit=60" bash -c "awk '\$2 == \"/\" {print \$4}' '$R/etc/fstab' | grep -q 'noatime.*commit=60'"
check "/tmp in RAM" bash -c "ls '$R'/etc/systemd/system/local-fs.target.wants/tmp.mount '$R'/usr/lib/systemd/system/local-fs.target.wants/tmp.mount 2>/dev/null | grep -q . || grep -qE '^tmpfs[[:space:]]+/tmp[[:space:]]' '$R/etc/fstab'"
check "page cache writes batched" test -f "$R/etc/sysctl.d/60-sdr-box-sd-card.conf"
check "sdr-sd-card command" test -L "$R/usr/bin/sdr-sd-card"
check "sdrbox writes live aircraft JSON to RAM" grep -q '^RuntimeDirectory=sdrbox-jobs' "$R/usr/lib/systemd/system/sdrbox.service"
check "readsb built into the image" test -x "$R/usr/local/bin/readsb"
check "airspy_adsb (ADS-B on an Airspy)" test -x "$R/usr/local/bin/airspy_adsb"
check "bladeRF_adsb and its ADS-B FPGA images (x40, x115)" bash -c \
  "test -x '$R/usr/local/bin/bladeRF_adsb' && test -s '$R/var/lib/sdrbox/bladerf-adsb/adsbx40.rbf' && test -s '$R/var/lib/sdrbox/bladerf-adsb/adsbx115.rbf'"
check "no C compiler or build headers left (image/purge-build-tools.sh)" bash -c \
  "! chroot '$R' dpkg -l build-essential gcc make libc6-dev librtlsdr-dev libbladerf-dev 2>/dev/null | grep -q '^ii'"
check "sdrdsp and GNU Radio (components.txt: a Pi default)" bash -c "chroot '$R' dpkg -s sdrdsp gnuradio >/dev/null"
check "every default Pi component (sdrbox extras check)" chroot "$R" env SDRBOX_PLATFORM=pi sdrbox extras check
check "no sdr-box metapackage (the PC set)" bash -c "! chroot '$R' dpkg -l sdr-box 2>/dev/null | grep -q '^ii'"

info "Size (image/pi/sdr-box-pi-firmware.conf)"
if [[ "$IMG" == *.xz ]]; then
  size=$(stat -c %s "$IMG")
  echo "    $(basename "$IMG"): $(( size / 1024 / 1024 )) MiB"
  check "smaller than 2 GiB (GitHub release file limit)" test "$size" -lt 2147483648
fi
echo "    /usr/lib/firmware: $(du -sm "$R/usr/lib/firmware" | cut -f1) MB"
check "dpkg keeps PC-only firmware out on upgrades" test -f "$R/etc/dpkg/dpkg.cfg.d/sdr-box-pi-firmware"
check "no PC graphics, PCIe Wi-Fi or server NIC firmware" bash -c \
  "! ls -d '$R'/usr/lib/firmware/{nvidia,amdgpu,i915,qcom,mellanox}/* '$R'/usr/lib/firmware/iwlwifi-* 2>/dev/null | grep -q ."
check "the Pi's own Wi-Fi firmware is there (Pi 3 B+ and 4)" \
  chroot "$R" sh -c 'for f in /usr/lib/firmware/brcm/brcmfmac43455-sdio.bin*; do test -e "$f" && exit 0; done; exit 1'
check "USB Wi-Fi and Ethernet firmware is there (Realtek, MediaTek)" bash -c \
  "ls '$R'/usr/lib/firmware/rtl_nic/* >/dev/null 2>&1 && { ls '$R'/usr/lib/firmware/rtlwifi/* || ls '$R'/usr/lib/firmware/mediatek/*; } >/dev/null 2>&1"

info "Software, run from the image"
check "sdrbox --version" chroot "$R" sdrbox --version
check "SoapySDR has all radio modules" bash -c \
  "chroot '$R' SoapySDRUtil --info > /tmp/soapy.txt 2>&1; for m in rtlsdr airspy airspyhf hackrf bladerf; do grep -q \$m /tmp/soapy.txt || exit 1; done"
check "edge wizard on a Pi 3 (simulated radios)" bash -c \
  "chroot '$R' env SDRBOX_BOARD=pi3 sdrbox --config /tmp/s.yaml setup --yes --dry-run --simulate demo | grep -q 'Edge-node profile'"
check "readsb --version" bash -c "chroot '$R' /usr/local/bin/readsb --version 2>&1 | grep -qi readsb"
check "ADS-B programs find all their libraries" bash -c \
  "for b in readsb airspy_adsb bladeRF_adsb; do chroot '$R' ldd /usr/local/bin/\$b | grep -q 'not found' && exit 1; done; exit 0"
check "firmware tools: hackrf_spiflash, airspy_spiflash, bladeRF-cli, dfu-util" \
  chroot "$R" sh -c 'command -v hackrf_spiflash && command -v airspy_spiflash && command -v bladeRF-cli && command -v dfu-util'
check "bladeRF x115 FPGA image that keeps receiving (docs/bladerf.md)" bash -c \
  "chroot '$R' sdrbox firmware install bladerf-hosted --size x115 --if-needed --dry-run | grep '^Nothing to do'"
check "sdrbox firmware list --offline" bash -c "chroot '$R' sdrbox firmware list --offline | grep -q bladerf-adsb"

info "Touch kiosk (docs/kiosk.md)"
check "sdrbox-kiosk.txt template on the boot partition" grep -q '^#kiosk=auto' "$R/boot/firmware/sdrbox-kiosk.txt"
for u in sdr-kiosk sdr-kiosk-setup; do
  check "$u.service enabled" test -L "$R/etc/systemd/system/multi-user.target.wants/$u.service"
done
check "kiosk runs as $USERNAME on tty7" bash -c "grep -qx 'User=$USERNAME' '$R/etc/systemd/system/sdr-kiosk.service'"
check "cage, wlr-randr and WebKitGTK in the image" bash -c \
  "chroot '$R' sh -c 'command -v cage && command -v wlr-randr' && chroot '$R' /usr/bin/python3 -c 'import gi; gi.require_version(\"WebKit2\", \"4.1\"); from gi.repository import WebKit2'"
check "kiosk waits for a touch screen by default (none in a chroot)" bash -c \
  "! chroot '$R' /usr/lib/sdr-box/kiosk/sdr-kiosk --check"
check "kiosk address is the local dashboard" bash -c \
  "chroot '$R' /usr/lib/sdr-box/kiosk/sdr-kiosk --print-url | grep -q '^https://127.0.0.1:8080/kiosk?mode=ui'"
check "the boot file leaves config.txt alone by default" bash -c \
  "cp '$R/boot/firmware/config.txt' /tmp/config.before && chroot '$R' env SDR_KIOSK_STATE=/tmp /usr/lib/sdr-box/kiosk/sdr-kiosk-setup --dry-run >/dev/null && cmp /tmp/config.before '$R/boot/firmware/config.txt'"
check "the Pi firmware turns display auto-detection on (official DSI panels)" grep -q '^display_auto_detect=1' "$R/boot/firmware/config.txt"
# Every overlay a named panel uses must exist on this image. Raspberry Pi OS
# keeps them in overlays/ on the boot partition; Ubuntu keeps them under
# current/overlays/ (os_prefix) and in the kernel's device-tree directory,
# from which flash-kernel copies them at every kernel update.
ovdirs=()
for d in "$R/boot/firmware/overlays" "$R/boot/firmware/current/overlays" \
  "$R"/lib/firmware/*/device-tree/overlays "$R"/usr/lib/firmware/*/device-tree/overlays; do
  [[ -f "$d/vc4-kms-v3d.dtbo" ]] && ovdirs+=("$d")
done
echo "    overlay directories: ${ovdirs[*]#"$R"}"
missing=""
for ov in $(sed -n 's/.*dtoverlay=\([a-z0-9-]*\).*/\1/p' "$R/usr/lib/sdr-box/kiosk/panels.txt" | sort -u); do
  found=""
  for d in "${ovdirs[@]}"; do [[ -f "$d/$ov.dtbo" ]] && found=1; done
  [[ -n "$found" ]] || missing+=" $ov"
done
check "every overlay in the panel catalogue is on the image" test "${#ovdirs[@]}" -gt 0 -a -z "$missing"
[[ -z "$missing" ]] || echo "    missing overlays:$missing"
check "udev starts the kiosk when a touch screen appears" test -f "$R/etc/udev/rules.d/70-sdr-kiosk.rules"
check "panel catalogue lists the official 7\" panel" bash -c "chroot '$R' /usr/lib/sdr-box/kiosk/sdr-kiosk --list-panels | grep -q '^dsi7 '"

if [[ "$MODE" == first-boot ]]; then
  info "Published image: no login inside, set at the first boot"
  check "password locked in the image" bash -c "chroot '$R' passwd -S '$USERNAME' | awk '{print \$2}' | grep -qx L"
  check "no authorized_keys in the image" bash -c "! test -s '$R/home/$USERNAME/.ssh/authorized_keys'"
  check "sdrbox-credentials.txt template on the boot partition" grep -q '^#password=' "$R/boot/firmware/sdrbox-credentials.txt"
  check "sdr-image-credentials.service enabled" test -L "$R/etc/systemd/system/sysinit.target.wants/sdr-image-credentials.service"
  first_boot() { chroot "$R" /usr/lib/sdr-box/image/first-boot-credentials.sh; }
  # 1. The owner filled in a password and a key.
  key=$(cat "$REPO/.github/ci-fixtures/example.pub")
  printf 'password=Correct horse 1\nssh_key=%s\n' "$key" >> "$R/boot/firmware/sdrbox-credentials.txt"
  check "first boot with password and key" first_boot
  check "password set (not locked, not expired)" bash -c "chroot '$R' passwd -S '$USERNAME' | awk '{print \$2}' | grep -qx P"
  check "key installed, SSH password login off" bash -c \
    "grep -qF '$key' '$R/home/$USERNAME/.ssh/authorized_keys' && grep -q 'PasswordAuthentication no' '$R/etc/ssh/sshd_config.d/10-sdr-box.conf'"
  check "password removed from the card" bash -c "! grep -q 'Correct horse' '$R/boot/firmware/sdrbox-credentials.txt'"
  # 2. Nothing filled in: a random password, shown and expired.
  rm -f "$R/var/lib/sdr-box/credentials.done" "$R/home/$USERNAME/.ssh/authorized_keys" "$R/etc/ssh/sshd_config.d/10-sdr-box.conf"
  sed -i '/^ssh_key=/d' "$R/boot/firmware/sdrbox-credentials.txt"
  check "first boot with nothing filled in" first_boot
  check "random password written to the card and the console, expired" bash -c \
    "grep -q '^password: ' '$R/boot/firmware/sdrbox-password.txt' && test -f '$R/etc/issue.d/sdr-box-password.issue' &&
     chroot '$R' chage -l '$USERNAME' | grep -qi 'must be changed'"
fi

df -h "$MNT" | tail -n1
echo
[[ $FAILS == 0 ]] || die "$FAILS check(s) failed"
ok "Pi image checks passed: $(basename "$IMG")"
