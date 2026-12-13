#!/usr/bin/env bash
# SDR box base install for Ubuntu 26.04 LTS and Debian 13 (trixie).
# Installs drivers, SoapySDR modules, tools, the bladeRF x115 FPGA image,
# kernel-module blacklists, udev access and Docker for OpenWebRX+.
# Safe to re-run. Touches no device firmware.
#
# Usage: sudo ./01-install.sh [--no-docker] [--no-gui] [--with-debs]
#        ./01-install.sh --dry-run | --check   [same options]
#   --with-debs  also build and install the sdr-box, sdrbox and sdrdsp packages
#                (scripts/build-debs.sh): controller, dashboard, first-boot setup;
#                the packages then own the blacklist, udev rule and health timer.
#   --dry-run    show what an install would add or change; changes nothing,
#                needs no sudo
#   --check      the same comparison, exit 1 if anything is missing (for after
#                an install, or in monitoring)
# Undo: ./uninstall.sh
#   On Debian without sudo: su -c 'SDRBOX_USER=<you> ./01-install.sh' 
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

WANT_DOCKER=1; WANT_GUI=1; WANT_DEBS=0; MODE=install
for a in "$@"; do
  case "$a" in
    --no-docker) WANT_DOCKER=0 ;;
    --no-gui)    WANT_GUI=0 ;;
    --with-debs) WANT_DEBS=1 ;;
    --dry-run)   MODE=dry-run ;;
    --check)     MODE=check ;;
    -h|--help)   sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $a" ;;
  esac
done

if [[ $MODE != install ]]; then
  # Compare the system with what an install would leave; change nothing.
  detect_distro
  info "Target: ${PRETTY_NAME:-unknown} ($([[ $DISTRO_SUPPORTED == 1 ]] && echo supported || echo 'not a tested release'))"
  MISSING=0
  have_file() { local f; for f in "$@"; do [[ -e $f ]] && return 0; done; return 1; }
  item() {  # item <0 if present> <description>
    if [[ $1 == 0 ]]; then ok "$2"
    else MISSING=$((MISSING + 1)); if [[ $MODE == check ]]; then fail "$2"; else warn "would add: $2"; fi; fi
  }
  chk() {  # chk <description> <command...>: present when the command succeeds
    local d=$1; shift
    if "$@"; then item 0 "$d"; else item 1 "$d"; fi
  }
  in_plugdev() { id -nG "$1" 2>/dev/null | tr ' ' '\n' | grep -qx plugdev; }
  installed() { dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null | grep -q '^ii'; }
  lists=(base); [[ $WANT_GUI == 1 ]] && lists+=(desktop)
  for l in "${lists[@]}"; do
    mapfile -t PKGS < <(pkglist "$l")
    absent=(); for p in "${PKGS[@]}"; do installed "$p" || absent+=("$p"); done
    item "${#absent[@]}" "packages ($l.list): ${#PKGS[@]} listed${absent:+, not installed: ${absent[*]}}"
  done
  case "$DISTRO" in
    debian) chk "Debian contrib component (bladeRF FPGA/FX3)" grep -rqs contrib /etc/apt/sources.list /etc/apt/sources.list.d/
            chk "${CODENAME:-trixie}-backports source (SDR++)" have_file /etc/apt/sources.list.d/sdr-box-backports.sources ;;
    ubuntu) chk "Ubuntu universe component" grep -rqsE '(^|\s)universe' /etc/apt/sources.list /etc/apt/sources.list.d/ ;;
  esac
  chk "kernel driver blacklist" have_file /etc/modprobe.d/sdr-box-blacklist.conf /usr/lib/modprobe.d/sdr-box-blacklist.conf
  chk "udev rule (radios for group plugdev)" have_file /etc/udev/rules.d/60-sdr-box.rules /usr/lib/udev/rules.d/60-sdr-box.rules
  TARGET_USER="$(target_user)"
  chk "$TARGET_USER in group plugdev" in_plugdev "$TARGET_USER"
  chk "daily health check timer" have_file /etc/systemd/system/sdr-healthcheck.timer /usr/lib/systemd/system/sdr-healthcheck.timer
  if [[ $WANT_DOCKER == 1 ]]; then
    chk "Docker (for OpenWebRX+)" have docker
  fi
  if [[ $WANT_DEBS == 1 ]]; then
    for p in sdr-box sdrbox sdrdsp; do chk "package $p" installed "$p"; done
  fi
  # The install only warns about this one too (the image comes from nuand.com).
  FPGA=$(find /usr/share/Nuand/bladeRF -name 'hostedx115*.rbf' 2>/dev/null | head -n1 || true)
  if [[ -n $FPGA ]]; then ok "bladeRF x115 FPGA image"
  else warn "no bladeRF x115 FPGA image: https://www.nuand.com/fpga_images/ (not counted)"; fi
  echo
  if [[ $MISSING == 0 ]]; then ok "Nothing to do: the install is complete."; exit 0; fi
  if [[ $MODE == check ]]; then fail "$MISSING item(s) missing; run: sudo $0"; exit 1; fi
  info "$MISSING item(s) would be added by: sudo $0 ${*/--dry-run/}"
  exit 0
fi

need_root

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
