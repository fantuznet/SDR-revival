#!/usr/bin/env bash
# SDR box base install for Ubuntu 26.04 LTS.
# Installs drivers, SoapySDR modules, tools, the bladeRF x115 FPGA image,
# kernel-module blacklists, udev access and Docker for OpenWebRX+.
# Safe to re-run. Touches no device firmware.
#
# Usage: sudo ./01-install.sh [--no-docker] [--no-gui]
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
# shellcheck source=lib.sh
source ./lib.sh
need_root

WANT_DOCKER=1; WANT_GUI=1
for a in "$@"; do
  case "$a" in
    --no-docker) WANT_DOCKER=0 ;;
    --no-gui)    WANT_GUI=0 ;;
    *) die "Unknown option: $a" ;;
  esac
done

TARGET_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"

. /etc/os-release
if [[ "${VERSION_ID:-}" != "26.04" ]]; then
  warn "Tested for Ubuntu 26.04, this is ${PRETTY_NAME:-unknown}. Package names may differ."
  confirm "Continue anyway?" || exit 1
fi

info "Enabling the universe component"
add-apt-repository -y universe >/dev/null
apt-get update

PKGS=(
  # Drivers and their command-line tools
  rtl-sdr airspy hackrf bladerf bladerf-firmware-fx3 bladerf-fpga-hostedx115
  # SoapySDR device layer
  soapysdr-tools soapysdr-module-rtlsdr soapysdr-module-airspy
  soapysdr-module-hackrf soapysdr-module-bladerf soapyremote-server
  # Processing and transmit
  gnuradio gr-osmosdr
  # Health-check helpers
  usbutils pciutils jq
)
GUI_PKGS=( sdrpp inspectrum gqrx-sdr )

info "Installing SDR packages"
apt-get install -y "${PKGS[@]}"
if [[ $WANT_GUI == 1 ]]; then
  apt-get install -y "${GUI_PKGS[@]}" || warn "Some GUI packages failed; install them later."
fi

info "Blacklisting kernel drivers that grab the SDRs"
cat > /etc/modprobe.d/sdr-box-blacklist.conf <<'EOF'
# Written by sdr-box 01-install.sh
# RTL-SDR sticks: stop the DVB-T TV driver claiming them
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2832_sdr
blacklist e4000
# HackRF: stop the kernel V4L2 driver claiming it (needed for Docker access)
blacklist hackrf
EOF
for m in dvb_usb_rtl28xxu rtl2832_sdr rtl2832 e4000 hackrf; do
  modprobe -r "$m" 2>/dev/null || true
done

info "Giving $TARGET_USER access to the SDRs (plugdev group)"
getent group plugdev >/dev/null || groupadd plugdev
usermod -aG plugdev "$TARGET_USER"
udevadm control --reload-rules
udevadm trigger

info "Checking the bladeRF x115 FPGA image"
FPGA=$(find /usr/share/Nuand/bladeRF -name 'hostedx115*.rbf' 2>/dev/null | head -n1 || true)
if [[ -n "$FPGA" ]]; then
  ok "FPGA image found: $FPGA (libbladeRF loads it automatically)"
else
  warn "No hostedx115.rbf in /usr/share/Nuand/bladeRF."
  warn "Download it from https://www.nuand.com/fpga_images/ and place it there as hostedx115.rbf"
fi

if [[ $WANT_DOCKER == 1 ]]; then
  info "Installing Docker for OpenWebRX+"
  apt-get install -y docker.io docker-compose-v2
  systemctl enable --now docker
  usermod -aG docker "$TARGET_USER"
fi

info "Installing the daily health check"
install -d -m 0755 /opt/sdr-box "$SDRBOX_LOG_DIR"
cp -r ../scripts /opt/sdr-box/
install -m 0644 ../systemd/sdr-healthcheck.service /etc/systemd/system/
install -m 0644 ../systemd/sdr-healthcheck.timer   /etc/systemd/system/
systemctl daemon-reload
systemctl enable sdr-healthcheck.timer

echo
ok "Base install done."
echo "Next:"
echo "  1. Reboot (applies the blacklist and group membership)."
echo "  2. Plug in ONE device at a time and run ./02-check-devices.sh <device>."
echo "  3. When all pass, run ./02-check-devices.sh all --together"
