#!/usr/bin/env bash
# Turns the base install into an SDR workstation: build toolchain, decoders,
# Python environment, data folders with retention, logging, time sync and
# USB/CPU tuning for several SDRs streaming at once.
# Run after 01-install.sh. Safe to re-run.
#
# Usage: sudo ./04-workstation.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
# shellcheck source=lib.sh
source ./lib.sh
need_root
REPO="$(cd .. && pwd)"
TARGET_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"

# Install each package on its own so one missing name never blocks the rest.
install_each() {
  local missing=()
  for p in "$@"; do
    if apt-get install -y -qq "$p" >/dev/null 2>&1; then printf '  %-28s ok\n' "$p"
    else printf '  %-28s %sunavailable%s\n' "$p" "$c_warn" "$c_off"; missing+=("$p"); fi
  done
  [[ ${#missing[@]} -eq 0 ]] || warn "Not installed: ${missing[*]} (build from source with build-from-source.sh if needed)"
}

info "Settings file"
[[ -f /etc/sdr-box.conf ]] || install -m 0644 "$REPO/config/sdr-box.conf" /etc/sdr-box.conf
# shellcheck source=../config/sdr-box.conf
source /etc/sdr-box.conf
ok "/etc/sdr-box.conf (data in $SDR_DATA)"

apt-get update -qq

info "Build toolchain and SDR development headers"
install_each build-essential cmake ninja-build meson git pkg-config ccache gdb \
  libusb-1.0-0-dev libfftw3-dev libvolk-dev libliquid-dev \
  libsoapysdr-dev librtlsdr-dev libairspy-dev libhackrf-dev libbladerf-dev \
  gnuradio-dev libzmq3-dev libboost-all-dev

info "Decoders and analysis tools"
install_each rtl-433 multimon-ng direwolf welle.io gnss-sdr wsjtx fldigi \
  gr-satellites satdump inspectrum gqrx-sdr sox ffmpeg

info "Monitoring and diagnostics"
install_each chrony sysstat htop iotop lm-sensors smartmontools nvme-cli \
  ethtool tmux git-lfs

info "Python environment at /opt/sdr-box/venv"
install_each python3-venv python3-numpy python3-scipy python3-matplotlib python3-soapysdr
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

info "Command-line shortcuts"
cp -r "$REPO/scripts" /opt/sdr-box/
ln -sf /opt/sdr-box/scripts/record-iq.sh          /usr/local/bin/sdr-record
ln -sf /opt/sdr-box/scripts/build-from-source.sh  /usr/local/bin/sdr-build
ln -sf /opt/sdr-box/scripts/02-check-devices.sh   /usr/local/bin/sdr-check
ok "sdr-record, sdr-build and sdr-check are on PATH"

usermod -aG plugdev "$TARGET_USER"
echo
ok "Workstation ready. Data: $SDR_DATA   Python: source /opt/sdr-box/venv/bin/activate"
