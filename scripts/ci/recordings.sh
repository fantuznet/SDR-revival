#!/usr/bin/env bash
# CI check of two decoders against published recordings of real signals:
# weather balloons (sdrdsp.sonde) and the name an FM station sends (sdrdsp.rds).
# The recordings come from the projects rs1729/RS, bazjo/RS41_Decoding (with
# the frames another decoder read from it) and windytan/redsea. Data only:
# none of those projects' programs is built or run.
# Needs curl and flac. Usage: scripts/ci/recordings.sh PYTHON (with numpy and pytest)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

python=${1:-python3}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() { # address, sha256
  local out
  out="$tmp/$(basename "$1")"
  curl -fsSL --retry 5 --retry-all-errors --max-time 120 -o "$out" "$1"
  echo "$2  $out" | sha256sum --check --quiet
}

rs=https://raw.githubusercontent.com/rs1729/RS/a69621005be4ffc174ca7ae172c9183661097f2a/rs41/wav
fetch $rs/rs41pre_20150802.wav 151e485aed9ca90ebfd84856490219c8e407fefc32e66827b07b7744e95f530a
fetch $rs/20140717_402MHz.wav 7ee80d9a08e74a5e27025f9c4c70ed4e4021c81e83644c9767d1fae906cfb685
sgm=https://raw.githubusercontent.com/bazjo/RS41_Decoding/702553b114b13370afb4a7d86119b03fb94273b1/RS41-SGM/example_raw_data
fetch $sgm/RS41-SGM_N5140102.wav 6b4367840fc1400afe4cb4e79457f6da6b4c3d596d4f3aed531148918c536fb4
fetch $sgm/RS41-SGM_N5140102_Zilog.txt 7034706d85bfefeb9ed03524b8bbfc43f7e7c2d278f9abca6b7131cfbe1e967c
redsea=https://media.githubusercontent.com/media/windytan/redsea/b16943e17f6b954c87a70a35307691fc1bf5b735/test/resources
fetch $redsea/mpx-testfile-yksi.flac c92b9c72f132e37cbe253a19a6ae17c52f17f5318672c391ce7f3b9657320eb1
flac -s -d -o "$tmp/yle-yksi.wav" "$tmp/mpx-testfile-yksi.flac"

out=$(SDR_SAMPLES="$tmp" "$python" -m pytest -q -p no:cacheprovider tests/test_sonde.py tests/test_rds.py -k published -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean the recordings were not found: only a pass counts.
grep -q "4 passed" <<<"$out" && ! grep -q "skipped" <<<"$out"
