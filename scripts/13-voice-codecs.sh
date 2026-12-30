#!/usr/bin/env bash
# The voice decoders that turn recorded clear DMR and TETRA calls into sound
# (docs/clear-traffic.md). They are not part of the SDR box: this script gets
# their source and builds them here, once you have read who may use them.
# Without them calls are still recorded and measured, only not heard.
#
# DMR speaks AMBE+2, a speech code of Digital Voice Systems, Inc. The decoder is
# mbelib (ISC licence), which says of itself that it may need a patent licence.
# TETRA speaks a code of its own. ETSI publishes a decoder with the standard
# EN 300 395-2 and keeps the copyright, so nobody may pass it on.
#
# Usage: sudo ./13-voice-codecs.sh dmr|tetra [--yes] [--dry-run] [--zip FILE]
#        sudo ./13-voice-codecs.sh remove
#   dmr         build mbelib for DMR, for sdrdsp alone
#   tetra       build ETSI's speech decoder for TETRA, for sdrdsp alone
#   remove      delete both again
#   --yes       you have read the note and may use the decoder
#   --dry-run   print what would be done and change nothing
#   --zip FILE  with tetra: ETSI's file en_30039502v010301p0.zip, already downloaded
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

MBELIB_URL="https://github.com/szechyjs/mbelib"
MBELIB_COMMIT="9a04ed5c78176a9965f3d43f7aa1b1f5330e771f"  # 1.3.0, 2019-05-28
ETSI_URL="https://www.etsi.org/deliver/etsi_en/300300_300399/30039502/01.03.01_60/en_30039502v010301p0.zip"
ETSI_SHA256="1fe18c4773c8ccb52ef23ca5b4a0b0841b38d54ddd5d9c7d86eb8b060f132f39"
# Not on the library path: nothing but sdrdsp/calls/sound.py finds them by itself.
HOME_DIR="${SDRDSP_VOICE_CODECS:-/usr/local/lib/sdr-box-codecs}"
HARDEN="-O2 -fstack-protector-strong -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=2 -ffp-contract=off"

usage() { sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; }

what=""; yes=0; dry=0; zip=""
while (($#)); do
  case "$1" in
    dmr|tetra|remove) [[ -z $what ]] || die "Name one of dmr, tetra and remove"; what=$1 ;;
    --yes) yes=1 ;;
    --dry-run) dry=1 ;;
    --zip) [[ -r ${2:-} ]] || die "--zip: cannot read ${2:-the file}"; zip=$(readlink -f "$2"); shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option $1 (see --help)" ;;
  esac
  shift
done
[[ -n $what ]] || { usage; exit 2; }

FILES=(libmbe.so mbelib.version mbelib.COPYRIGHT tetra-sdecoder tetra-sdecoder.version)
if [[ $what == remove ]]; then
  [[ $dry == 1 ]] && { echo "rm the voice decoders in $HOME_DIR"; exit 0; }
  need_root
  for f in "${FILES[@]}"; do rm -f "$HOME_DIR/$f"; done
  if [[ -d $HOME_DIR ]]; then rmdir --ignore-fail-on-non-empty "$HOME_DIR"; fi
  ok "The voice decoders are gone. Recorded calls and their WAV files stay."
  exit 0
fi

if [[ $what == dmr ]]; then
  name="mbelib 1.3.0"; result="libmbe.so"; note="mbelib"; version=$MBELIB_COMMIT
  source="$name ($MBELIB_COMMIT) from $MBELIB_URL"
  needs=(ca-certificates git build-essential cmake)
  cat <<'NOTE'
About patents
  AMBE+2 is a speech code of Digital Voice Systems, Inc. (DVSI). As far as
  Google Patents shows, the European patent on the rate that DMR uses
  (EP1465158) ended in March 2024, and the one in the USA (US 8359197) runs
  until May 2028. Elsewhere, and for anything you sell, ask somebody who knows.
  mbelib's authors give no licence to patents and offer it for study.
  This is no legal advice. What you may listen to is another question:
  docs/clear-traffic.md.
NOTE
else
  name="ETSI's TETRA speech decoder"; result="tetra-sdecoder"; note="tetra-sdecoder"
  version=$ETSI_SHA256
  source="$name (sha256 $ETSI_SHA256) from ${zip:-$ETSI_URL}"
  needs=(ca-certificates curl unzip build-essential)
  cat <<'NOTE'
About the copyright
  ETSI publishes this code, from 1995, as part of the standard EN 300 395-2 and
  keeps the copyright. The file comes with no licence of its own: use what is
  built here on this box, and do not pass on the code or the program. Patents
  that their owners declared for TETRA are in ETSI's list SR 000 314.
  This is no legal advice. What you may listen to is another question:
  docs/clear-traffic.md.
