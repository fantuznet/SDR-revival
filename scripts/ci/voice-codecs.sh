#!/usr/bin/env bash
# CI check for the sound of recorded DMR calls (docs/clear-traffic.md):
#   scripts/13-voice-codecs.sh builds the voice decoder, says that it is there
#   when it runs again, refuses without a yes, and removes it;
#   the tests that need a decoder run with it (tests/test_calls.py);
#   dsd-fme, built from a pinned commit with the same decoder, must read the
#   same speech frames as sdrdsp, from a made-up signal and from the off-air
#   sample in DSDcc's source package, and the same made-up text messages
#   (tests/test_calls_texts.py).
# Of the sample only counts are printed. No sound of it is kept.
# Run as root in a debian:trixie or ubuntu:26.04 container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
# shellcheck source=scripts/lib.sh
source scripts/lib.sh

DSD_FME_URL="https://github.com/lwvmobile/dsd-fme"
DSD_FME_COMMIT="45fd696ef3b888fb9dcc707152f520317abbf125"  # as in dmr-control-reference.sh
SAMPLE_SHA256=92c82c2fd682ece25bbba536cd1f02f703058c6b73ccd8c36cab48a2f89af3c9
CODECS=/usr/local/lib/sdr-box-codecs

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/*.sources
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  ca-certificates git build-essential cmake libsndfile1-dev libncurses-dev libpulse-dev \
  python3 python3-numpy python3-yaml python3-pytest python3-hypothesis >/dev/null

if scripts/13-voice-codecs.sh dmr </dev/null >"$tmp/refused" 2>&1 || [[ -e $CODECS ]]; then
  echo "it was built without a yes"
  exit 1
fi
grep -q "8359197" "$tmp/refused"
scripts/13-voice-codecs.sh dmr --yes | tail -n 1
scripts/13-voice-codecs.sh dmr --yes | grep "already there"
test -s "$CODECS/mbelib.COPYRIGHT"
export SDRDSP_TEST_VOICE_CODECS="$tmp/codecs"
cp -R "$CODECS" "$SDRDSP_TEST_VOICE_CODECS"
scripts/13-voice-codecs.sh remove
test ! -e "$CODECS"

chmod 0755 "$tmp"
(cd "$tmp" && apt-get source -qq --download-only dsdcc)
tar -xzf "$tmp"/dsdcc_*.orig.tar.gz -C "$tmp" --strip-components=2 --wildcards '*/samples/dmr_it_8.dis'
echo "$SAMPLE_SHA256  $tmp/dmr_it_8.dis" | sha256sum --check --quiet
export DMR_SAMPLE="$tmp/dmr_it_8.dis"

fetch() {  # fetch FOLDER URL COMMIT
  git init -q "$1"
  git_download "Fetching ${1##*/}" -C "$1" fetch -q --depth 1 "$2" "$3"
  git -C "$1" checkout -q FETCH_HEAD
}
fetch "$tmp/dsd-fme" "$DSD_FME_URL" "$DSD_FME_COMMIT"
# The header of the library that was just built.
fetch "$tmp/mbelib" "$(sed -n 's/^MBELIB_URL="\(.*\)"$/\1/p' scripts/13-voice-codecs.sh)" \
  "$(cat "$SDRDSP_TEST_VOICE_CODECS/mbelib.version")"
# The same samples as the decoder that is built on Windows (packaging/windows/smoke.ps1).
SDRDSP_VOICE_CODECS="$SDRDSP_TEST_VOICE_CODECS" python3 -m sdrdsp calls codecs check | tee "$tmp/same"
grep -q '"same_as_on_linux": true' "$tmp/same"
ln -s libmbe.so "$SDRDSP_TEST_VOICE_CODECS/libmbe.so.1"
export LD_LIBRARY_PATH="$SDRDSP_TEST_VOICE_CODECS"
if ! {
  cmake -S "$tmp/dsd-fme" -B "$tmp/build" -DCMAKE_BUILD_TYPE=Release \
    -DMBE_INCLUDE_DIR="$tmp/mbelib" -DMBE_LIBRARY="$SDRDSP_TEST_VOICE_CODECS/libmbe.so" &&
    cmake --build "$tmp/build" -j"$(nproc)" --target dsd-fme
} >"$tmp/build.log" 2>&1; then
  tail -n 60 "$tmp/build.log"
  exit 1
fi
export DSD_FME_VOICE="$tmp/build/dsd-fme"

out=$(python3 -m pytest -q -p no:cacheprovider tests/test_calls.py \
  tests/test_calls_texts.py -k "not osmo_tetra" -rsP 2>&1) || {
  echo "$out"
  exit 1
}
grep -E "frames|texts|text messages|passed|skipped" <<<"$out"
# A skip would mean that a decoder or the sample was not found.
if grep -q "skipped" <<<"$out"; then exit 1; fi
