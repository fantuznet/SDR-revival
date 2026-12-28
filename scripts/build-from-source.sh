#!/usr/bin/env bash
# Build and install a tool that the distribution does not package (or packages
# too old), from its git repository. Sources live in /opt/sdr-box/src/<name>,
# so a later run updates and rebuilds them.
#
# Usage: sdr-build <git-url> [cmake|make|meson] [git-ref]
#   Build system is detected when not given (CMakeLists.txt, meson.build, Makefile).
#
# Examples (each project's README lists its own dependencies; install those first):
#   sdr-build https://github.com/osmocom/rtl-sdr cmake          # newer RTL driver
#   sdr-build https://github.com/szpajder/libacars cmake         # needed by dumpvdl2, dumphfdl
#   sdr-build https://github.com/szpajder/dumpvdl2 cmake
#   sdr-build https://github.com/szpajder/dumphfdl cmake
#   sdr-build https://github.com/TLeconte/acarsdec cmake
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

url="${1:-}"; kind="${2:-}"; ref="${3:-}"
[[ -n "$url" ]] || { sed -n '2,15p' "$0"; exit 1; }
name=$(basename "$url" .git)
SRC=/opt/sdr-box/src
sudo install -d -m 2775 -g plugdev "$SRC"

if [[ -d "$SRC/$name/.git" ]]; then
  git_download "Fetching $name" -C "$SRC/$name" fetch --tags -q
  # Use the fetched tracking branch. A pull would download a second time.
  if git -C "$SRC/$name" rev-parse --verify --quiet '@{upstream}' >/dev/null 2>&1; then
    git -C "$SRC/$name" merge -q --ff-only '@{upstream}'
  else
    warn "No tracking branch, leaving checkout as is"
  fi
else
  git_download "Cloning $name" clone -q -- "$url" "$SRC/$name"
fi
[[ -n "$ref" ]] && git -C "$SRC/$name" checkout -q "$ref"
cd "$SRC/$name"
info "At $(git describe --tags --always 2>/dev/null)"

if [[ -z "$kind" ]]; then
  if [[ -f CMakeLists.txt ]]; then kind=cmake
  elif [[ -f meson.build ]]; then kind=meson
  elif [[ -f Makefile ]]; then kind="make"
  else die "No CMakeLists.txt, meson.build or Makefile; pass the build system"; fi
fi

jobs=$(nproc)
case "$kind" in
  cmake) cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local
         cmake --build build -j "$jobs"; sudo cmake --install build ;;
  meson) meson setup build --prefix=/usr/local --buildtype=release --reconfigure 2>/dev/null \
           || meson setup build --prefix=/usr/local --buildtype=release
         ninja -C build -j "$jobs"; sudo ninja -C build install ;;
  make)  make -j "$jobs"; sudo make install PREFIX=/usr/local ;;
  *) die "Build system must be cmake, make or meson" ;;
esac
sudo ldconfig
ok "$name installed to /usr/local"
printf '%s\tbuild\t%s\t%s\n' "$(date -Is)" "$name" "$(git describe --tags --always)" \
  >> "${SDRBOX_LOG_DIR}/builds.log" 2>/dev/null || true