NOTE
fi

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  echo "apt-get install ${needs[*]}"
  echo "$source -> $HOME_DIR/$result"
  exit 0
fi
if [[ $yes == 0 ]]; then
  [[ -t 0 ]] || die "Read the note above, then run this again with --yes"
  read -r -p "May you use it where you are? Type yes to build it: " answer
  [[ $answer == yes ]] || die "Nothing was changed"
fi
need_root

if [[ -f $HOME_DIR/$result && $(cat "$HOME_DIR/$note.version" 2>/dev/null) == "$version" ]]; then
  ok "$name is already there: $HOME_DIR/$result"
  exit 0
fi

missing=()
for p in "${needs[@]}"; do
  state=$(dpkg-query -W -f '${Status}' "$p" 2>/dev/null || true)
  [[ $state == "install ok installed" ]] || missing+=("$p")
done
if ((${#missing[@]})); then
  info "Installing what the build needs: ${missing[*]}"
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${missing[@]}" >/dev/null
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

failed() {
  tail -n 40 "$tmp/build.log"
  die "$name could not be built"
}

build_dmr() {
  git init -q "$tmp/src"
  git_download "Fetching mbelib" -C "$tmp/src" fetch -q --depth 1 "$MBELIB_URL" "$MBELIB_COMMIT"
  git -C "$tmp/src" checkout -q FETCH_HEAD
  got=$(git -C "$tmp/src" rev-parse HEAD)
  [[ $got == "$MBELIB_COMMIT" ]] || die "mbelib is $got, expected $MBELIB_COMMIT; not building"
  # In front of each file: rand(), cosf() and powf() that give the same on every system, so
  # that a call has the same samples here and on Windows (the same text: sdrdsp/calls/codecs.py).
  cat >"$tmp/same.h" <<'SAME'
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
/* rand() of the GNU C library, for the seed 1 that nobody changes. */
static inline int same_rand(void) {
  static uint32_t r[31];
  static int at = -1;
  if (at < 0) {
    int64_t v = 1;
    for (int i = 0; i < 31; i++, v = 16807 * v % 2147483647) r[i] = (uint32_t) v;
    at = 3;
    for (int i = 0; i < 310; i++, at = (at + 1) % 31) r[at] += r[(at + 28) % 31];
  }
  uint32_t v = r[at] += r[(at + 28) % 31];
  at = (at + 1) % 31;
  return (int) (v >> 1);
}
#undef RAND_MAX
#define RAND_MAX 2147483647
#define rand same_rand
#define cosf(x) ((float) cos((double) (x)))
#define powf(x, y) ((float) pow((double) (x), (double) (y)))
SAME
  # Its CMake file is from before CMake 3.5, which newer versions refuse without the last line.
  {
    cmake -S "$tmp/src" -B "$tmp/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS="$HARDEN -include $tmp/same.h" \
      -DDISABLE_TEST=ON -DCMAKE_POLICY_VERSION_MINIMUM=3.5 &&
      cmake --build "$tmp/build" -j"$(nproc)" --target mbe-shared
  } >"$tmp/build.log" 2>&1 || failed
  install -d -m 0755 "$HOME_DIR"
  install -m 0644 "$(readlink -f "$tmp/build/libmbe.so")" "$HOME_DIR/libmbe.so"
  install -m 0644 "$tmp/src/COPYRIGHT" "$HOME_DIR/mbelib.COPYRIGHT"
}

build_tetra() {
  if [[ -z $zip ]]; then
    zip="$tmp/etsi.zip"
    curl --fail --location --silent --show-error --retry 3 --max-time 300 -o "$zip" "$ETSI_URL" ||
      die "Could not get $ETSI_URL. Download it on another computer and name it with --zip"
  fi
  echo "$ETSI_SHA256  $zip" | sha256sum --check --status || die "$zip is not the file it should be; not building"
  unzip -q -LL "$zip" -d "$tmp/src"  # its names are in capitals, those in its code are not
  # Written when a long had 32 bits and C had no round() of its own.
  sed -i -E 's/^(typedef[[:space:]]+)long([[:space:]]+Word32;)/\1int\2/' "$tmp"/src/c-code/*.h
  make -C "$tmp/src/c-code" CC="gcc -std=gnu89 -w -fno-builtin -Dround=etsi_round" \
    CFLAGS="-I. $HARDEN" sdecoder >"$tmp/build.log" 2>&1 || failed
  install -d -m 0755 "$HOME_DIR"
  install -m 0755 "$tmp/src/c-code/sdecoder" "$HOME_DIR/tetra-sdecoder"
}

info "Building $name"
"build_$what"
echo "$version" >"$HOME_DIR/$note.version"
chmod 0644 "$HOME_DIR/$note.version"
ok "Clear ${what^^} calls can be turned into sound now: $HOME_DIR/$result"
