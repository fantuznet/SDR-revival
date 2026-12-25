#!/usr/bin/env bash
# CI check of two decoders against published recordings of real signals:
# weather balloons (sdrdsp.sonde) and the name an FM station sends (sdrdsp.rds).
# The recordings come from the projects rs1729/RS, bazjo/RS41_Decoding (with
# the frames another decoder read from it), radiosonde_auto_rx (as published by
# airframesio/xng), SondeFox/libsonde (humidity readings) and windytan/redsea.
# Data only: none of those projects' programs is built or run.
# Needs curl and flac. Usage: scripts/ci/recordings.sh PYTHON (with numpy and pytest)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

python=${1:-python3}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() { # address, sha256, bytes to take from the start (default all)
  local out
  out="$tmp/$(basename "$1")"
  curl -fsSL --retry 5 --retry-all-errors --max-time 120 ${3:+-r "0-$(($3 - 1))"} -o "$out" "$1"
  echo "$2  $out" | sha256sum --check --quiet
}

rs=https://raw.githubusercontent.com/rs1729/RS/a69621005be4ffc174ca7ae172c9183661097f2a
fetch $rs/iq/dfmIQ.wav 98aa8e59c8cdd6ef891f1f0db121a98148bf4b461e3d02efccf1b87b140a5e8d
rs=$rs/rs41/wav
fetch $rs/rs41pre_20150802.wav 151e485aed9ca90ebfd84856490219c8e407fefc32e66827b07b7744e95f530a
fetch $rs/20140717_402MHz.wav 7ee80d9a08e74a5e27025f9c4c70ed4e4021c81e83644c9767d1fae906cfb685
sgm=https://raw.githubusercontent.com/bazjo/RS41_Decoding/702553b114b13370afb4a7d86119b03fb94273b1/RS41-SGM/example_raw_data
fetch $sgm/RS41-SGM_N5140102.wav 6b4367840fc1400afe4cb4e79457f6da6b4c3d596d4f3aed531148918c536fb4
fetch $sgm/RS41-SGM_N5140102_Zilog.txt 7034706d85bfefeb9ed03524b8bbfc43f7e7c2d278f9abca6b7131cfbe1e967c
# The first 12 s of the M10 and the M20, and 20 s of the DFM-09, of two minutes each.
xng=https://github.com/airframesio/xng/releases/download/bench-fixtures-v1
fetch $xng/sonde_m10_96k.cf32 42acbbfac46ccdc4f0f3f737d1eee8d19d397ae8ecc09ad503bd3435187e9d7e 9216000
fetch $xng/sonde_m20_96k.cf32 dcbfceee626b7a924e5a44bb24a8b9bdfeacb1e8c3fbbdb629436f49262c81f0 9216000
fetch $xng/sonde_dfm09_96k.cf32 75d5f51b1f40aa46ceed2d51a6f7d012fbbec59ff12e1454bfaf5550b3492ef6 15360000
fox=https://raw.githubusercontent.com/SondeFox/libsonde/a5e34730350b2eda0521adabbf12e2e514b83289/testdata/rs41_humidity
fetch $fox/flight_vectors.csv d58773da522ed8f80527b495bdf9b26f562353a74ee9aea485cfa67e36d8af3f
fetch $fox/cal_blob_Y1333978.bin 9d6a6c6803fe9caef9089393d4e4d447bba5b42b2f231a9f2477c0ecacef7f7f
fetch $fox/cal_blob_Y1342009.bin 788a82801fc64a9dffd6bfde0058987ab8d530ad700ebc359293452aa84f616c
redsea=https://media.githubusercontent.com/media/windytan/redsea/b16943e17f6b954c87a70a35307691fc1bf5b735/test/resources
fetch $redsea/mpx-testfile-yksi.flac c92b9c72f132e37cbe253a19a6ae17c52f17f5318672c391ce7f3b9657320eb1
flac -s -d -o "$tmp/yle-yksi.wav" "$tmp/mpx-testfile-yksi.flac"

out=$(SDR_SAMPLES="$tmp" "$python" -m pytest -q -p no:cacheprovider tests/test_sonde.py tests/test_sonde_makes.py tests/test_rds.py -k published -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean the recordings were not found: only a pass counts.
grep -q "10 passed" <<<"$out" && ! grep -q "skipped" <<<"$out"
