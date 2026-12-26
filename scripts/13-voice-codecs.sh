#!/usr/bin/env bash
# The voice decoder that turns recorded clear DMR calls into sound
# (docs/clear-traffic.md). It is not part of the SDR box: this script gets its
# source and builds it here, once you have read who may use it. Without it
# calls are still recorded and measured, only not heard.
#
# DMR speaks AMBE+2, a speech code of Digital Voice Systems, Inc. The decoder is
# mbelib (ISC licence), which says of itself that it may need a patent licence.
#
# Usage: sudo ./13-voice-codecs.sh dmr [--yes] [--dry-run]
#        sudo ./13-voice-codecs.sh remove
#   dmr         build mbelib for DMR, for sdrdsp alone
#   remove      delete it again
#   --yes       you have read the note about patents and may use the decoder
#   --dry-run   print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

MBELIB_URL="https://github.com/szechyjs/mbelib"
MBELIB_COMMIT="9a04ed5c78176a9965f3d43f7aa1b1f5330e771f"  # 1.3.0, 2019-05-28
# Not on the library path: nothing but sdrdsp/calls/sound.py finds it by itself.
HOME_DIR="${SDRDSP_VOICE_CODECS:-/usr/local/lib/sdr-box-codecs}"
BUILD_DEPS=(ca-certificates git build-essential cmake)

usage() { sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; }

what=""; yes=0; dry=0
for a in "$@"; do
  case "$a" in
    dmr|remove) [[ -z $what ]] || die "Name one of dmr and remove"; what=$a ;;
    --yes) yes=1 ;;
    --dry-run) dry=1 ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done
[[ -n $what ]] || { usage; exit 2; }

if [[ $what == remove ]]; then
  [[ $dry == 1 ]] && { echo "rm $HOME_DIR/libmbe.so and its notes"; exit 0; }
  need_root
  rm -f "$HOME_DIR/libmbe.so" "$HOME_DIR/mbelib.version" "$HOME_DIR/mbelib.COPYRIGHT"
  if [[ -d $HOME_DIR ]]; then rmdir --ignore-fail-on-non-empty "$HOME_DIR"; fi
  ok "The voice decoder is gone. Recorded calls and their WAV files stay."
  exit 0
fi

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

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  echo "apt-get install ${BUILD_DEPS[*]}"
  echo "mbelib 1.3.0 ($MBELIB_COMMIT) from $MBELIB_URL -> $HOME_DIR/libmbe.so"
  exit 0
fi
if [[ $yes == 0 ]]; then
  [[ -t 0 ]] || die "Read the note above, then run this again with --yes"
  read -r -p "May you use it where you are? Type yes to build it: " answer
  [[ $answer == yes ]] || die "Nothing was changed"
fi
need_root

if [[ -f $HOME_DIR/libmbe.so && $(cat "$HOME_DIR/mbelib.version" 2>/dev/null) == "$MBELIB_COMMIT" ]]; then
  ok "mbelib 1.3.0 is already there: $HOME_DIR/libmbe.so"
  exit 0
fi

missing=()
for p in "${BUILD_DEPS[@]}"; do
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
info "Building mbelib 1.3.0"
git init -q "$tmp/src"
git -C "$tmp/src" fetch -q --depth 1 "$MBELIB_URL" "$MBELIB_COMMIT"
git -C "$tmp/src" checkout -q FETCH_HEAD
got=$(git -C "$tmp/src" rev-parse HEAD)
[[ $got == "$MBELIB_COMMIT" ]] || die "mbelib is $got, expected $MBELIB_COMMIT; not building"
# Its CMake file is from before CMake 3.5, which newer versions refuse without the last line.
if ! {
  cmake -S "$tmp/src" -B "$tmp/build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_FLAGS="-O2 -fstack-protector-strong -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=2" \
    -DDISABLE_TEST=ON -DCMAKE_POLICY_VERSION_MINIMUM=3.5 &&
    cmake --build "$tmp/build" -j"$(nproc)" --target mbe-shared
} >"$tmp/build.log" 2>&1; then
  tail -n 40 "$tmp/build.log"
  die "mbelib could not be built"
fi

install -d -m 0755 "$HOME_DIR"
install -m 0644 "$(readlink -f "$tmp/build/libmbe.so")" "$HOME_DIR/libmbe.so"
install -m 0644 "$tmp/src/COPYRIGHT" "$HOME_DIR/mbelib.COPYRIGHT"
echo "$MBELIB_COMMIT" >"$HOME_DIR/mbelib.version"
chmod 0644 "$HOME_DIR/mbelib.version"
ok "Clear DMR calls can be turned into sound now: $HOME_DIR/libmbe.so"
