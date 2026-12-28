#!/usr/bin/env bash
# ADS-B on its own RTL stick (or an Airspy, a HackRF or a bladeRF): builds readsb from source at a pinned release
# (the same version on Debian and Ubuntu, no distro package relied on) and
# starts the aircraft map (tar1090 container).
# sdrbox runs readsb as the `adsb` station; this script only installs it.
# Run after 04-workstation.sh. Safe to re-run. Details: docs/adsb.md.
#
# With an Airspy as the ADS-B radio it also installs airspy_adsb (Airspy's
# free, closed-source decoder; sdrbox pipes it into readsb).
#
# With a bladeRF it builds Nuand's bladeRF_adsb (pinned commit) and puts the
# verified ADS-B FPGA image in /var/lib/sdrbox/bladerf-adsb: the FPGA decodes,
# bladeRF_adsb feeds readsb (docs/adsb.md, "bladeRF").
#
# Usage: sudo ./06-adsb.sh [--no-map] [--airspy|--no-airspy] [--bladerf|--no-bladerf] [--dry-run]
#   --no-map      build readsb only, do not start the tar1090 container
#   --airspy      install airspy_adsb even if no Airspy is plugged in
#   --no-airspy   never install airspy_adsb (default: when an Airspy is plugged in)
#   --bladerf     install bladeRF_adsb and its FPGA image even if no bladeRF is plugged in
#   --no-bladerf  never (default: when a bladeRF is plugged in)
#   --dry-run     print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
REPO="$(cd .. && pwd)"

# Pinned in sdrbox/src/sdrbox/decoder-pins.txt: tag and the commit it must point
# at (checked after the clone).
READSB_URL="https://github.com/wiedehopf/readsb"
READSB_TAG="$(decoder_pin readsb version)"
READSB_COMMIT="$(decoder_pin readsb commit)"
READSB_DEPS=(git build-essential pkg-config libusb-1.0-0-dev librtlsdr-dev libhackrf-dev
             libncurses-dev zlib1g-dev libzstd-dev)
# RTL-SDR and HackRF drivers built in (an Airspy goes through airspy_adsb).
READSB_MAKE=(RTLSDR=yes HACKRF=yes)
SRC=/opt/sdr-box/src/readsb
# airspy_adsb binaries for glibc >= 2.36, from wiedehopf/airspy-conf at a
# fixed commit, each checked by sha256.
AIRSPY_REPO="https://github.com/wiedehopf/airspy-conf"
AIRSPY_COMMIT="7f07ea95311cceb7eb37cbaf965b65faae5551bd"
AIRSPY_URL="https://raw.githubusercontent.com/wiedehopf/airspy-conf/$AIRSPY_COMMIT/bookworm"
declare -A AIRSPY_SHA
while IFS='=' read -r arch sum; do AIRSPY_SHA[$arch]=$sum; done < <(decoder_pin airspy_adsb commit | tr ',' '\n')
STATIONS="${SDRBOX_STATIONS:-/etc/sdrbox/stations.yaml}"
# Nuand's bladeRF_adsb (host side of the ADS-B FPGA), pinned commit.
BLADERF_ADSB_URL="https://github.com/Nuand/bladeRF-adsb"
BLADERF_ADSB_COMMIT="$(decoder_pin bladeRF_adsb commit)"
BLADERF_ADSB_SRC=/opt/sdr-box/src/bladeRF-adsb
BLADERF_ADSB_DIR=/var/lib/sdrbox/bladerf-adsb
STAMP=/usr/local/share/sdr-box   # what is installed, for decoderpins.py

map=1; dry=0; airspy=auto; blade=auto
for a in "$@"; do
  case "$a" in
    --no-map) map=0 ;;
    --airspy) airspy=1 ;;
    --no-airspy) airspy=0 ;;
    --bladerf) blade=1 ;;
    --no-bladerf) blade=0 ;;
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
  echo "bladeRF_adsb: $blade (auto = when a bladeRF is plugged in): $BLADERF_ADSB_URL @ $BLADERF_ADSB_COMMIT -> /usr/local/bin/bladeRF_adsb;"
  echo "  sdrbox firmware fetch bladerf-adsb --dest $BLADERF_ADSB_DIR"
  [[ $map == 1 ]] && echo "sdrbox --config $STATIONS adsb env --write $REPO/adsb/.env; docker compose up -d (in $REPO/adsb)"
  exit 0
