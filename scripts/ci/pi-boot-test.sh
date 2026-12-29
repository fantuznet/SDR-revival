#!/usr/bin/env bash
# CI: start a Raspberry Pi image from image/build-pi.sh on QEMU's emulated Pi 3
# and log in over SSH, the way an owner does on the first boot.
#
#   scripts/ci/pi-boot-test.sh IMAGE.img[.xz] [user]
#
# For images built with --first-boot-credentials: the test writes a password into
# sdrbox-credentials.txt on a copy of the card. It proves the software side of
# the first boot (kernel, initramfs, file system growth, login, services, setup
# wizard, dashboard). The emulator has no Pi firmware, no radios, no Wi-Fi and no
# touch screen, and is much slower than a Pi: it says nothing about those, nor
# about speed.
#
# Needs qemu-system-arm, mtools, fdisk, xz-utils, e2fsprogs, device-tree-compiler,
# python3, sshpass and ssh.
# PI_BOOT_MINUTES (default 35): how long to wait for the login.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"
IMG="${1:?image file}"; USERNAME="${2:-sdr}"
MINUTES="${PI_BOOT_MINUTES:-35}"
PASSWORD="boot-test-$RANDOM$RANDOM"
FAILS=0
W="$(mktemp -d)"; QEMU=""
cleanup() {
  [[ -z "$QEMU" ]] || kill "$QEMU" 2>/dev/null || true
  rm -rf "$W"
}
trap cleanup EXIT
# The console without colours, progress lines and half-written escape codes.
console() { tr '\r' '\n' < "$W/console" | sed 's/\x1b\[[0-9;?]*[a-zA-Z]//g' | grep -aE '.{4}' | grep -av ' Job ' | tail -n "$1"; }
# more_time_for_udev < unit: a drop-in with the unit's own ExecStartPost lines,
# where `udevadm control --reload` waits 10 minutes instead of 60 s. Nothing for
# a unit without that line.
more_time_for_udev() {
  awk '/^ExecStartPost=/ { if (sub(/udevadm control --reload$/, "& --timeout=600")) found = 1; lines = lines $0 "\n" }
       END { if (found) printf "[Service]\nExecStartPost=\n%s", lines }'
}

info "A copy of the card, 8 GB"
RAW="$W/card.img"
if [[ "$IMG" == *.xz ]]; then xz -dc -T0 "$IMG" > "$RAW"; else cp --sparse=always "$IMG" "$RAW"; fi
truncate -s 8G "$RAW"   # QEMU wants a power of two
before=$(sfdisk -J "$RAW" | python3 -c 'import json,sys; print(json.load(sys.stdin)["partitiontable"]["partitions"][1]["size"])')
root=$(sfdisk -J "$RAW" | python3 -c 'import json,sys; print(json.load(sys.stdin)["partitiontable"]["partitions"][1]["start"] * 512)')
boot=$(sfdisk -J "$RAW" | python3 -c 'import json,sys; print(json.load(sys.stdin)["partitiontable"]["partitions"][0]["start"] * 512)')
card() { mcopy -n -i "$RAW@@$boot" "$@"; }
card ::/sdrbox-credentials.txt "$W/credentials.txt"
printf 'password=%s\n' "$PASSWORD" >> "$W/credentials.txt"
mcopy -o -i "$RAW@@$boot" "$W/credentials.txt" ::/sdrbox-credentials.txt
# The Pi's firmware reads the kernel from the card; here QEMU gets the same files.
dir=::/; card ::/kernel8.img "$W/kernel" 2>/dev/null || { dir=::/current/; card "${dir}vmlinuz" "$W/kernel"; }
card "${dir}initramfs8" "$W/initrd" 2>/dev/null || card "${dir}initrd.img" "$W/initrd"
card "${dir}bcm2710-rpi-3-b.dtb" "$W/pi3.dtb"
card "${dir}cmdline.txt" "$W/cmdline"
# Ubuntu's config.txt picks its USB driver with the dwc2 overlay. The Pi's
# firmware applies it; here the same properties go in by hand, as a USB host.
card ::/config.txt "$W/config.txt"
if grep -qx 'dtoverlay=dwc2' "$W/config.txt"; then
  usb=$(fdtget "$W/pi3.dtb" /aliases usb)
  fdtput -t s "$W/pi3.dtb" "$usb" compatible brcm,bcm2835-usb
  fdtput -t s "$W/pi3.dtb" "$usb" dr_mode host
  fdtput -t x "$W/pi3.dtb" "$usb" g-np-tx-fifo-size 20
  fdtput -t x "$W/pi3.dtb" "$usb" g-rx-fifo-size 22e
  fdtput -t x "$W/pi3.dtb" "$usb" g-tx-fifo-size 200 200 200 200 200 100 100
