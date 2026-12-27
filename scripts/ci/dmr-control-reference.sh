#!/usr/bin/env bash
# CI check for the DMR monitor (docs/dmr.md) against a second independent
# decoder: dsd-fme, built from a pinned commit, must read what a Tier III
# control channel says in sdrdsp's made-up signal: the channels handed out and
# how often, the channel plan, the site and its neighbours
# (tests/test_dmr_networks.py, -k dsd_fme). DSDcc (dmr-reference.sh) does not
# print those.
# dsd-fme is built without its voice codec: the header written below stands in
# for mbelib and does nothing, so no speech can be decoded. It reads a
# made-up file; nothing is received and nothing is decrypted.
# Run as root in a debian:trixie or ubuntu:26.04 container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
# shellcheck source=scripts/lib.sh
source scripts/lib.sh

DSD_FME_URL="https://github.com/lwvmobile/dsd-fme"
DSD_FME_COMMIT="45fd696ef3b888fb9dcc707152f520317abbf125"  # 2026-12-24

if [[ $(id -u) == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ca-certificates git build-essential cmake libsndfile1-dev libncurses-dev libpulse-dev \
    python3 python3-numpy python3-pytest python3-hypothesis >/dev/null
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git init -q "$tmp/src"
git_download "Fetching dsd-fme" -C "$tmp/src" fetch -q --depth 1 "$DSD_FME_URL" "$DSD_FME_COMMIT"
git -C "$tmp/src" checkout -q FETCH_HEAD

mkdir "$tmp/no-codec"
{
  echo '#pragma once'
  echo 'typedef struct { int none; } mbe_parms;'
  echo '#define mbe_printVersion(text) ((void)((text)[0] = 0))'
  for name in initMbeParms floattoshort convertImbe7100to7200 \
    demodulateAmbe3600x2450Data demodulateImbe7100x4400Data demodulateImbe7200x4400Data \
    processAmbe2400Dataf processAmbe2450Dataf processAmbe3600x2400Framef \
    processAmbe3600x2450Framef processImbe4400Dataf processImbe7200x4400Framef; do
    echo "#define mbe_$name(...) ((void)0)"
  done
  for name in eccAmbe3600x2450C0 eccAmbe3600x2450Data eccImbe7100x4400C0 \
    eccImbe7100x4400Data eccImbe7200x4400C0 eccImbe7200x4400Data; do
    echo "#define mbe_$name(...) 0"
  done
} >"$tmp/no-codec/mbelib.h"

# -lm only fills the place of the codec library that the build asks for.
if ! {
  cmake -S "$tmp/src" -B "$tmp/build" -DCMAKE_BUILD_TYPE=Release \
    -DMBE_INCLUDE_DIR="$tmp/no-codec" -DMBE_LIBRARY:STRING=-lm &&
    cmake --build "$tmp/build" -j"$(nproc)" --target dsd-fme
} >"$tmp/build.log" 2>&1; then
  tail -n 60 "$tmp/build.log"
  exit 1
fi
export DSD_FME="$tmp/build/dsd-fme"

out=$(python3 -m pytest -q -p no:cacheprovider tests/test_dmr_networks.py -k dsd_fme -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean dsd-fme was not found: only a pass counts.
grep -q "1 passed" <<<"$out"
