#!/usr/bin/env bash
# The SoapySDR driver of the SDRplay RSP receivers. sdrbox and sdrdsp open every
# radio through SoapySDR. This driver talks to the API of SDRplay, a program
# with a licence of its own that sdr-box may not pass on and does not accept for
# you: install that by hand first (docs/sdrplay.md). Then this builds the driver
# from source at a pinned release. Safe to re-run.
#
# Usage: sudo ./15-sdrplay.sh [--dry-run]
#   --dry-run      print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

# Pinned in sdrbox/src/sdrbox/decoder-pins.txt: tag and the commit it must point
# at (checked after the clone).
URL="https://github.com/pothosware/SoapySDRPlay3"
VERSION="$(decoder_pin SoapySDRPlay3 version)"
COMMIT="$(decoder_pin SoapySDRPlay3 commit)"
BUILD_DEPS=(git build-essential cmake pkg-config libsoapysdr-dev)
STAMP=/usr/local/share/sdr-box/soapysdrplay3.version

dry=0
for a in "$@"; do
  case "$a" in
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done

# As the driver's own build looks for them (FindLibSDRplay.cmake).
have_api() {
  [[ -f /usr/include/sdrplay_api.h || -f /usr/local/include/sdrplay_api.h ]] \
    && { compgen -G '/usr/lib/libsdrplay_api.so*' || compgen -G '/usr/local/lib/libsdrplay_api.so*' \
         || compgen -G '/usr/lib/*/libsdrplay_api.so*'; } >/dev/null
}

by_hand() {
  echo "SDRplay's own program, the API service, has to be there first. It has a licence"
  echo "that you read and accept yourself, so no script of sdr-box installs it:"
  echo "  1. Get \"API for Linux\", version 3.15 or later, from https://www.sdrplay.com/api/"
  echo "  2. Run the downloaded file with sudo and read what it asks."
  echo "  3. Plug the receiver in again, then: sudo sdrbox extras install sdrplay"
}

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  have_api || by_hand
  echo "apt-get install soapysdr-tools ${BUILD_DEPS[*]}"
  echo "SoapySDRPlay3 $VERSION ($COMMIT) -> /usr/local/lib/SoapySDR"
  exit 0
fi
if ! have_api; then
  by_hand >&2
  die "The SDRplay API is not installed; nothing was changed"
fi
need_root

built() { compgen -G "/usr/local/lib/SoapySDR/modules*/libsdrPlaySupport.so" || true; }

info "SDRplay driver for SoapySDR"
if [[ -n "$(built)" && -f "$STAMP" && $(cat "$STAMP") == "$COMMIT" ]]; then
  ok "SoapySDRPlay3 $VERSION is already installed"
else
  apt-get update -qq
  install_each soapysdr-tools "${BUILD_DEPS[@]}"
  fetch SoapySDRPlay3 "$URL" "soapy-sdrplay3-$VERSION" "$COMMIT"
  cmake_install SoapySDRPlay3
  keep_libs "$(built)"
  install -D -m 0644 /dev/stdin "$STAMP" <<<"$COMMIT"
fi
# The driver has to load, not only to be there.
SoapySDRUtil --info 2>/dev/null | grep 'Available factories' | grep sdrplay >/dev/null \
  || die "SoapySDR does not load the sdrplay driver (see: SoapySDRUtil --info)"
ok "SoapySDR has the driver sdrplay: docs/sdrplay.md"
