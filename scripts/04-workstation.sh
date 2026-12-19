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
load_sdr_box_conf /etc/sdr-box.conf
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
# System site packages give the venv the apt-installed SoapySDR and GNU Radio
# bindings; pip keeps their versions (lib.sh, setup_python_venv).
setup_python_venv /opt/sdr-box/venv sigmf jupyterlab pandas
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
# The sdrbox package ships this one as a conffile: leave it to the package.
install_unpackaged 0644 "$REPO/system/logrotate-sdr-box" /etc/logrotate.d/sdr-box
ok "Journal persistent (1 GB cap); /var/log/sdr-box rotated weekly"

info "Time sync (decoders such as FT8 need the clock within about 1 s)"
systemctl enable --now chrony >/dev/null 2>&1 || true
chronyc tracking 2>/dev/null | grep -E 'System time|Leap status' | sed 's/^/  /' || true

info "Firewall: web ports for the local network only (docs/security.md)"
# With the sdrbox package installed, it provides all of these (in /usr/lib):
# no copy here then, and older script copies in /etc and /usr/local go.
drop_script_shadows
install_unpackaged 0644 "$REPO/scripts/lib.sh" /usr/lib/sdr-box/scripts/lib.sh
install_unpackaged 0755 "$REPO/scripts/firewall.sh" /usr/lib/sdr-box/scripts/firewall.sh
install_unpackaged 0755 "$REPO/scripts/soapyremote-guard.sh" /usr/lib/sdr-box/scripts/soapyremote-guard.sh
install_unpackaged 0644 "$REPO/systemd/sdr-box-firewall.service" /etc/systemd/system/sdr-box-firewall.service \
  /usr/lib/systemd/system/sdr-box-firewall.service
systemctl daemon-reload
if [[ "${SDR_FIREWALL:-1}" == 1 ]] && have nft; then
  systemctl enable --now sdr-box-firewall.service >/dev/null && systemctl restart sdr-box-firewall.service
  ok "Web ports ${SDR_FIREWALL_PORTS:-8073 8080 8078 8100 30003 30004 30005 30200-30399} open to ${SDR_ALLOWED_NETS:-private networks} only; SoapyRemote has its own exact-peer policy"
else
  systemctl disable --now sdr-box-firewall.service >/dev/null 2>&1 || true
  warn "Firewall off (SDR_FIREWALL=${SDR_FIREWALL:-} or nft missing): web ports open to every network"
fi

info "Weekly backup of stations, settings and decoded messages"
if have sdrbox; then
  for u in sdrbox-backup.service sdrbox-backup.timer; do
    install_unpackaged 0644 "$REPO/systemd/$u" "/etc/systemd/system/$u" "/usr/lib/systemd/system/$u"
  done
  systemctl daemon-reload && systemctl enable --now sdrbox-backup.timer >/dev/null
  ok "sdrbox-backup.timer: Sundays 03:30 into /var/backups/sdrbox, newest 8 kept"
else
  warn "sdrbox not installed yet; enable later: sudo systemctl enable --now sdrbox-backup.timer"
fi

info "Command-line shortcuts"
# Use the same library directory as the packaged lib.sh. Only install a
# helper if dpkg does not supply it. sdr-build is a workstation extra.
for tool in sdr-record:record-iq.sh sdr-check:02-check-devices.sh sdr-build:build-from-source.sh; do
  name=${tool%%:*}
  helper=${tool#*:}
  if ! packaged "/usr/bin/$name"; then
    install_unpackaged 0755 "$REPO/scripts/$helper" "/usr/lib/sdr-box/scripts/$helper"
    ln -sf "/usr/lib/sdr-box/scripts/$helper" "/usr/local/bin/$name"
  fi
done
ok "sdr-record, sdr-build and sdr-check are on PATH"

usermod -aG plugdev "$TARGET_USER"
echo
ok "Workstation ready. Data: $SDR_DATA   Python: source /opt/sdr-box/venv/bin/activate"
