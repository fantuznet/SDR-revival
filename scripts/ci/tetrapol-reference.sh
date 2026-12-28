#!/usr/bin/env bash
# CI check for the TETRAPOL monitor (docs/tetrapol.md) against an independent
# decoder: tetrapol_dump of TETRAPOL-kit, built from a pinned commit, must read
# what sdrdsp's made-up control channel says: the cell, its neighbours, and the
# channels handed out (tests/test_tetrapol.py, -k tetrapol_kit).
# It reads a made-up file; nothing is received and nothing is decrypted.
# Compiled by hand: the project's own build also wants a library for its tests.
# Run as root in a debian:trixie or ubuntu:26.04 container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
# shellcheck source=scripts/lib.sh
source scripts/lib.sh

KIT_URL="https://github.com/TenGbps/tetrapol-kit"
KIT_COMMIT="8378fec8d0e8555c8604714e78f177e2e728db99"  # 2021-07-19

if [[ $(id -u) == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ca-certificates git gcc libc6-dev pkg-config libglib2.0-dev libjson-c-dev \
    python3 python3-numpy python3-pytest python3-hypothesis >/dev/null
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git init -q "$tmp/src"
git_download "Fetching tetrapol-kit" -C "$tmp/src" fetch -q --depth 1 "$KIT_URL" "$KIT_COMMIT"
git -C "$tmp/src" checkout -q FETCH_HEAD

mapfile -t sources < <(find "$tmp/src/lib" -maxdepth 1 -name '*.c' ! -name 'test_*')
read -ra libs < <(pkg-config --cflags --libs glib-2.0 json-c)
gcc -std=c11 -D_XOPEN_SOURCE -O1 -w -I "$tmp/src/lib" "$tmp/src/apps/tetrapol_dump.c" \
  "${sources[@]}" "${libs[@]}" -lm -o "$tmp/tetrapol_dump"
export TETRAPOL_DUMP="$tmp/tetrapol_dump"

out=$(python3 -m pytest -q -p no:cacheprovider tests/test_tetrapol.py -k tetrapol_kit -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean tetrapol_dump was not found: only a pass counts.
grep -q "2 passed" <<<"$out"
