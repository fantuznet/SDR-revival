#!/usr/bin/env bash
# CI checks for TETRA against programs of others:
#   osmo-tetra's tetra-rx, built from a pinned commit, must read the network
#   identity, SYSINFO frequencies, service bits, encryption modes, neighbour
#   cells and the carriers handed out from the bit stream sdrdsp's generator
#   writes (docs/tetra.md; tests/test_tetra.py), and find the same speech slots
#   of a clear call and the same bits of a text message as sdrdsp's recorder
#   (docs/clear-traffic.md; tests/test_calls_tetra.py, tests/test_calls_texts.py);
#   scripts/13-voice-codecs.sh builds ETSI's voice decoder, says that it is
#   there when it runs again, refuses without a yes, and removes it;
#   ETSI's own coder, channel coder and decoders (EN 300 395-2) must agree with
#   sdrdsp on every bit of a made-up voice, and on its sound.
# Everything here is made up: nothing is received and nothing is decrypted. The
# code of ETSI stays in this container, where the job ends with it.
# Run as root in a debian:trixie or ubuntu:26.04 container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
# shellcheck source=scripts/lib.sh
source scripts/lib.sh

OSMO_TETRA_URL="https://github.com/osmocom/osmo-tetra"
OSMO_TETRA_COMMIT="e0f1dc95be43e7531f029a636d76e7e6eabca4fc"  # 2026-12-13
CODECS=/usr/local/lib/sdr-box-codecs

if [[ $(id -u) == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ca-certificates git build-essential pkg-config libosmocore-dev libtalloc-dev curl unzip \
    python3 python3-numpy python3-yaml python3-pytest python3-hypothesis >/dev/null
fi

src=$(mktemp -d)
trap 'rm -rf "$src"' EXIT
mkdir "$src/osmo"
git init -q "$src/osmo"
git_download "Fetching osmo-tetra" -C "$src/osmo" fetch -q --depth 1 "$OSMO_TETRA_URL" "$OSMO_TETRA_COMMIT"
git -C "$src/osmo" checkout -q FETCH_HEAD
make -s -C "$src/osmo/src" -j"$(nproc)" tetra-rx
export TETRA_RX="$src/osmo/src/tetra-rx"

want=3  # tests that must run: one for the monitor, two for the recorder (speech, texts)
if scripts/13-voice-codecs.sh tetra </dev/null >"$src/refused" 2>&1 || [[ -e $CODECS ]]; then
  echo "it was built without a yes"
  exit 1
fi
grep -q "keeps the copyright" "$src/refused"
url=$(sed -n 's/^ETSI_URL="\(.*\)"$/\1/p' scripts/13-voice-codecs.sh)
if curl --fail --location --silent --show-error --retry 8 --retry-max-time 300 --retry-all-errors --max-time 300 \
  -o "$src/etsi.zip" "$url"; then
  sha256sum "$src/etsi.zip"
  scripts/13-voice-codecs.sh tetra --yes --zip "$src/etsi.zip" | tail -n 1
  scripts/13-voice-codecs.sh tetra --yes | grep "already there"
  export SDRDSP_TEST_VOICE_CODECS="$src/codecs"
  cp -R "$CODECS" "$SDRDSP_TEST_VOICE_CODECS"
  scripts/13-voice-codecs.sh remove
  test ! -e "$CODECS"
  # The same samples as the decoder that is built on Windows (packaging/windows/smoke.ps1),
  # which reads what it is made of from ETSI's makefile.
  SDRDSP_VOICE_CODECS="$SDRDSP_TEST_VOICE_CODECS" python3 -m sdrdsp calls codecs check
  SDRDSP_VOICE_CODECS="$src/mine" python3 - "$src/etsi.zip" <<'EOF'
import sys
from pathlib import Path

from sdrdsp.calls import codecs

print(codecs.build("tetra", Path(sys.argv[1]), say=print))
assert codecs.check("tetra")["same_as_on_linux"], codecs.check("tetra")
EOF
  # The other three programs, which the box has no use for, built in the same way.
  unzip -q -LL "$src/etsi.zip" -d "$src/etsi"
  export ETSI_CODEC="$src/etsi/c-code"
  sed -i -E 's/^(typedef[[:space:]]+)long([[:space:]]+Word32;)/\1int\2/' "$ETSI_CODEC"/*.h
  make -s -C "$ETSI_CODEC" CC="gcc -std=gnu89 -w -fno-builtin -Dround=etsi_round" CFLAGS="-I. -O2"
  chmod -R go+rX "$src"
  want=5
else
  echo "::warning::ETSI's server gave no file: its speech decoder was not tested in this run"
fi

out=$(python3 -m pytest -q -p no:cacheprovider tests/test_tetra.py tests/test_calls_tetra.py \
  tests/test_calls_texts.py -k "osmo_tetra or etsi" -rsP 2>&1) || {
  echo "$out"
  exit 1
}
grep -E "slots|text messages|passed|skipped" <<<"$out"
# A skip would mean that tetra-rx was not found: only passes count.
grep -q "^$want passed" <<<"$out"
