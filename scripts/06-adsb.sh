#!/usr/bin/env bash
# ADS-B on its own RTL stick (or an Airspy or a HackRF): builds readsb from source at a pinned release
# (the same version on Debian and Ubuntu, no distro package relied on) and
# starts the aircraft map (tar1090 container).
# sdrbox runs readsb as the `adsb` station; this script only installs it.
# Run after 04-workstation.sh. Safe to re-run. Details: docs/adsb.md.
#
# With an Airspy as the ADS-B radio it also installs airspy_adsb (Airspy's
# free, closed-source decoder; sdrbox pipes it into readsb).
#
# Usage: sudo ./06-adsb.sh [--no-map] [--airspy|--no-airspy] [--dry-run]
#   --no-map      build readsb only, do not start the tar1090 container
#   --airspy      install airspy_adsb even if no Airspy is plugged in
#   --no-airspy   never install airspy_adsb (default: when an Airspy is plugged in)
#   --dry-run     print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
REPO="$(cd .. && pwd)"

# Pinned: tag and the commit it must point at (checked after the clone).
READSB_URL="https://github.com/wiedehopf/readsb"
READSB_TAG="v3.16.22"
READSB_COMMIT="a56e7979b9adbecff1a28954da7618c639ead2ac"
READSB_DEPS=(git build-essential pkg-config libusb-1.0-0-dev librtlsdr-dev libhackrf-dev
             libncurses-dev zlib1g-dev libzstd-dev)
# RTL-SDR and HackRF drivers built in (an Airspy goes through airspy_adsb).
READSB_MAKE=(RTLSDR=yes HACKRF=yes)
SRC=/opt/sdr-box/src/readsb
# airspy_adsb binaries for glibc >= 2.36, from wiedehopf/airspy-conf at a
# fixed commit, each checked by sha256.
AIRSPY_URL="https://raw.githubusercontent.com/wiedehopf/airspy-conf/7f07ea95311cceb7eb37cbaf965b65faae5551bd/bookworm"
declare -A AIRSPY_SHA=(
  [x86_64]=ba47cd9e666fec5821eb7e59d9fb5515b03ee8d480da0e4cd381e7363f6c42f9
  [nehalem]=1176921304d8a338b3d0a83d6e9375397b25dcd9ed904aaa572993b1400b1431
  [arm64]=97314755c8e34157184e4ce939b776b5349217c5a91bf3b7874e0e87083a3192
)
STATIONS="${SDRBOX_STATIONS:-/etc/sdrbox/stations.yaml}"

map=1; dry=0; airspy=auto
for a in "$@"; do
  case "$a" in
    --no-map) map=0 ;;
    --airspy) airspy=1 ;;
    --no-airspy) airspy=0 ;;
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  echo "apt-get install ${READSB_DEPS[*]}"
  echo "git clone $READSB_URL $SRC; check out $READSB_TAG ($READSB_COMMIT)"
  echo "make ${READSB_MAKE[*]}; install readsb to /usr/local/bin/readsb"
  echo "airspy_adsb: $airspy (auto = when an Airspy is plugged in) -> /usr/local/bin/airspy_adsb"
  [[ $map == 1 ]] && echo "sdrbox --config $STATIONS adsb env --write $REPO/adsb/.env; docker compose up -d (in $REPO/adsb)"
  exit 0
fi
need_root

info "readsb $READSB_TAG"
have readsb && current=$(readsb --version 2>&1 || true) || current=""
# Rebuild a readsb from before HackRF support was added (same version).
if [[ $current == *"version: ${READSB_TAG#v} "* ]] && readsb --help 2>&1 | grep -q -- '--hackrf-vgagain'; then
  ok "readsb ${READSB_TAG#v} is already installed"
