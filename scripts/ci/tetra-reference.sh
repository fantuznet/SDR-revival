#!/usr/bin/env bash
# CI check for the TETRA monitor (docs/tetra.md) against an independent
# decoder: osmo-tetra's tetra-rx, built from a pinned commit, must read the
# network identity, SYSINFO frequencies, service bits, encryption modes,
# neighbour cells and the carriers handed out from the bit stream sdrdsp's
# generator writes (tests/test_tetra.py, test_osmo_tetra_reads_our_signal).
# Only tetra-rx is built and run on a synthetic file; nothing is received and
# nothing is decrypted.
# Run as root in a debian:trixie or ubuntu:26.04 container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

OSMO_TETRA_URL="https://github.com/osmocom/osmo-tetra"
OSMO_TETRA_COMMIT="e0f1dc95be43e7531f029a636d76e7e6eabca4fc"  # 2026-12-13

if [[ $(id -u) == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ca-certificates git build-essential pkg-config libosmocore-dev libtalloc-dev \
    python3 python3-numpy python3-pytest python3-hypothesis >/dev/null
fi

src=$(mktemp -d)
trap 'rm -rf "$src"' EXIT
git init -q "$src"
git -C "$src" fetch -q --depth 1 "$OSMO_TETRA_URL" "$OSMO_TETRA_COMMIT"
git -C "$src" checkout -q FETCH_HEAD
make -s -C "$src/src" -j"$(nproc)" tetra-rx
export TETRA_RX="$src/src/tetra-rx"

out=$(python3 -m pytest -q -p no:cacheprovider tests/test_tetra.py -k osmo_tetra -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean tetra-rx was not found: only a pass counts.
grep -q "1 passed" <<<"$out"
