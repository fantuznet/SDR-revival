#!/usr/bin/env bash
# SDR box base install for Ubuntu 26.04 LTS and Debian 13 (trixie).
# Installs drivers, SoapySDR modules, tools, the bladeRF x115 FPGA image,
# kernel-module blacklists, udev access and Docker for OpenWebRX+.
# Safe to re-run. Touches no device firmware.
#
# Usage: sudo ./01-install.sh [--no-docker] [--no-gui] [--with-debs]
#   --with-debs  also build and install the sdr-box, sdrbox and sdrdsp packages
#                (scripts/build-debs.sh): controller, dashboard, first-boot setup;
#                the packages then own the blacklist, udev rule and health timer.
#   On Debian without sudo: su -c 'SDRBOX_USER=<you> ./01-install.sh' 
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
need_root

WANT_DOCKER=1; WANT_GUI=1; WANT_DEBS=0
for a in "$@"; do
  case "$a" in
    --no-docker) WANT_DOCKER=0 ;;
    --no-gui)    WANT_GUI=0 ;;
    --with-debs) WANT_DEBS=1 ;;
    *) die "Unknown option: $a" ;;
  esac
done

TARGET_USER="$(target_user)"
detect_distro
if [[ $DISTRO_SUPPORTED != 1 ]]; then
  warn "Tested on Ubuntu 26.04 and Debian 13; this is ${PRETTY_NAME:-unknown}. Package names may differ."
  confirm "Continue anyway?" || exit 1
fi
info "Target: $PRETTY_NAME"

setup_repos

info "Installing SDR packages"
mapfile -t PKGS < <(pkglist base)
install_each "${PKGS[@]}"
if [[ $WANT_GUI == 1 ]]; then
  info "Installing desktop tools"
  # SDR++ is only in backports on Debian 13; everything else comes from the main archive.
  mapfile -t DESK < <(pkglist desktop)
  for p in "${DESK[@]}"; do
    if [[ $p == sdrpp ]]; then
      if apt-cache policy sdrpp 2>/dev/null | grep -q 'Candidate: [0-9]'; then APT_EXTRA="$BACKPORTS" install_each sdrpp
      else install_sdrpp_upstream; fi
    else install_each "$p"; fi
  done
fi

# Containers and chroots have no running systemd or udev: skip the live steps there.
booted() { [[ -d /run/systemd/system ]]; }

info "Blacklisting kernel drivers that grab the SDRs"
if [[ $WANT_DEBS == 0 ]]; then
  # With --with-debs the sdr-box package installs it to /usr/lib/modprobe.d.
  install -m 0644 ../system/modprobe-sdr-box-blacklist.conf /etc/modprobe.d/sdr-box-blacklist.conf
fi
for m in dvb_usb_rtl28xxu rtl2832_sdr rtl2832 e4000 hackrf; do
  modprobe -r "$m" 2>/dev/null || true
done

info "Giving $TARGET_USER access to the SDRs (plugdev group)"
getent group plugdev >/dev/null || groupadd plugdev
usermod -aG plugdev "$TARGET_USER"
[[ $WANT_DEBS == 1 ]] || install -m 0644 ../system/udev-60-sdr-box.rules /etc/udev/rules.d/60-sdr-box.rules
if [[ -d /run/udev ]]; then
  udevadm control --reload-rules
  udevadm trigger
fi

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
  # Compose v2 is packaged as docker-compose-v2 on Ubuntu and docker-compose on Debian.
  install_each docker.io
  install_each docker-compose-v2 2>/dev/null; docker compose version >/dev/null 2>&1 || install_each docker-compose
  systemctl enable --now docker
  usermod -aG docker "$TARGET_USER"
fi

if [[ $WANT_DEBS == 1 ]]; then
  info "Building and installing the sdr-box packages"
  ./build-debs.sh --out ../dist
  DEBS=(../dist/sdr-box_*.deb ../dist/sdrbox_*.deb ../dist/sdrdsp_*.deb)
  if ! apt-get install -y -qq "${DEBS[@]}"; then
    # Usually a recommended firmware downloader that could not reach nuand.com:
    # drop it and install without it (re-run later: dpkg-reconfigure <package>).
    mapfile -t BROKEN < <(drop_broken)
    [[ ${#BROKEN[@]} -gt 0 ]] || die "Package install failed"
    warn "Skipping what failed to install: ${BROKEN[*]}"
    apt-get install -y -qq "${DEBS[@]}" "${BROKEN[@]/%/-}"
  fi
  ok "sdr-box, sdrbox and sdrdsp installed (dashboard after first boot with radios: http://$(hostname):8080)"
else
  info "Installing the daily health check"
  # Same path as the sdrbox package, so the unit file is shared.
  install -d -m 0755 /opt/sdr-box /usr/lib/sdr-box/scripts "$SDRBOX_LOG_DIR"
  install -m 0755 lib.sh 02-check-devices.sh record-iq.sh /usr/lib/sdr-box/scripts/
  install -m 0644 ../systemd/sdr-healthcheck.service /etc/systemd/system/
  install -m 0644 ../systemd/sdr-healthcheck.timer   /etc/systemd/system/
  if booted; then systemctl daemon-reload; fi
  systemctl enable sdr-healthcheck.timer
fi

echo
ok "Base install done."
echo "Next:"
echo "  1. Reboot (applies the blacklist and group membership)."
echo "  2. Plug in ONE device at a time and run ./02-check-devices.sh <device>."
echo "  3. When all pass, run ./02-check-devices.sh all --together"