fi
if gzip -t "$W/kernel" 2>/dev/null; then gzip -dc "$W/kernel" > "$W/Image"; else mv "$W/kernel" "$W/Image"; fi
# The card's own kernel options, with the emulator's serial console, no watchdog
# (QEMU resets as soon as it is armed), long unit time limits and without the
# VOLK profiling, which would take the emulated CPU for itself. net.ifnames=0:
# the emulated USB network card is then eth0, as in network-config.
args="$(tr ' ' '\n' < "$W/cmdline" | grep -vE '^(console=|quiet$|splash$|$)' | tr '\n' ' ')"
args+="console=ttyAMA1,115200 console=ttyAMA0,115200 systemd.log_color=0 systemd.watchdog_sec=0 watchdog_disarm=0"
args+=" systemd.default_timeout_start_sec=900 systemd.mask=sdrdsp-volk.service net.ifnames=0"
# One more time limit, which systemd's option does not reach: Ubuntu's
# netplan-configure.service has udevd reload its rules, and udevadm gives up
# after 60 s. udevd answers only when it is through with the devices of the
# start, and that takes minutes here (Ubuntu's own image fails the same way).
udev=$(debugfs -R "cat /usr/lib/systemd/system/netplan-configure.service" "$RAW?offset=$root" 2>/dev/null | more_time_for_udev) \
  || warn "debugfs could not read the card: netplan-configure.service keeps its limit of 60 s"
if [[ -n "$udev" ]]; then
  args+=" systemd.set_credential_binary=systemd.unit-dropin.netplan-configure.service:$(base64 -w0 <<<"$udev")"
fi

info "Boot (kernel options: $args)"
PORT=$((20000 + RANDOM % 20000))
: > "$W/console"
qemu-system-aarch64 -M raspi3b -smp 4 -m 1G -display none -no-reboot \
  -kernel "$W/Image" -dtb "$W/pi3.dtb" -initrd "$W/initrd" -append "$args" \
  -drive "file=$RAW,if=sd,format=raw" \
  -device usb-net,netdev=n0 -netdev "user,id=n0,hostfwd=tcp:127.0.0.1:$PORT-:22" \
  -serial "file:$W/console" -serial "file:$W/console1" -monitor none > "$W/qemu" 2>&1 &
QEMU=$!
remote() { # remote <command...>: as the login user, over SSH
  SSHPASS="$PASSWORD" timeout 300 sshpass -e ssh -p "$PORT" -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=60 "$USERNAME@127.0.0.1" "$@"
}
start=$SECONDS; login=0
while (( SECONDS - start < MINUTES * 60 )); do
  if ! kill -0 "$QEMU" 2>/dev/null; then cat "$W/qemu"; fail "the emulated Pi stopped"; break; fi
  if remote true 2>/dev/null; then login=1; break; fi
  echo "    $(( (SECONDS - start) / 60 )) min: $(console 1 | cut -c1-110)"
  sleep 20
done
if [[ $login == 0 ]]; then console 60; remote true || true; die "no login over SSH as $USERNAME within $MINUTES minutes"; fi
ok "login over SSH with the password from sdrbox-credentials.txt, after $(( (SECONDS - start) / 60 )) min"

check() { # check <description> <command run on the Pi>
  if remote "$2" > "$W/out" 2>&1; then ok "$1"
  else fail "$1"; sed 's/^/    /' "$W/out" | tail -n 20; FAILS=$((FAILS + 1)); fi
}
info "On the emulated Pi"
state=$(remote "timeout 280 systemctl is-system-running --wait" || true)
echo "    system: ${state:-still starting}"
check "root file system grown to the card" \
  "test \$(lsblk -bnro SIZE \$(findmnt -no SOURCE /) | head -n1) -gt $((before * 512 + 1000000000))"
check "password taken off the card" "! grep -q '^password=.' /boot/firmware/sdrbox-credentials.txt"
check "compressed swap in RAM" "grep -q '^/dev/zram' /proc/swaps"
check "firewall up" "systemctl is-active --quiet sdr-box-firewall.service"
check "setup wizard ran and found no radio" \
  "test \"\$(systemctl show -P Result sdrbox-firstboot.service)\" = success && ! test -e /etc/sdrbox/.configured"
