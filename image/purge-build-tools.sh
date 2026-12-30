#!/bin/bash
# Runs inside an image chroot (image/live/chroot-setup.sh, image/pi/chroot-setup.sh)
# after everything that compiles (readsb, bladeRF_adsb, sdrdsp-vulkan) is built.
# Removes the C toolchain and the -dev headers those builds pulled in, so the
# image does not carry a compiler it never uses (about 150-200 MB unpacked).
# Re-running scripts/06-adsb.sh, 10-ais-acars.sh, 14-airspy-hf.sh or 15-sdrplay.sh on the box installs them
# again when needed.
#
# Safe by construction:
#   - the shared libraries that the programs in /usr/local/bin and the SoapySDR
#     drivers built here link to are
#     marked "manually installed" first, so autoremove never takes them;
#   - a set is purged only if apt would remove nothing outside it.
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive

# 1. Keep what the locally built programs need at run time.
keep=()
for b in /usr/local/bin/* /usr/local/lib/SoapySDR/modules*/*.so; do
  [[ -f "$b" && -x "$b" ]] || continue
  [[ $(head -c4 "$b" 2>/dev/null | tr -d '\177') == ELF ]] || continue
  while read -r lib; do
    [[ -e "$lib" ]] || continue
    p=$(dpkg -S "$lib" 2>/dev/null || dpkg -S "$(readlink -f "$lib")" 2>/dev/null \
        || dpkg -S "${lib#/usr}" 2>/dev/null || true)
    p=${p%%:*}; p=${p%%,*}
    [[ -n "$p" ]] && keep+=("$p")
  done < <(ldd "$b" 2>/dev/null | awk '/=> \//{print $3}')
done
if (( ${#keep[@]} > 0 )); then
  mapfile -t keep < <(printf '%s\n' "${keep[@]}" | sort -u)
  apt-mark manual "${keep[@]}" >/dev/null 2>&1 || true
  echo "  run-time libraries kept for /usr/local/bin: ${keep[*]}"
fi

# A failed simulation must never be treated as approval to purge. Read all
# apt output so that pipefail also detects a failure after a matching line.
extra_purges() {
  local allowed=$1
  shift
  apt-get -s purge "$@" 2>/dev/null | ALLOWED="$allowed" awk '$1 == "Purg" && $2 !~ ENVIRON["ALLOWED"] {print $2}'
}

# purge_set <label> <regex>: purge the installed packages matching <regex>,
# but only if apt would remove nothing else with them.
purge_set() {
  local label=$1 re=$2 extra
  local -a set
  mapfile -t set < <(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' | awk '$1 == "ii" {print $2}' | grep -E "$re" || true)
  (( ${#set[@]} > 0 )) || { echo "  $label: none installed"; return 0; }
  if ! extra=$(extra_purges "$re" "${set[@]}"); then
    echo "WARN: $label kept: apt simulation failed"
    return 0
  fi
  if [[ -n "$extra" ]]; then
    # Something else needs part of the set: purge only the members that
    # take nothing outside the set with them.
    local p other ok=()
    for p in "${set[@]}"; do
      if other=$(extra_purges "$re" "$p") && [[ -z $other ]]; then ok+=("$p"); fi
    done
    echo "WARN: part of the $label kept; removing all of it would also remove: $(echo "$extra" | tr '\n' ' ')"
    (( ${#ok[@]} > 0 )) || return 0
    set=("${ok[@]}")
    # Each one alone was safe; make sure they are together too (alternatives).
    if ! extra=$(extra_purges "$re" "${set[@]}") || [[ -n $extra ]]; then
      echo "WARN: $label kept: cannot confirm that these packages are safe to remove together"
      return 0
    fi
  fi
  apt-get purge -y -qq "${set[@]}" >/dev/null && echo "  $label removed (${#set[@]} packages)"
}

# 2. Headers of the builds (06-adsb.sh, 10-ais-acars.sh, 14-airspy-hf.sh,
# 01-install.sh --gpu),
# then the toolchain. (10-ais-acars.sh marks the libraries it links to as
# manually installed, so they stay.)
DEV_RE='^(cmake|cmake-data|libxml2-dev|libcjson-dev|libicu-dev|liblzma-dev|icu-devtools|libusb-1\.0-0-dev|librtlsdr-dev|libhackrf-dev|libbladerf-dev|libairspy-dev|libairspyhf-dev|libsoapysdr-dev|libncurses-dev|libncurses5-dev|libncursesw5-dev|zlib1g-dev|libzstd-dev|libvulkan-dev|glslang-tools|glslang-dev|pkg-config|pkgconf|pkgconf-bin|build-essential|dpkg-dev)(:[a-z0-9]+)?$'
purge_set "build headers" "$DEV_RE"
apt-get autoremove --purge -y -qq >/dev/null || true
# autoremove keeps what another package merely recommends or suggests, which
# keeps the whole C compiler: remove the toolchain explicitly. (cpp stays:
# x11-xserver-utils needs it.)
TOOLCHAIN_RE='^(gcc(-[0-9]+)?(-[a-z0-9_-]+-linux-gnu)?|libgcc-[0-9]+-dev|libstdc\+\+-[0-9]+-dev|g\+\+(-[0-9]+)?(-[a-z0-9_-]+-linux-gnu)?|binutils(-[a-z0-9_-]+-linux-gnu)?(-common)?|libbinutils|libctf(-nobfd)?[0-9]*|libsframe[0-9]*|libgprofng[0-9]*|libcc1-[0-9]+|make|libc6-dev|libc-dev-bin|linux-libc-dev|libcrypt-dev|rpcsvc-proto|libtirpc-dev|libnsl-dev|manpages-dev)(:[a-z0-9]+)?$'
purge_set "C toolchain" "$TOOLCHAIN_RE"
apt-get autoremove --purge -y -qq >/dev/null || true

# 3. The programs still start.
fail=0
for b in /usr/local/bin/* /usr/local/lib/SoapySDR/modules*/*.so; do
  [[ -f "$b" && -x "$b" ]] || continue
  [[ $(head -c4 "$b" 2>/dev/null | tr -d '\177') == ELF ]] || continue
  if ldd "$b" 2>/dev/null | grep 'not found' >/dev/null; then
    echo "FAIL: $b lost a library: $(ldd "$b" | grep 'not found' | tr -s ' \t' ' ')"; fail=1
  fi
done
exit "$fail"
