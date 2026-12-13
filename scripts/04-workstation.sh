#!/usr/bin/env bash
# Turns the base install into an SDR workstation: build toolchain, decoders,
# Python environment, data folders with retention, logging, time sync and
# USB/CPU tuning for several SDRs streaming at once.
# Run after 01-install.sh. Safe to re-run.
#
# Usage: sudo ./04-workstation.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
need_root
REPO="$(cd .. && pwd)"
TARGET_USER="$(target_user)"
detect_distro
[[ $DISTRO_SUPPORTED == 1 ]] || warn "Tested on Ubuntu 26.04 and Debian 13; this is $PRETTY_NAME"

info "Settings file"
[[ -f /etc/sdr-box.conf ]] || install -m 0644 "$REPO/config/sdr-box.conf" /etc/sdr-box.conf
# shellcheck source=../config/sdr-box.conf
source /etc/sdr-box.conf
ok "/etc/sdr-box.conf (data in $SDR_DATA)"

apt-get update -qq

info "Build toolchain and SDR development headers"
mapfile -t L < <(pkglist build); install_each "${L[@]}"

info "Decoders and analysis tools"
mapfile -t L < <(pkglist decoders); install_each "${L[@]}"

info "Monitoring and diagnostics"
mapfile -t L < <(pkglist monitoring); install_each "${L[@]}"

info "Python environment at /opt/sdr-box/venv"
mapfile -t L < <(pkglist python); install_each "${L[@]}"
if [[ ! -x /opt/sdr-box/venv/bin/python ]]; then
  # System site packages give the venv the apt-installed SoapySDR and GNU Radio bindings.
  python3 -m venv --system-site-packages /opt/sdr-box/venv
fi
/opt/sdr-box/venv/bin/pip install -q --upgrade pip
/opt/sdr-box/venv/bin/pip install -q sigmf jupyterlab pandas \
  || warn "pip packages failed; retry later: /opt/sdr-box/venv/bin/pip install sigmf jupyterlab pandas"
chgrp -R plugdev /opt/sdr-box/venv && chmod -R g+w /opt/sdr-box/venv

info "Data folders, retention and USB tuning (systemd-tmpfiles)"
sed -e "s|@SDR_DATA@|$SDR_DATA|g" \
    -e "s|@IQ_RETENTION_DAYS@|$IQ_RETENTION_DAYS|g" \
    -e "s|@DECODED_RETENTION_DAYS@|$DECODED_RETENTION_DAYS|g" \
    "$REPO/system/tmpfiles-sdr-box.conf.in" > /etc/tmpfiles.d/sdr-box.conf
if [[ "${CPU_PERFORMANCE:-0}" == 1 ]]; then
  echo 'w /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor - - - - performance' >> /etc/tmpfiles.d/sdr-box.conf
fi
systemd-tmpfiles --create /etc/tmpfiles.d/sdr-box.conf
systemctl enable --now systemd-tmpfiles-clean.timer >/dev/null
ok "usbfs buffer limit: $(cat /sys/module/usbcore/parameters/usbfs_memory_mb) MB (0 = unlimited)"
ok "IQ kept $IQ_RETENTION_DAYS days, decoded output $DECODED_RETENTION_DAYS days"

info "Logging"
install -D -m 0644 "$REPO/system/journald-sdr-box.conf" /etc/systemd/journald.conf.d/sdr-box.conf
mkdir -p /var/log/journal && systemd-tmpfiles --create --prefix /var/log/journal
systemctl restart systemd-journald
install -m 0644 "$REPO/system/logrotate-sdr-box" /etc/logrotate.d/sdr-box
ok "Journal persistent (1 GB cap); /var/log/sdr-box rotated weekly"

info "Time sync (decoders such as FT8 need the clock within about 1 s)"
systemctl enable --now chrony >/dev/null 2>&1 || true
chronyc tracking 2>/dev/null | grep -E 'System time|Leap status' | sed 's/^/  /' || true

info "Firewall: web ports for the local network only (docs/security.md)"
install -D -m 0755 "$REPO/scripts/firewall.sh" /usr/lib/sdr-box/scripts/firewall.sh
install -D -m 0644 "$REPO/systemd/sdr-box-firewall.service" /etc/systemd/system/sdr-box-firewall.service
systemctl daemon-reload
if [[ "${SDR_FIREWALL:-1}" == 1 ]] && have nft; then
  systemctl enable --now sdr-box-firewall.service >/dev/null && systemctl restart sdr-box-firewall.service
  ok "Ports ${SDR_FIREWALL_PORTS:-8073 8080 8078 30005 55132} open to ${SDR_ALLOWED_NETS:-private networks} only"
else
  systemctl disable --now sdr-box-firewall.service >/dev/null 2>&1 || true
  warn "Firewall off (SDR_FIREWALL=${SDR_FIREWALL:-} or nft missing): web ports open to every network"
fi

info "Weekly backup of stations, settings and decoded messages"
if have sdrbox; then
  install -D -m 0644 "$REPO/systemd/sdrbox-backup.service" /etc/systemd/system/sdrbox-backup.service
  install -D -m 0644 "$REPO/systemd/sdrbox-backup.timer" /etc/systemd/system/sdrbox-backup.timer
  systemctl daemon-reload && systemctl enable --now sdrbox-backup.timer >/dev/null
  ok "sdrbox-backup.timer: Sundays 03:30 into /var/backups/sdrbox, newest 8 kept"
else
  warn "sdrbox not installed yet; enable later: sudo systemctl enable --now sdrbox-backup.timer"
fi

info "Command-line shortcuts"
cp -r "$REPO/scripts" /opt/sdr-box/
ln -sf /opt/sdr-box/scripts/record-iq.sh          /usr/local/bin/sdr-record
ln -sf /opt/sdr-box/scripts/build-from-source.sh  /usr/local/bin/sdr-build
ln -sf /opt/sdr-box/scripts/02-check-devices.sh   /usr/local/bin/sdr-check
ok "sdr-record, sdr-build and sdr-check are on PATH"

usermod -aG plugdev "$TARGET_USER"
echo
ok "Workstation ready. Data: $SDR_DATA   Python: source /opt/sdr-box/venv/bin/activate"