else
  apt-get update -qq
  install_each "${READSB_DEPS[@]}"
  install -d -m 2775 -g plugdev /opt/sdr-box/src
  [[ -d "$SRC/.git" ]] || git clone -q "$READSB_URL" "$SRC"
  git -C "$SRC" fetch -q --tags origin
  git -C "$SRC" checkout -q "$READSB_TAG"
  got=$(git -C "$SRC" rev-parse HEAD)
  [[ $got == "$READSB_COMMIT" ]] || die "readsb $READSB_TAG is $got, expected $READSB_COMMIT; not building"
  make -C "$SRC" -s clean >/dev/null 2>&1 || true
  make -C "$SRC" -s -j"$(nproc)" "${READSB_MAKE[@]}" OPTIMIZE="-O2"
  install -m 0755 "$SRC/readsb" /usr/local/bin/readsb
  ok "$(/usr/local/bin/readsb --version 2>&1 | head -n1)"
fi

# The build for this CPU: arm64, or x86_64 (nehalem when SSE4.2 and POPCNT exist).
airspy_arch() {
  case "$(uname -m)" in
    aarch64|arm64) echo arm64 ;;
    x86_64) if grep -qw sse4_2 /proc/cpuinfo && grep -qw popcnt /proc/cpuinfo; then echo nehalem; else echo x86_64; fi ;;
    *) return 1 ;;
  esac
}
if [[ $airspy == auto ]]; then
  # Airspy R2 / Mini: USB 1d50:60a1.
  if lsusb 2>/dev/null | grep -qi '1d50:60a1'; then airspy=1; else airspy=0; fi
fi
if [[ $airspy == 1 ]]; then
  info "airspy_adsb (ADS-B on an Airspy)"
  if ! arch=$(airspy_arch); then
    warn "No airspy_adsb build for $(uname -m); use an RTL-SDR for ADS-B"
  elif have airspy_adsb && [[ -f /usr/local/share/sdr-box/airspy_adsb.sha256 ]] \
       && [[ $(cat /usr/local/share/sdr-box/airspy_adsb.sha256) == "${AIRSPY_SHA[$arch]}" ]]; then
    ok "airspy_adsb already installed ($arch)"
  else
    have curl || { apt-get update -qq; install_each curl ca-certificates; }
    tmp=$(mktemp -d)
    curl -fsSL -o "$tmp/a.tgz" "$AIRSPY_URL/airspy_adsb-linux-$arch.tgz"
    echo "${AIRSPY_SHA[$arch]}  $tmp/a.tgz" | sha256sum -c --quiet || die "airspy_adsb download does not match its checksum; not installing"
    tar xzf "$tmp/a.tgz" -C "$tmp" airspy_adsb
    install -m 0755 "$tmp/airspy_adsb" /usr/local/bin/airspy_adsb
    install -D -m 0644 /dev/stdin /usr/local/share/sdr-box/airspy_adsb.sha256 <<<"${AIRSPY_SHA[$arch]}"
    rm -rf "$tmp"
    ok "airspy_adsb installed ($arch); a station with decoder: readsb on the Airspy uses it"
  fi
fi

[[ $map == 1 ]] || { ok "Map skipped (--no-map)"; exit 0; }

info "Aircraft map (tar1090)"
have docker || die "Docker is missing: run 01-install.sh first (it installs Docker for OpenWebRX+)"
if have sdrbox && [[ -f $STATIONS ]]; then
  sdrbox --config "$STATIONS" adsb env --write "$REPO/adsb/.env" || warn "Fix the warnings above, then run: sdrbox adsb env --write $REPO/adsb/.env"
elif [[ ! -f "$REPO/adsb/.env" ]]; then
  install -m 0640 "$REPO/adsb/.env.example" "$REPO/adsb/.env"
  warn "No stations file yet: edit LAT and LONG in $REPO/adsb/.env"
fi
(cd "$REPO/adsb" && docker compose up -d)
ok "Map on http://$(hostname -I 2>/dev/null | awk '{print $1}'):8078 once the adsb station runs (dashboard, or autostart)"
