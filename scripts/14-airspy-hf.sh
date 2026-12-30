#!/usr/bin/env bash
# The SoapySDR driver of the Airspy HF+ (Dual Port and Discovery). sdrbox and
# sdrdsp open every radio through SoapySDR. Ubuntu has the driver as a package;
# Debian 13 has the library of the radio but not this driver, so there it is
# built from source at a pinned release. Safe to re-run.
#
# Usage: sudo ./14-airspy-hf.sh [--dry-run]
#   --dry-run      print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

# Pinned in sdrbox/src/sdrbox/decoder-pins.txt: tag and the commit it must point
# at (checked after the clone).
URL="https://github.com/pothosware/SoapyAirspyHF"
VERSION="$(decoder_pin SoapyAirspyHF version)"
COMMIT="$(decoder_pin SoapyAirspyHF commit)"
PACKAGE=soapysdr-module-airspyhf
BUILD_DEPS=(git build-essential cmake pkg-config libsoapysdr-dev libairspyhf-dev libusb-1.0-0-dev)
STAMP=/usr/local/share/sdr-box/soapyairspyhf.version

dry=0
for a in "$@"; do
  case "$a" in
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  echo "apt-get install airspyhf $PACKAGE, or where that package is missing:"
  echo "apt-get install ${BUILD_DEPS[*]}"
  echo "SoapyAirspyHF $VERSION ($COMMIT) -> /usr/local/lib/SoapySDR"
  exit 0
fi
need_root

built() { compgen -G "/usr/local/lib/SoapySDR/modules*/libairspyhfSupport.so" || true; }

info "Airspy HF+ driver for SoapySDR"
apt-get update -qq
install_each airspyhf soapysdr-tools
if apt_has "$PACKAGE"; then
  # Two copies of one driver would both be loaded.
  if [[ -n "$(built)" ]]; then rm -f "$(built)" "$STAMP"; fi
  install_each "$PACKAGE"
elif [[ -n "$(built)" && -f "$STAMP" && $(cat "$STAMP") == "$COMMIT" ]]; then
  ok "SoapyAirspyHF $VERSION is already installed"
else
  install_each "${BUILD_DEPS[@]}"
  fetch SoapyAirspyHF "$URL" "soapy-airspyhf-$VERSION" "$COMMIT"
  cmake_install SoapyAirspyHF
  keep_libs "$(built)"
  install -D -m 0644 /dev/stdin "$STAMP" <<<"$COMMIT"
fi
# The driver has to load, not only to be there.
SoapySDRUtil --info 2>/dev/null | grep 'Available factories' | grep airspyhf >/dev/null \
  || die "SoapySDR does not load the airspyhf driver (see: SoapySDRUtil --info)"
ok "SoapySDR has the driver airspyhf: docs/airspy-hf.md"