fi
need_root

info "readsb $READSB_TAG"
have readsb && current=$(readsb --version 2>&1 || true) || current=""
# Rebuild a readsb from before HackRF support was added (same version).
if [[ $current == *"version: ${READSB_TAG#v} "* ]] && readsb --help 2>&1 | grep -- '--hackrf-vgagain' >/dev/null; then
  ok "readsb ${READSB_TAG#v} is already installed"
else
  apt-get update -qq
  install_each "${READSB_DEPS[@]}"
  install -d -m 2775 -g plugdev /opt/sdr-box/src
  [[ -d "$SRC/.git" ]] || git_download "Cloning readsb" clone -q "$READSB_URL" "$SRC"
  git_download "Fetching readsb tags" -C "$SRC" fetch -q --tags origin
  git -C "$SRC" checkout -q "$READSB_TAG"
  got=$(git -C "$SRC" rev-parse HEAD)
  [[ $got == "$READSB_COMMIT" ]] || die "readsb $READSB_TAG is $got, expected $READSB_COMMIT; not building"
  make -C "$SRC" -s clean >/dev/null 2>&1 || true
  make -C "$SRC" -s -j"$(nproc)" "${READSB_MAKE[@]}" OPTIMIZE="-O2"
  install -m 0755 "$SRC/readsb" /usr/local/bin/readsb
  install -D -m 0644 /dev/stdin "$STAMP/readsb.version" <<<"$READSB_COMMIT"
  ok "$(/usr/local/bin/readsb --version 2>&1 | head -n1)"
fi

# The build for this CPU: arm64, or x86_64 (nehalem when SSE4.2 and POPCNT exist).
# SDRBOX_AIRSPY_ARCH picks one (the images take x86_64, which runs on any PC).
airspy_arch() {
  if [[ -n ${SDRBOX_AIRSPY_ARCH:-} ]]; then
    [[ -n ${AIRSPY_SHA[$SDRBOX_AIRSPY_ARCH]:-} ]] || return 1
    echo "$SDRBOX_AIRSPY_ARCH"; return 0
  fi
  case "$(uname -m)" in
    aarch64|arm64) echo arm64 ;;
    x86_64) if grep -qw sse4_2 /proc/cpuinfo && grep -qw popcnt /proc/cpuinfo; then echo nehalem; else echo x86_64; fi ;;
    *) return 1 ;;
  esac
}
if [[ $airspy == auto ]]; then
  # Airspy R2 / Mini: USB 1d50:60a1.
  if lsusb 2>/dev/null | grep -i '1d50:60a1' >/dev/null; then airspy=1; else airspy=0; fi
fi
if [[ $airspy == 1 ]]; then
  # FILE TARGET: from GitHub's file server, or from the repository itself when that
  # server cannot be reached. The caller checks the sha256 either way.
  airspy_fetch() {
    curl -fsSL --retry 5 --retry-all-errors -o "$2" "$AIRSPY_URL/$1" && return 0
    have git || return 1
    git init -q "$2.git" \
      && git_download "Fetching airspy-conf" -C "$2.git" fetch -q --depth 1 "$AIRSPY_REPO" "$AIRSPY_COMMIT" \
      && git -C "$2.git" show "FETCH_HEAD:bookworm/$1" >"$2"
  }
  info "airspy_adsb (ADS-B on an Airspy)"
  if ! arch=$(airspy_arch); then
    warn "No airspy_adsb build for $(uname -m); use an RTL-SDR for ADS-B"
  elif have airspy_adsb && [[ -f $STAMP/airspy_adsb.sha256 ]] \
       && [[ $(cat "$STAMP/airspy_adsb.sha256") == "${AIRSPY_SHA[$arch]}" ]]; then
    ok "airspy_adsb already installed ($arch)"
  else
    have curl || { apt-get update -qq; install_each curl ca-certificates; }
    tmp=$(mktemp -d)
    if airspy_fetch "airspy_adsb-linux-$arch.tgz" "$tmp/a.tgz"; then
      echo "${AIRSPY_SHA[$arch]}  $tmp/a.tgz" | sha256sum -c --quiet || die "airspy_adsb download does not match its checksum; not installing"
      tar xzf "$tmp/a.tgz" -C "$tmp" airspy_adsb
      install -m 0755 "$tmp/airspy_adsb" /usr/local/bin/airspy_adsb
      install -D -m 0644 /dev/stdin "$STAMP/airspy_adsb.sha256" <<<"${AIRSPY_SHA[$arch]}"
      ok "airspy_adsb installed ($arch); a station with decoder: readsb on the Airspy uses it"
    else
      warn "airspy_adsb could not be downloaded. Later: sudo scripts/06-adsb.sh --airspy"
    fi
    rm -rf "$tmp"
  fi
