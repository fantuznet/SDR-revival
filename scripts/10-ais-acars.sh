#!/usr/bin/env bash
# Ships (AIS) and aircraft messages (ACARS): builds AIS-catcher and acarsdec
# (with libacars) from source at pinned releases, the same on Debian and
# Ubuntu (neither ships them). sdrbox runs them as stations with
# `decoder: ais-catcher` and `decoder: acarsdec`; this script only installs.
# Both drive an RTL-SDR, an Airspy and (AIS-catcher) a HackRF themselves;
# for a bladeRF, a radio on an edge node or a HackRF on ACARS, sdrdsp streams
# the IQ to them (docs/ais-acars.md). Safe to re-run.
#
# Usage: sudo ./10-ais-acars.sh [--ais-only|--acars-only] [--dry-run]
#   --ais-only     build AIS-catcher only
#   --acars-only   build libacars and acarsdec only
#   --dry-run      print what would be done and change nothing
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

# Pinned in sdrbox/src/sdrbox/decoder-pins.txt: tag and the commit it must point
# at (checked after the clone).
AIS_URL="https://github.com/jvde-github/AIS-catcher"
AIS_TAG="$(decoder_pin AIS-catcher version)"
AIS_COMMIT="$(decoder_pin AIS-catcher commit)"
LIBACARS_URL="https://github.com/szpajder/libacars"
LIBACARS_TAG="$(decoder_pin libacars version)"
LIBACARS_COMMIT="$(decoder_pin libacars commit)"
ACARSDEC_URL="https://github.com/f00b4r0/acarsdec"
ACARSDEC_TAG="$(decoder_pin acarsdec version)"
ACARSDEC_COMMIT="$(decoder_pin acarsdec commit)"

BUILD_DEPS=(git build-essential cmake pkg-config libusb-1.0-0-dev librtlsdr-dev
            libairspy-dev libhackrf-dev zlib1g-dev)
ACARS_DEPS=(libxml2-dev libcjson-dev)
# Only the radios and outputs sdrbox uses: no SDRplay (closed API), ZMQ,
# databases, sample-rate libraries or MQTT. AIS-catcher keeps its web map.
AIS_CMAKE=(-DSOAPYSDR=OFF -DSDRPLAY=OFF -DAIRSPYHF=OFF -DHYDRASDR=OFF -DZMQ=OFF -DPSQL=OFF
           -DSQLITE=OFF -DSOXR=OFF -DSAMPLERATE=OFF -DOPENSSL=OFF -DNMEA2000=OFF)
ACARSDEC_CMAKE=(-DSOAPYSDR=OFF -DSDRPLAY=OFF -DALSA=OFF -DSNDFILE=OFF -DMQTT=OFF)
SRC=/opt/sdr-box/src
STAMP=/usr/local/share/sdr-box

ais=1; acars=1; dry=0
for a in "$@"; do
  case "$a" in
    --ais-only) acars=0 ;;
    --acars-only) ais=0 ;;
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done

if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  extra=(); [[ $acars == 1 ]] && extra=("${ACARS_DEPS[@]}")
  echo "apt-get install ${BUILD_DEPS[*]} ${extra[*]}"
  [[ $ais == 1 ]] && echo "AIS-catcher $AIS_TAG ($AIS_COMMIT): cmake ${AIS_CMAKE[*]} -> /usr/local/bin/AIS-catcher"
  [[ $acars == 1 ]] && echo "libacars $LIBACARS_TAG ($LIBACARS_COMMIT) -> /usr/local/lib" \
    && echo "acarsdec $ACARSDEC_TAG ($ACARSDEC_COMMIT): cmake ${ACARSDEC_CMAKE[*]} -> /usr/local/bin/acarsdec"
  exit 0
fi
need_root

