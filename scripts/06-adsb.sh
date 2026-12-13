#!/usr/bin/env bash
# ADS-B on its own RTL stick: builds readsb from source at a pinned release
# (the same version on Debian and Ubuntu, no distro package relied on) and
# starts the aircraft map (tar1090 container).
# sdrbox runs readsb as the `adsb` station; this script only installs it.
# Run after 04-workstation.sh. Safe to re-run. Details: docs/adsb.md.
#
# Usage: sudo ./06-adsb.sh [--no-map] [--dry-run]
#   --no-map    build readsb only, do not start the tar1090 container
#   --dry-run   print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
REPO="$(cd .. && pwd)"

# Pinned: tag and the commit it must point at (checked after the clone).
READSB_URL="https://github.com/wiedehopf/readsb"
READSB_TAG="v3.16.22"
READSB_COMMIT="a56e7979b9adbecff1a28954da7618c639ead2ac"
READSB_DEPS=(git build-essential pkg-config libusb-1.0-0-dev librtlsdr-dev
             libncurses-dev zlib1g-dev libzstd-dev)
SRC=/opt/sdr-box/src/readsb
STATIONS="${SDRBOX_STATIONS:-/etc/sdrbox/stations.yaml}"

map=1; dry=0
for a in "$@"; do
  case "$a" in
    --no-map) map=0 ;;
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  echo "apt-get install ${READSB_DEPS[*]}"
  echo "git clone $READSB_URL $SRC; check out $READSB_TAG ($READSB_COMMIT)"
  echo "make RTLSDR=yes; install readsb to /usr/local/bin/readsb"
  [[ $map == 1 ]] && echo "sdrbox --config $STATIONS adsb env --write $REPO/adsb/.env; docker compose up -d (in $REPO/adsb)"
  exit 0
fi
need_root

info "readsb $READSB_TAG"
have readsb && current=$(readsb --version 2>&1 || true) || current=""
if [[ $current == *"version: ${READSB_TAG#v} "* ]]; then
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
  make -C "$SRC" -s -j"$(nproc)" RTLSDR=yes OPTIMIZE="-O2"
  install -m 0755 "$SRC/readsb" /usr/local/bin/readsb
  ok "$(/usr/local/bin/readsb --version 2>&1 | head -n1)"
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
