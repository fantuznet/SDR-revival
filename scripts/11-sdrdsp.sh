#!/usr/bin/env bash
# sdrdsp, the DSP toolkit (GNU Radio): live spectrum, listen/watch stations,
# the burst hunter, the gadgets, the live experiments and transmit. The PC
# and the live images get it with the sdr-box packages; this script adds it
# where only the sdrbox package is (the Raspberry Pi edge node), or to any
# box that lacks it: GNU Radio from the distro, then the sdrdsp package built
# from this repository. Safe to re-run.
#
# Usage: sudo ./11-sdrdsp.sh [--dry-run]
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
# shellcheck source=lib.sh
source ./lib.sh

DRY=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: $a" ;;
  esac
done
# What the sdrdsp package depends on and recommends (packaging/deb/sdrdsp/control.in).
PKGS=(gnuradio python3-numpy python3-scipy gr-osmosdr
      soapysdr-module-rtlsdr soapysdr-module-airspy soapysdr-module-hackrf soapysdr-module-bladerf)
if [[ $DRY == 1 ]]; then
  echo "apt install ${PKGS[*]}"
  echo "build-debs.sh --no-vulkan, then apt install the sdrdsp package"
  exit 0
fi
need_root
detect_distro
setup_repos

info "GNU Radio and the sdrdsp dependencies"
# Without recommends: GNU Radio recommends a whole desktop (size on an SD card).
APT_EXTRA=--no-install-recommends install_each "${PKGS[@]}"
(cd / && python3 -c 'from gnuradio import gr') || die "GNU Radio did not install (python3: from gnuradio import gr)"

info "Building and installing the sdrdsp package"
out=$(mktemp -d /tmp/sdr-box-sdrdsp.XXXXXX)
trap 'rm -rf "$out"' EXIT
./build-debs.sh --out "$out" --no-vulkan >/dev/null
chmod 0755 "$out"
DEBS=("$out"/sdrdsp_*_all.deb)
note_downgrades "${DEBS[@]}"
apt-get install -y -qq --allow-downgrades "${KEEP_CONFFILES[@]}" "${DEBS[@]}"
verify_installed_debs "${DEBS[@]}"
have sdrdsp || die "sdrdsp is not on PATH after the install"
ok "sdrdsp $(dpkg-query -W -f='${Version}' sdrdsp) installed (try: sdrdsp --help, sdrdsp invent list)"