# The daily health check has no radio to check and says so. A unit that ran
# into its own time limit is the slow emulator's fault (listed below).
# Fail closed if systemctl or the filter fails. Keep a summary within the
# last 20 lines printed by check(), even when status prints a long journal.
check "SDR box and SSH units did not fail" "bash -o pipefail -s" <<'UNITS'
units=$(systemctl --failed --no-legend --plain --no-pager | LC_ALL=C awk '
  $1 ~ /^(sdr|ssh)/ && $1 != "sdr-healthcheck.service" {
    if (++count > 16 || length($1) > 255) exit 1
    print $1
  }') || {
  printf 'could not list failed units (limit 16 SDR box or SSH units)\n%s\n' "$units"
  exit 1
}
failed=()
while read -r unit; do
  [[ -n "$unit" ]] || continue
  result=$(systemctl show -P Result -- "$unit" | head -c 128) || result=unknown
  [[ "$result" == timeout ]] && continue
  failed+=("$unit (Result=${result:-unknown})")
  systemctl status --no-pager -n 15 -- "$unit" 2>&1 | head -c 16384
done <<< "$units"
if (( ${#failed[@]} )); then
  echo
  printf 'failed unit: %s\n' "${failed[@]}"
  exit 1
fi
UNITS
# The dashboard runs without radios. Its button looks for some, and starts no
# setup when there are none.
API="curl -fsS --cacert /etc/sdrbox/tls/server.crt -H \"Authorization: Bearer \$(cat /etc/sdrbox/token)\" -H 'X-Sdrbox: 1'"
check "dashboard runs without radios and offers to find some" \
  "for i in \$(seq 90); do $API https://127.0.0.1:8080/api/firstrun 2>/dev/null | grep -F '\"pending\":true' && exit 0; sleep 2; done
   systemctl status --no-pager -n 30 sdrbox.service; exit 1"
check "Find radios looks and finds none here" \
  "$API -X POST https://127.0.0.1:8080/api/firstrun/find | tee /tmp/find.json; grep -qF '\"queued\":false' /tmp/find.json"
check "a request from the dashboard starts the setup wizard" \
  "systemctl is-active --quiet sdrbox-find-radios.path && before=\$(systemctl show -P ExecMainStartTimestampMonotonic sdrbox-firstboot.service) &&
   echo test > /var/lib/sdrbox/find-radios &&
   for i in \$(seq 30); do [ \"\$(systemctl show -P ExecMainStartTimestampMonotonic sdrbox-firstboot.service)\" != \"\$before\" ] && exit 0; sleep 2; done; exit 1"
check "security updates install by themselves" "systemctl is-active --quiet apt-daily-upgrade.timer"
# The dashboard checks can change the running units. Use one fresh snapshot
# for both the final list and the diagnostics, in a single timed SSH session.
if ! remote "bash -o pipefail -s" <<'REPORT'
others=$(systemctl --failed --no-legend --plain --no-pager | LC_ALL=C awk '
  NF {
    if (++count > 32 || length($1) > 255) exit 1
    print $1
  }') || {
  printf 'could not list failed units (limit 32 units)\n%s\n' "$others"
  exit 1
}
while read -r unit; do
  [[ -n "$unit" ]] || continue
  echo "    failed unit: $unit"
done <<< "$others"
while read -r unit; do
  # No board revision in the emulator and no radios, so these two fail here.
  case "$unit" in ""|rpi-eeprom-update.service|sdr-healthcheck.service) continue ;; esac
  echo "[WARN] failed in the emulator, worth a look: $unit"
  # Reserve half the 16 KiB for the journal. Long command lines and
  # verbose status output must not hide the cause of a first-boot failure.
  {
    systemctl show -p Result -p ExecMainStatus -p ExecStart -p ExecStartPost -- "$unit" 2>&1 | head -c 4096
    echo
    systemctl status --no-pager -n 0 -- "$unit" 2>&1 | head -c 4096
    echo
    journalctl -b --no-pager -o short-monotonic -n 25 -u "$unit" 2>&1 | head -c 8192
  } | sed 's/^/    /' || echo "    incomplete diagnostics for $unit"
  echo  # A clipped log may end mid-line.
done <<< "$others"
REPORT
then
  fail "could not report failed units after dashboard checks"
  FAILS=$((FAILS + 1))
fi

echo
[[ $FAILS == 0 ]] || { console 40; die "$FAILS check(s) failed"; }
ok "First boot on an emulated Pi 3 passed: $(basename "$IMG")"
