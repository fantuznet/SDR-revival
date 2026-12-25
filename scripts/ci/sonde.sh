#!/usr/bin/env bash
# CI check for the weather balloon decoder (docs/inventions.md#radiosonde)
# against published recordings of real balloons: two from the rs1729/RS
# project, and one from bazjo/RS41_Decoding with the frames another decoder
# read from it. Data only: none of those projects' programs is built or run.
# Usage: scripts/ci/sonde.sh PYTHON (one with numpy and pytest)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

python=${1:-python3}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() { # repository, commit, path, sha256
  local out
  out="$tmp/$(basename "$3")"
  curl -fsSL --retry 5 --retry-all-errors --max-time 120 \
    -o "$out" "https://raw.githubusercontent.com/$1/$2/$3"
  echo "$4  $out" | sha256sum --check --quiet
}

rs=a69621005be4ffc174ca7ae172c9183661097f2a
fetch rs1729/RS $rs rs41/wav/rs41pre_20150802.wav \
  151e485aed9ca90ebfd84856490219c8e407fefc32e66827b07b7744e95f530a
fetch rs1729/RS $rs rs41/wav/20140717_402MHz.wav \
  7ee80d9a08e74a5e27025f9c4c70ed4e4021c81e83644c9767d1fae906cfb685
bazjo=702553b114b13370afb4a7d86119b03fb94273b1
fetch bazjo/RS41_Decoding $bazjo RS41-SGM/example_raw_data/RS41-SGM_N5140102.wav \
  6b4367840fc1400afe4cb4e79457f6da6b4c3d596d4f3aed531148918c536fb4
fetch bazjo/RS41_Decoding $bazjo RS41-SGM/example_raw_data/RS41-SGM_N5140102_Zilog.txt \
  7034706d85bfefeb9ed03524b8bbfc43f7e7c2d278f9abca6b7131cfbe1e967c

out=$(SONDE_SAMPLES="$tmp" "$python" -m pytest -q -p no:cacheprovider tests/test_sonde.py -k published -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean the recordings were not found: only a pass counts.
grep -q "3 passed" <<<"$out" && ! grep -q "skipped" <<<"$out"