fi

if [[ $blade == auto ]]; then
  # bladeRF 1, bladeRF 1 with old FX3 firmware, bladeRF 2.0 micro.
  if lsusb 2>/dev/null | grep -iE '2cf0:5246|1d50:6066|2cf0:5250' >/dev/null; then blade=1; else blade=0; fi
fi
if [[ $blade == 1 ]]; then
  info "bladeRF_adsb (ADS-B decoded in the bladeRF's FPGA)"
  apt-get update -qq
  install_each git build-essential pkg-config libbladerf-dev
  install -d -m 2775 -g plugdev /opt/sdr-box/src
  [[ -d "$BLADERF_ADSB_SRC/.git" ]] || git_download "Cloning bladeRF-adsb" clone -q "$BLADERF_ADSB_URL" "$BLADERF_ADSB_SRC"
  git_download "Fetching bladeRF-adsb" -C "$BLADERF_ADSB_SRC" fetch -q origin
  git -C "$BLADERF_ADSB_SRC" checkout -q "$BLADERF_ADSB_COMMIT"
  got=$(git -C "$BLADERF_ADSB_SRC" rev-parse HEAD)
  [[ $got == "$BLADERF_ADSB_COMMIT" ]] || die "bladeRF-adsb is at $got, expected $BLADERF_ADSB_COMMIT; not building"
  make -C "$BLADERF_ADSB_SRC/bladeRF_adsb" -s clean >/dev/null 2>&1 || true
  make -C "$BLADERF_ADSB_SRC/bladeRF_adsb" -s
  install -m 0755 "$BLADERF_ADSB_SRC/bladeRF_adsb/bladeRF_adsb" /usr/local/bin/bladeRF_adsb
  install -D -m 0644 /dev/stdin "$STAMP/bladeRF_adsb.version" <<<"$BLADERF_ADSB_COMMIT"
  install -d -m 2775 -g plugdev "$BLADERF_ADSB_DIR"
  if have sdrbox; then
    # The FPGA image for the plugged-in board, or for each size in
    # SDRBOX_BLADERF_SIZE (space-separated, e.g. "x40 x115" for the images).
    read -r -a sizes <<<"${SDRBOX_BLADERF_SIZE:-}"
    [[ ${#sizes[@]} -gt 0 ]] || sizes=("")
    for sz in "${sizes[@]}"; do
      size=()
      [[ -n $sz ]] && size=(--size "$sz")
      sdrbox firmware fetch bladerf-adsb "${size[@]}" --dest "$BLADERF_ADSB_DIR" \
        || warn "Fetch the FPGA image later: sudo sdrbox firmware fetch bladerf-adsb --size ${sz:-x115} --dest $BLADERF_ADSB_DIR"
    done
  else
    warn "sdrbox is not installed: fetch the FPGA image with sdrbox firmware fetch bladerf-adsb --dest $BLADERF_ADSB_DIR"
  fi
  ok "bladeRF_adsb installed; a station with decoder: readsb on the bladeRF uses it"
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
