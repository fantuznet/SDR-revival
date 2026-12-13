#!/usr/bin/env bash
# CI: look inside a Raspberry Pi image built by image/build-pi.sh and check
# that it is ready to boot as an SDR box edge node. Needs root and an arm64
# host (it runs the image's own sdrbox in a chroot).
#
#   sudo scripts/ci/pi-image-check.sh dist/image/sdr-box-*-pi-raspios-*.img.xz [user]
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"
need_root
IMG="${1:?image file}"; USERNAME="${2:-sdr}"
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
LOOP="$(losetup --find --show --partscan --read-only "$RAW")"
for _ in $(seq 20); do [[ -b "${LOOP}p2" ]] && break; sleep 0.5; done
mount -o ro "${LOOP}p2" "$MNT"
mount -o ro "${LOOP}p1" "$MNT/boot/firmware"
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
for u in ssh sdr-ssh-hostkeys sdr-soapyremote sdrbox-firstboot sdr-box-firewall; do
  check "$u.service enabled" bash -c "ls '$R'/etc/systemd/system/*.wants/$u.service '$R'/etc/systemd/system/*.wants/$u.socket 2>/dev/null | grep -q ."
done
check "health-check timer enabled" test -L "$R/etc/systemd/system/timers.target.wants/sdr-healthcheck.timer"
check "no policy-rc.d left behind" test ! -e "$R/usr/sbin/policy-rc.d"
check "resolv.conf restored" bash -c "! test -e '$R/etc/resolv.conf.sdrbox' && ! test -L '$R/etc/resolv.conf.sdrbox'"
check "repository source in /opt/sdr-box/src" test -x "$R/opt/sdr-box/src/scripts/01-install.sh"
check "usbfs limit lifted at boot" test -f "$R/etc/tmpfiles.d/sdr-edge.conf"
check "readsb built into the image" test -x "$R/usr/local/bin/readsb"
check "no GNU Radio (edge node)" bash -c "! chroot '$R' dpkg -l gnuradio 2>/dev/null | grep -q '^ii'"

info "Software, run from the image"
check "sdrbox --version" chroot "$R" sdrbox --version
check "SoapySDR has all four radio modules" bash -c \
  "chroot '$R' SoapySDRUtil --info > /tmp/soapy.txt 2>&1; for m in rtlsdr airspy hackrf bladerf; do grep -q \$m /tmp/soapy.txt || exit 1; done"
check "edge wizard on a Pi 3 (simulated radios)" bash -c \
  "chroot '$R' env SDRBOX_BOARD=pi3 sdrbox --config /tmp/s.yaml setup --yes --dry-run --simulate demo | grep -q 'Edge-node profile'"
check "readsb --version" bash -c "chroot '$R' /usr/local/bin/readsb --version 2>&1 | grep -qi readsb"

df -h "$MNT" | tail -n1
echo
[[ $FAILS == 0 ]] || die "$FAILS check(s) failed"
ok "Pi image checks passed: $(basename "$IMG")"
