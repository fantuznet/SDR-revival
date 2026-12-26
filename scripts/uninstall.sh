#!/usr/bin/env bash
# Undo the SDR box setup: what 01-install.sh and 04-workstation.sh put on the
# system outside of apt packages, and optionally the sdr-box packages.
# Never touches recordings and decoded data (/srv/sdr), device firmware, or
# the drivers and tools installed from the distribution archive.
#
# Usage: sudo ./uninstall.sh [--dry-run] [--packages] [--yes]
#   --dry-run   list what would be removed; change nothing (no sudo needed)
#   --packages  also purge the sdr-box, sdrbox and sdrdsp packages (their
#               settings in /etc/sdrbox go too; a backup is made first)
#   --yes       do not ask before removing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

DRY=0; PACKAGES=0
for a in "$@"; do
  case "$a" in
    --dry-run)  DRY=1 ;;
    --packages) PACKAGES=1 ;;
    --yes)      export SDRBOX_YES=1 ;;
    -h|--help)  sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $a" ;;
  esac
done
[[ $DRY == 1 ]] || need_root

# Files and links the scripts install by hand (packages own their own copies
# under /usr/lib and are removed by apt).
FILES=(
  /etc/modprobe.d/sdr-box-blacklist.conf
  /etc/udev/rules.d/60-sdr-box.rules
  /etc/systemd/system/sdr-healthcheck.service
  /etc/systemd/system/sdr-healthcheck.timer
  /etc/systemd/system/sdr-box-firewall.service
  /etc/systemd/system/sdrbox-backup.service
  /etc/systemd/system/sdrbox-backup.timer
  /usr/lib/sdr-box/scripts/lib.sh
  /usr/lib/sdr-box/scripts/02-check-devices.sh
  /usr/lib/sdr-box/scripts/record-iq.sh
  /usr/lib/sdr-box/scripts/build-from-source.sh
  /usr/lib/sdr-box/scripts/firewall.sh
  /usr/lib/sdr-box/scripts/soapyremote-guard.sh
  /etc/apt/sources.list.d/sdr-box-backports.sources
  /etc/tmpfiles.d/sdr-box.conf
  /etc/tmpfiles.d/sdr-edge.conf
  /etc/systemd/system/sdr-soapyremote.service
  /etc/sysctl.d/60-sdr-soapyremote.conf
  /etc/systemd/journald.conf.d/sdr-box.conf
  /etc/logrotate.d/sdr-box
  /usr/local/bin/sdr-record
  /usr/local/bin/sdr-build
  /usr/local/bin/sdr-check
)
DIRS=(/opt/sdr-box/scripts /opt/sdr-box/venv /usr/local/lib/sdr-box-codecs)
KEEP=(/etc/sdr-box.conf /srv/sdr /var/log/sdr-box /opt/sdr-box/src /var/backups/sdrbox)

# The FPGA image `sdrbox firmware install` put before the distribution's. It
# stays as long as sdrbox does: without it a bladeRF 1 stops receiving.
[[ $PACKAGES == 0 ]] || FILES+=(/usr/etc/Nuand/bladeRF/hostedx115.rbf)

owned_by_package() { dpkg -S "$1" >/dev/null 2>&1; }

todo=()
for f in "${FILES[@]}"; do
  if [[ -e $f || -L $f ]] && ! owned_by_package "$f"; then todo+=("$f"); fi
done
for d in "${DIRS[@]}"; do [[ -d $d ]] && todo+=("$d"); done
pkgs=()
if [[ $PACKAGES == 1 ]]; then
  for p in sdrdsp sdrbox sdr-box; do
    dpkg-query -W -f='${db:Status-Abbrev}' "$p" 2>/dev/null | grep '^[ir]' >/dev/null && pkgs+=("$p")
  done
fi

if [[ ${#todo[@]} -eq 0 && ${#pkgs[@]} -eq 0 ]]; then
  ok "Nothing to remove."
  exit 0
fi
info "Would remove:"
for f in "${todo[@]}"; do echo "  $f"; done
[[ ${#pkgs[@]} -eq 0 ]] || echo "  packages (purge): ${pkgs[*]}"
info "Kept (remove by hand if you want): ${KEEP[*]}"
if [[ $DRY == 1 ]]; then exit 0; fi
confirm "Remove these?" || exit 1

booted() { [[ -d /run/systemd/system ]]; }
# Units whose files go below: disabled first (their links in /etc would be
# left dangling), stopped too on a running system. A unit that will not stop
# is reported; the rest of the uninstall still runs.
for unit in sdr-healthcheck.timer sdrbox-backup.timer sdr-box-firewall.service sdr-soapyremote.service; do
  [[ -e /etc/systemd/system/$unit ]] || continue
  now=(); booted && now=(--now)
  systemctl disable "${now[@]}" "$unit" >/dev/null 2>&1 || warn "Could not disable $unit; check: systemctl status $unit"
done
if [[ ${#pkgs[@]} -gt 0 ]]; then
  if [[ -d /etc/sdrbox ]]; then
    backup="/root/sdrbox-etc-$(date +%Y%m%d-%H%M%S).tar.gz"
    # No purge without the backup the help text promises.
    tar -czf "$backup" -C /etc sdrbox || die "Could not back up /etc/sdrbox to $backup; nothing purged"
    ok "Backed up /etc/sdrbox to $backup"
  fi
  apt-get purge -y -qq "${pkgs[@]}"
  ok "Purged ${pkgs[*]}"
fi
for f in "${todo[@]}"; do rm -rf -- "$f"; done
ok "Removed ${#todo[@]} file(s) and folder(s)"
if [[ -d /usr/lib/sdr-box/scripts ]]; then rmdir --ignore-fail-on-non-empty /usr/lib/sdr-box/scripts /usr/lib/sdr-box 2>/dev/null || true; fi
if booted; then
  systemctl daemon-reload
  [[ -d /run/udev ]] && udevadm control --reload-rules || true
fi
[[ -d /usr/etc/Nuand ]] && rmdir --ignore-fail-on-non-empty /usr/etc/Nuand/bladeRF /usr/etc/Nuand /usr/etc 2>/dev/null || true
[[ -d /opt/sdr-box ]] && rmdir --ignore-fail-on-non-empty /opt/sdr-box
info "The SDR drivers and tools from the distribution stay installed; remove them with apt if needed."
info "Reboot to load the kernel DVB drivers again."