# fetch NAME URL TAG COMMIT: clone or update $SRC/NAME at TAG, refuse another commit.
fetch() {
  local dir="$SRC/$1"
  install -d -m 2775 -g plugdev "$SRC"
  [[ -d "$dir/.git" ]] || git_download "Cloning $1" clone -q "$2" "$dir"
  git_download "Fetching $1 tags" -C "$dir" fetch -q --tags origin
  git -C "$dir" checkout -q "$3"
  local got; got=$(git -C "$dir" rev-parse HEAD)
  [[ $got == "$4" ]] || die "$1 $3 is $got, expected $4; not building"
}

# cmake_install NAME ARGS...: out-of-tree build and install to /usr/local.
cmake_install() {
  info "Building $1"
  local dir="$SRC/$1"; shift
  rm -rf "$dir/build"
  cmake -S "$dir" -B "$dir/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local "$@" >/dev/null
  cmake --build "$dir/build" -j"$(nproc)" >/dev/null
  cmake --install "$dir/build" >/dev/null
}

# Keep the runtime libraries a built program links to when the build
# headers are removed later (image/purge-build-tools.sh, apt autoremove).
keep_libs() {
  local pkgs
  # (libacars lives in /usr/local, which no package owns: dpkg -S fails there.)
  pkgs=$(ldd "$1" 2>/dev/null | awk '/=> \//{print $3}' | xargs -r readlink -f \
         | { xargs -r dpkg -S 2>/dev/null || true; } | cut -d: -f1 | sort -u | tr '\n' ' ')
  # shellcheck disable=SC2086
  [[ -z $pkgs ]] || apt-mark manual $pkgs >/dev/null
}

installed() { [[ -f "$STAMP/$1.version" && $(cat "$STAMP/$1.version") == "$2" ]] && have "$3"; }
deps_done=0
deps() {
  [[ $deps_done == 1 ]] && return 0
  apt-get update -qq
  install_each "${BUILD_DEPS[@]}"
  [[ $acars == 1 ]] && install_each "${ACARS_DEPS[@]}"
  deps_done=1
}

if [[ $ais == 1 ]]; then
  info "AIS-catcher $AIS_TAG"
  if installed ais-catcher "$AIS_COMMIT" AIS-catcher; then
    ok "AIS-catcher ${AIS_TAG#v} is already installed"
  else
    deps
    fetch AIS-catcher "$AIS_URL" "$AIS_TAG" "$AIS_COMMIT"
    cmake_install AIS-catcher "${AIS_CMAKE[@]}"
    keep_libs /usr/local/bin/AIS-catcher
    install -D -m 0644 /dev/stdin "$STAMP/ais-catcher.version" <<<"$AIS_COMMIT"
    ok "$(AIS-catcher -L 2>&1 | awk '/SDR support/ && !found { print; found=1 } END { exit !found }' || echo "AIS-catcher installed")"
  fi
fi

if [[ $acars == 1 ]]; then
  info "acarsdec $ACARSDEC_TAG (libacars $LIBACARS_TAG)"
  if installed acarsdec "$ACARSDEC_COMMIT-$LIBACARS_COMMIT" acarsdec; then
    ok "acarsdec ${ACARSDEC_TAG#v} is already installed"
  else
    deps
    fetch libacars "$LIBACARS_URL" "$LIBACARS_TAG" "$LIBACARS_COMMIT"
    cmake_install libacars
    ldconfig
    fetch acarsdec "$ACARSDEC_URL" "$ACARSDEC_TAG" "$ACARSDEC_COMMIT"
    cmake_install acarsdec "${ACARSDEC_CMAKE[@]}"
    keep_libs /usr/local/bin/acarsdec
    ldd /usr/local/bin/acarsdec | grep libacars >/dev/null || die "acarsdec was built without libacars"
    install -D -m 0644 /dev/stdin "$STAMP/acarsdec.version" <<<"$ACARSDEC_COMMIT-$LIBACARS_COMMIT"
    ok "$(acarsdec 2>&1 | awk '/Copyright/ && !found { print $1, $2; found=1 }' || true) installed"
  fi
fi
ok "Add stations with decoder: ais-catcher (162 MHz) or decoder: acarsdec (131 MHz): docs/ais-acars.md"
