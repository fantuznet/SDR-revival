# shellcheck shell=bash
# Shared helpers for the SDR box scripts. Sourced, not run.
# shellcheck disable=SC2034  # variables here are used by the scripts that source this file

SDRBOX_LOG_DIR="${SDRBOX_LOG_DIR:-/var/log/sdr-box}"
# Where recordings go when /etc/sdr-box.conf sets no SDR_DATA: the default of
# config/sdr-box.conf, the packaged tmpfiles rule and sdrbox (storage.py).
SDR_DATA_DEFAULT=/srv/sdr

c_ok=$'\e[32m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_dim=$'\e[2m'; c_off=$'\e[0m'
[[ -t 1 ]] || { c_ok=; c_warn=; c_err=; c_dim=; c_off=; }

info()  { printf '%s==>%s %s\n' "$c_dim" "$c_off" "$*"; }
ok()    { printf '%s[ OK ]%s %s\n' "$c_ok" "$c_off" "$*"; }
warn()  { printf '%s[WARN]%s %s\n' "$c_warn" "$c_off" "$*"; }
fail()  { printf '%s[FAIL]%s %s\n' "$c_err" "$c_off" "$*"; }
die()   { fail "$*"; exit 1; }

need_root() { [[ $EUID -eq 0 ]] || die "Run this with sudo."; }
have()      { command -v "$1" >/dev/null 2>&1; }

# git_download LABEL GIT_ARGS... for clone and fetch only. Send progress to
# stderr even when a caller captures stdout. Never echo a URL with credentials.
# Git detects stalled HTTP transfers. A separate deadline covers connection
# setup, other transports and peers that send just enough to avoid that check.
git_download() {
  local label=$1 attempt rc
  shift
  for attempt in 1 2 3; do
    info "$label (attempt $attempt/3)" >&2
    GIT_HTTP_LOW_SPEED_LIMIT="${GIT_HTTP_LOW_SPEED_LIMIT:-1000}" \
      GIT_HTTP_LOW_SPEED_TIME="${GIT_HTTP_LOW_SPEED_TIME:-60}" \
      timeout --kill-after=10s 300s git "$@" && return 0
    rc=$?
    # Do not repeat a cancelled command or a failure to start git.
    if (( attempt == 3 || (rc >= 125 && rc != 128) )); then
      warn "$label failed (exit $rc)" >&2
      return "$rc"
    fi
    warn "$label failed (exit $rc), retrying in ${attempt}s" >&2
    sleep "$attempt" || return
  done
}

# decoder_pin PROGRAM version|commit: from the list of decoders built from source.
decoder_pin() {
  local table col
  table="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../sdrbox/src/sdrbox/decoder-pins.txt"
  case "$2" in version) col=3 ;; commit) col=4 ;; *) return 2 ;; esac
  awk -F'|' -v p="$1" -v c="$col" '!/^#/ { gsub(/ /, ""); if ($1 == p) { print $c; n = 1 } } END { exit !n }' "$table" \
    || die "$1 is not in $table"
}

# The three steps of a program built here from a release pinned in decoder-pins.txt
# (10-ais-acars.sh, 14-airspy-hf.sh, 15-sdrplay.sh).
SRC=/opt/sdr-box/src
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

# Read the data-only settings shared by the root-run setup/firewall scripts and
# the recording helper.  This file used to be sourced as shell code.  Besides
# making a typo surprisingly powerful, that meant a writable or restored
# configuration could run commands as root.  Keep the deliberately small file
# format (NAME=value, optional single/double quotes and comments), but never
# evaluate its contents.
_sdr_box_conf_trim() {
  local value=$1
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s' "$value"
}

_sdr_box_conf_value() {
  local file=$1 number=$2 raw value tail quote
  raw=$(_sdr_box_conf_trim "$3")
  if [[ -z $raw ]]; then
    printf ''
    return 0
  fi
  quote=${raw:0:1}
  if [[ $quote == "'" || $quote == '"' ]]; then
    tail=${raw:1}
    if [[ $tail != *"$quote"* ]]; then
      echo "$file:$number: unterminated quoted value" >&2
      return 2
    fi
    value=${tail%%"$quote"*}
    tail=${tail#*"$quote"}
    tail=$(_sdr_box_conf_trim "$tail")
    if [[ -n $tail && $tail != \#* ]]; then
      echo "$file:$number: text after quoted value" >&2
      return 2
    fi
  else
    # An inline comment needs whitespace before '#'; '#' remains valid in a
    # quoted value.  Unquoted values themselves may not contain whitespace.
    if [[ $raw =~ ^(.*[^[:space:]])[[:space:]]+\#.*$ ]]; then
      raw=${BASH_REMATCH[1]}
    fi
    raw=$(_sdr_box_conf_trim "$raw")
    if [[ $raw == *[[:space:]]* || $raw == *\'* || $raw == *\"* ]]; then
      echo "$file:$number: quote values that contain whitespace" >&2
      return 2
    fi
    value=$raw
  fi
  # These constructs are never evaluated, but rejecting them makes a copied
  # shell fragment fail visibly instead of becoming a surprising literal path.
  if [[ $value == *'$('* || $value == *'${'* || $value == *'$['* || $value == *'`'* ]]; then
    echo "$file:$number: shell expansion is not valid configuration data" >&2
    return 2
  fi
  printf '%s' "$value"
}

_sdr_box_conf_validate() {
  local file=$1 number=$2 key=$3 value=$4 item
  case "$key" in
    SDR_DATA)
      [[ $value =~ ^/[A-Za-z0-9._+@/:=-]+$ ]] || {
        echo "$file:$number: SDR_DATA must be an absolute path without whitespace" >&2
        return 2
      }
      ;;
    IQ_RETENTION_DAYS|DECODED_RETENTION_DAYS|MIN_FREE_GB)
      [[ $value =~ ^[0-9]+$ ]] || {
        echo "$file:$number: $key must be a non-negative integer" >&2
        return 2
      }
      ;;
    SDR_OFFLOAD)
      [[ $value == auto || $value == 0 || $value == 1 ]] || {
        echo "$file:$number: SDR_OFFLOAD must be auto, 0 or 1" >&2
        return 2
      }
      ;;
    SDR_DISK_HINT|CPU_PERFORMANCE|SDR_FIREWALL)
      [[ $value == 0 || $value == 1 ]] || {
        echo "$file:$number: $key must be 0 or 1" >&2
        return 2
      }
      ;;
    SDR_ALLOWED_NETS)
      for item in $value; do
        [[ $item =~ ^[0-9A-Fa-f:.]+/[0-9]{1,3}$ ]] || {
          echo "$file:$number: invalid network in SDR_ALLOWED_NETS: $item" >&2
          return 2
        }
      done
      ;;
    SDR_SOAPYREMOTE_NETS)
      for item in $value; do
        [[ $item =~ ^[0-9A-Fa-f:.]+/(32|128)$ ]] || {
          echo "$file:$number: SDR_SOAPYREMOTE_NETS accepts exact IPv4 /32 or IPv6 /128 peers only: $item" >&2
          return 2
        }
        if [[ ! -x /usr/bin/python3 ]] || ! /usr/bin/python3 -I -c '
import ipaddress
import sys

network = ipaddress.ip_network(sys.argv[1], strict=True)
if network.prefixlen != network.max_prefixlen:
    raise ValueError("not an exact host prefix")
' "$item" 2>/dev/null; then
          echo "$file:$number: invalid exact peer in SDR_SOAPYREMOTE_NETS: $item" >&2
          return 2
        fi
      done
      ;;
    SDR_FIREWALL_PORTS)
      for item in $value; do
        [[ $item =~ ^[0-9]+(-[0-9]+)?$ ]] || {
          echo "$file:$number: invalid port or range in SDR_FIREWALL_PORTS: $item" >&2
          return 2
        }
        local first=${item%%-*} last=${item##*-}
        if (( 10#$first < 1 || 10#$first > 65535 || 10#$last < 1 || 10#$last > 65535 || 10#$first > 10#$last )); then
          echo "$file:$number: port or range outside 1-65535 in SDR_FIREWALL_PORTS: $item" >&2
          return 2
        fi
        if [[ $item != 55132 ]] && (( 10#$first <= 55132 && 10#$last >= 55132 )); then
          echo "$file:$number: SDR_FIREWALL_PORTS range $item includes reserved SoapyRemote port 55132; use SDR_SOAPYREMOTE_NETS" >&2
          return 2
        fi
      done
      ;;
    *)
      echo "$file:$number: unknown setting $key" >&2
      return 2
      ;;
  esac
}

load_sdr_box_conf() {
  local file=${1:-/etc/sdr-box.conf} line key raw value number=0
  [[ -e $file ]] || return 0
  [[ -f $file && -r $file ]] || {
    echo "$file: configuration is not a readable regular file" >&2
    return 2
  }
  while IFS= read -r line || [[ -n $line ]]; do
    number=$((number + 1))
    line=${line%$'\r'}
    line=$(_sdr_box_conf_trim "$line")
    [[ -z $line || $line == \#* ]] && continue
    if [[ ! $line =~ ^([A-Z][A-Z0-9_]*)[[:space:]]*=(.*)$ ]]; then
      echo "$file:$number: expected NAME=value" >&2
      return 2
    fi
    key=${BASH_REMATCH[1]}
    raw=${BASH_REMATCH[2]}
    value=$(_sdr_box_conf_value "$file" "$number" "$raw") || return
    _sdr_box_conf_validate "$file" "$number" "$key" "$value" || return
    printf -v "$key" '%s' "$value"
  done < "$file"
}

confirm() {
  # confirm "Question?"  -> returns 0 on yes. SDRBOX_YES=1 skips the prompt.
  [[ "${SDRBOX_YES:-0}" == 1 ]] && return 0
  local reply
  read -r -p "$1 [y/N] " reply
  [[ "$reply" =~ ^[Yy]$ ]]
}

# USB vendor:product IDs for the hardware in this box.
USB_RTLSDR="0bda:2838"      # RTL-SDR Blog V3 and NooElec NESDR (RTL2832U)
USB_RTLSDR_ALT="0bda:2832"  # RTL2832U sticks with the chip's other ID
USB_AIRSPY="1d50:60a1"      # Airspy R2
USB_AIRSPYHF="03eb:800c"    # Airspy HF+ Dual Port and Discovery
USB_HACKRF="1d50:6089"      # HackRF One (stock firmware or Mayhem HackRF mode)
USB_HACKRF_DFU="1fc9:000c"  # HackRF in DFU recovery mode
USB_BLADERF1="2cf0:5246"    # bladeRF 1 (x40 / x115)
USB_BLADERF1_OLD="1d50:6066" # bladeRF 1 with very old FX3 firmware
USB_BLADERF2="2cf0:5250"    # bladeRF 2.0 micro (xA4 / xA9)
USB_RSP1="1df7:2500"        # SDRplay RSP1
USB_RSP1A="1df7:3000"       # SDRplay RSP1A
USB_RSP2="1df7:3010"        # SDRplay RSP2
USB_RSPDUO="1df7:3020"      # SDRplay RSPduo
USB_RSPDX="1df7:3030"       # SDRplay RSPdx
USB_RSP1B="1df7:3050"       # SDRplay RSP1B
USB_RSPDX_R2="1df7:3060"    # SDRplay RSPdx-R2

usb_present() { lsusb -d "$1" >/dev/null 2>&1; }

# The bladeRF checks open one board only, then pin every further CLI call
# to its reported serial. Two copies of the same USB ID are ambiguous too.
bladerf_usb_id() {
  local id found="" matches
  for id in "$USB_BLADERF1" "$USB_BLADERF1_OLD" "$USB_BLADERF2"; do
    matches=$(lsusb -d "$id" 2>/dev/null) || continue
    [[ -n "$matches" ]] || continue
    if [[ -n $found || "$matches" == *$'\n'* ]]; then
      echo "multiple bladeRF boards detected, connect only the intended one"
      return 1
    fi
    found=$id
  done
  if [[ -z $found ]]; then
    echo "no bladeRF ($USB_BLADERF1, $USB_BLADERF1_OLD or $USB_BLADERF2) on USB"
    return 1
  fi
  echo "$found"
}

# Reject missing and duplicate fields, including conflicting SMB reports.
bladerf_field() { # bladerf_field "smb mode" <<<"$output"
  awk -F: -v key="$1" '
    { k = tolower($1); sub(/^[[:space:]]+/, "", k); sub(/[[:space:]]+$/, "", k); sub(/ #$/, "", k) }
    k == key { n++; v = $2; sub(/^[[:space:]]+/, "", v); sub(/[[:space:]]+$/, "", v); if (NF != 2) bad = 1 }
    END { if (bad || n != 1 || v == "") exit 1; print v }'
}

bladerf_native_frequency() {
  [[ $1 =~ ^[0-9]{8,10}$ ]] || return 1
  if [[ $2 == "$USB_BLADERF2" ]]; then
    (( 10#$1 >= 47000000 && 10#$1 <= 6000000000 ))
  else
    (( 10#$1 >= 300000000 && 10#$1 <= 3800000000 ))
  fi
}

# _usb_devices <vid:pid...>: the sysfs folder of every such device, one per line.
_usb_devices() {
  local d id
  for d in "${SDRBOX_SYSFS_USB:-/sys/bus/usb/devices}"/*; do
    [[ -r $d/idVendor && -r $d/idProduct ]] || continue
    for id in "$@"; do
      if [[ $(<"$d/idVendor") == "${id%%:*}" && $(<"$d/idProduct") == "${id##*:}" ]]; then
        echo "$d"; break
      fi
    done
  done
}

# _usb_driver <sysfs folder>: the driver bound to interface 0, or nothing.
_usb_driver() {
  local drv
  drv=$(readlink "$1/${1##*/}:1.0/driver" 2>/dev/null) || return 0
  echo "${drv##*/}"
}

# usb_holder <vid:pid>: who holds interface 0 of the first such device, from sysfs.
# Prints nothing (free), "usbfs" (a program has it open: OpenWebRX+, an sdrbox job,
# airspy_rx...) or a kernel driver name such as "airspy" or "dvb_usb_rtl28xxu".
usb_holder() {
  local d
  d=$(_usb_devices "$1" | head -n1)
  [[ -z $d ]] || _usb_driver "$d"
}

# usb_all_busy <vid:pid...>: true when at least one such device is plugged in
# and a program holds every one of them (usbfs). Two RTL sticks, one used by a
# station and one free, are not "all busy": the free one is still tested.
usb_all_busy() {
  local d n=0
  while IFS= read -r d; do
    [[ -n $d ]] || continue
    [[ $(_usb_driver "$d") == usbfs ]] || return 1
    n=$((n + 1))
  done < <(_usb_devices "$@")
  [[ $n -gt 0 ]]
}

# usb_any_busy <vid:pid...>: true when a program holds at least one such device.
usb_any_busy() {
  local d
  while IFS= read -r d; do
    [[ -n $d && $(_usb_driver "$d") == usbfs ]] && return 0
  done < <(_usb_devices "$@")
  return 1
}

# usb_user <vid:pid...>: "PID command" of a process that has one of these
# devices open (from /proc; as root this sees every process), or nothing.
usb_user() {
  local d node f p
  while IFS= read -r d; do
    [[ -n $d ]] || continue
    node=$(printf '/dev/bus/usb/%03d/%03d' "$(<"$d/busnum")" "$(<"$d/devnum")") || continue
    for f in /proc/[0-9]*/fd/*; do
      [[ $(readlink "$f" 2>/dev/null) == "$node" ]] || continue
      p=${f#/proc/}; p=${p%%/*}
      echo "$p $(tr '\0' ' ' <"/proc/$p/cmdline" 2>/dev/null | cut -c1-80)"; return 0
    done
  done < <(_usb_devices "$@")
  return 0
}

# holder_hint <vid:pid>: one sentence on why a radio's tool cannot open it, or nothing.
holder_hint() {
  local h; h=$(usb_holder "$1")
  case "$h" in
    "") ;;
    usbfs) echo "another program has it open (OpenWebRX+, an sdrbox job or a capture); stop that first" ;;
    *) echo "kernel driver '$h' holds it; run: sudo modprobe -r $h (sdr-box-blacklist.conf keeps it off from the next boot)" ;;
  esac
}

# ---------------------------------------------------------------- distributions
# Supported targets, tested in parallel:
#   ubuntu 26.04 (resolute)  and  debian 13 (trixie)
detect_distro() {
  # shellcheck disable=SC1091
  . /etc/os-release
  DISTRO="${ID:-unknown}"; DISTRO_VERSION="${VERSION_ID:-}"; CODENAME="${VERSION_CODENAME:-}"
  case "$DISTRO:$DISTRO_VERSION" in
    ubuntu:26.04|debian:13) DISTRO_SUPPORTED=1 ;;
    *) DISTRO_SUPPORTED=0 ;;
  esac
}

# The user who should get device access: SDRBOX_USER, else the sudo caller.
target_user() { echo "${SDRBOX_USER:-${SUDO_USER:-$(logname 2>/dev/null || echo root)}}"; }

# Install packages one by one so a single missing name never blocks the rest.
# Extra apt options (e.g. -t trixie-backports) go in APT_EXTRA.
install_each() {
  local missing=() p
  for p in "$@"; do
    # shellcheck disable=SC2086
    if apt-get install -y -qq ${APT_EXTRA:-} "$p" >/dev/null 2>&1; then printf '  %-28s ok\n' "$p"
    else printf '  %-28s %sunavailable%s\n' "$p" "$c_warn" "$c_off"; missing+=("$p"); drop_broken >/dev/null; fi
  done
  [[ ${#missing[@]} -eq 0 ]] || warn "Not installed: ${missing[*]}"
  return 0
}

# Purge packages a failed install left unpacked or half-configured (a firmware
# downloader without network, say), so the next apt-get install still works.
# Prints the names it purged.
drop_broken() {
  local p
  while read -r p; do
    [[ -n "$p" ]] || continue
    dpkg --purge --force-remove-reinstreq "$p" >/dev/null 2>&1 || true
    echo "$p"
  done < <(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 2>/dev/null | awk 'substr($1,2,1) ~ /[UFH]/ {print $2}')
}

# Read a package list from config/packages/<name>.list (comments and blanks skipped).
pkglist() { grep -vE '^\s*(#|$)' "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../config/packages/$1.list"; }

# Enable the extra archive parts each distribution needs, then apt-get update.
# Sets BACKPORTS to the apt option for Debian backports (empty on Ubuntu).
setup_repos() {
  case "$DISTRO" in
    ubuntu)
      info "Enabling the universe component"
      apt-get update -qq
      apt-get install -y -qq software-properties-common >/dev/null
      add-apt-repository -y universe >/dev/null
      BACKPORTS="" ;;
    debian)
      # bladeRF FPGA and FX3 packages live in contrib (they fetch the images from Nuand).
      info "Enabling the contrib component"
      [[ -f /etc/apt/sources.list.d/debian.sources ]] && \
        sed -i -E '/^Components:/{/contrib/! s/$/ contrib/}' /etc/apt/sources.list.d/debian.sources
      [[ -f /etc/apt/sources.list ]] && \
        sed -i -E '/^deb .*debian/{/contrib/! s/ main/ main contrib/}' /etc/apt/sources.list
      BACKPORTS=""
      # Only stable releases have a backports suite (testing and sid do not).
      if [[ -n "$CODENAME" && $CODENAME != sid && ${DISTRO_SUPPORTED:-0} == 1 ]]; then
        info "Enabling ${CODENAME}-backports (newer SDR++)"
        cat > /etc/apt/sources.list.d/sdr-box-backports.sources <<EOT
Types: deb
URIs: http://deb.debian.org/debian
Suites: ${CODENAME}-backports
Components: main contrib
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
EOT
        BACKPORTS="-t ${CODENAME}-backports"
      fi ;;
    *) BACKPORTS="" ;;
  esac
  if ! apt-get update -qq; then
    # A missing backports suite (mirror without it, unreleased codename) must
    # not stop the install: drop our source and carry on without it.
    if [[ -f /etc/apt/sources.list.d/sdr-box-backports.sources ]]; then
      warn "${CODENAME}-backports is not reachable here; continuing without it (SDR++ falls back to the upstream .deb)"
      rm -f /etc/apt/sources.list.d/sdr-box-backports.sources
      BACKPORTS=""
      apt-get update -qq
    else
      return 1
    fi
  fi
}

# Has apt a candidate for this package (from any enabled source)?
apt_has() {
  local cand
  cand=$(apt-cache policy "$1" 2>/dev/null | awk '/Candidate:/{print $2; exit}')
  [[ -n "$cand" && "$cand" != "(none)" ]]
}

# The package that provides `docker compose` (Compose v2) on this system,
# from the main archive, never backports:
#   docker-compose-plugin  Docker's own apt repository, if it is configured
#   docker-compose-v2      Ubuntu (universe)
#   docker-compose         Debian 13 (2.x, installs the CLI plugin)
# Prints nothing when none of them is available.
compose_package() {
  local p
  for p in docker-compose-plugin docker-compose-v2 docker-compose; do
    if apt_has "$p"; then echo "$p"; return 0; fi
  done
  return 1
}

# Docker Engine plus Compose v2, for OpenWebRX+ and the map. Keeps an engine
# that is already there (docker-ce from Docker's repository, or docker.io), so
# the two never fight over the same files. Only warns when something is missing.
install_docker() {
  local compose
  if have docker; then
    ok "Docker already installed ($(docker --version 2>/dev/null | head -n1))"
  elif apt_has docker-ce && ! apt_has docker.io; then
    install_each docker-ce docker-ce-cli containerd.io
  else
    install_each docker.io
  fi
  if docker compose version >/dev/null 2>&1; then
    ok "Compose already works ($(docker compose version --short 2>/dev/null))"
    return 0
  fi
  if compose=$(compose_package); then
    install_each "$compose"
  fi
  if docker compose version >/dev/null 2>&1; then
    ok "docker compose $(docker compose version --short 2>/dev/null) ready"
  else
    warn "No Compose v2 package found (docker-compose-v2 / docker-compose / docker-compose-plugin)."
    warn "OpenWebRX+ and the map need 'docker compose'. See docs/install.md, \"Docker and Compose\"."
  fi
  return 0
}

# The owner's own settings for the container (another image, more folders): a
# Compose file merged over openwebrx/docker-compose.yml. Updates never write it.
OWRX_LOCAL=${SDRBOX_OWRX_COMPOSE:-/etc/sdrbox/openwebrx.yml}

# Set OWRX_FILES to the -f options for docker compose. Returns 1 when the
# owner's file can't be used, so that nobody falls back to the stock image
# without being told. The file decides what Docker runs as root: only root (or
# whoever runs this) may be able to write it.
# Usage: openwebrx_files <compose file>
openwebrx_files() {
  local owner mode
  OWRX_FILES=(-f "$1")
  [[ -e $OWRX_LOCAL || -L $OWRX_LOCAL ]] || return 0
  if [[ ! -f $OWRX_LOCAL || -L $OWRX_LOCAL ]] ||
     ! read -r owner mode < <(stat -c '%u %a' -- "$OWRX_LOCAL"); then
    warn "$OWRX_LOCAL must be a regular Compose file, not a symbolic link"
    return 1
  fi
  if [[ $owner != 0 && $owner != "$EUID" ]] || (( 8#$mode & 8#022 )); then
    warn "$OWRX_LOCAL must belong to root and be writable by root only: sudo chown root: $OWRX_LOCAL; sudo chmod 644 $OWRX_LOCAL"
    return 1
  fi
  OWRX_FILES+=(-f "$OWRX_LOCAL")
  if ! docker compose "${OWRX_FILES[@]}" config -q; then
    warn "docker compose can't use $OWRX_LOCAL (message above)"
    return 1
  fi
  info "OpenWebRX+: your settings in $OWRX_LOCAL are applied on top"
}

# Apply a changed adsb/docker-compose.yml (a new pinned map image, say) to the
# aircraft map container made from it. A map that is stopped, unchanged or made
# somewhere else is left alone.
# Usage: adsb_map_apply <adsb folder>. Returns 1 when Compose failed.
adsb_map_apply() {
  local dir made want have
  dir=$(readlink -f "$1") || return 1
  made=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' tar1090 2>/dev/null)
  if [[ $made != "$dir" ]]; then
    ok "Aircraft map: made in ${made:-an unknown place}, not touched"; return 0
  fi
  if [[ $(docker inspect -f '{{.State.Running}}' tar1090 2>/dev/null) != true ]]; then
    ok "Aircraft map: stopped, stays stopped (sudo ./scripts/06-adsb.sh starts it)"; return 0
  fi
  want=$(cd "$dir" && docker compose config --hash tar1090 2>/dev/null | awk '{print $2}')
  have=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.config-hash"}}' tar1090 2>/dev/null)
  if [[ -n $want && $want == "$have" ]]; then ok "Aircraft map unchanged: left running"; return 0; fi
  (cd "$dir" && docker compose up -d) >/dev/null 2>&1 || return 1
  ok "Aircraft map updated"
}

# Bring the OpenWebRX+ container made from openwebrx/docker-compose.yml up to
# date, touching it only when something it is made from changed (#116): the
# service definition (image reference, ports, USB passthrough, volumes, which
# Compose sums up in the container's config-hash label) or the image the
# reference resolves to. A recreate drops every listener for about 10 s, so an
# unchanged container is left as it is, running or stopped. The settings in
# /var/lib/openwebrx are a bind mount and not this function's business: sdrbox
# restarts OpenWebRX+ itself when it changes the device list there.
# Usage: openwebrx_apply <compose file>. Returns 1 when Compose failed.
openwebrx_apply() {
  local want have ref img_want img_have before after running
  local -a why=() OWRX_FILES=()
  openwebrx_files "$1" || return 1
  want=$(docker compose "${OWRX_FILES[@]}" config --hash openwebrx 2>/dev/null | awk '$1 == "openwebrx" {print $2}')
  have=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.config-hash"}}' openwebrx 2>/dev/null)
  [[ -n $want && $want == "$have" ]] || why+=("service definition")
  ref=$(docker compose "${OWRX_FILES[@]}" config --images 2>/dev/null | head -n1)
  img_want=$(docker image inspect -f '{{.Id}}' "$ref" 2>/dev/null)
  img_have=$(docker inspect -f '{{.Image}}' openwebrx 2>/dev/null)
  if [[ -z $img_want ]]; then why+=("image ${ref:-?} not on this box yet")
  elif [[ $img_want != "$img_have" ]]; then why+=("image"); fi
  if [[ ${#why[@]} -eq 0 ]]; then
    running=$(docker inspect -f '{{.State.Running}}' openwebrx 2>/dev/null)
    if [[ $running == true ]]; then
      ok "OpenWebRX+ unchanged (same service definition and image): container left running, listeners stay connected"
    else
      ok "OpenWebRX+ unchanged; its container is stopped and stays stopped (start it: docker start openwebrx)"
    fi
    return 0
  fi
  local reasons
  reasons=$(printf '%s, ' "${why[@]}")
  info "OpenWebRX+ changed (${reasons%, }): applying it with docker compose"
  before=$(docker inspect -f '{{.Id}} {{.State.StartedAt}}' openwebrx 2>/dev/null)
  docker compose "${OWRX_FILES[@]}" up -d --remove-orphans >/dev/null 2>&1 || return 1
  after=$(docker inspect -f '{{.Id}} {{.State.StartedAt}}' openwebrx 2>/dev/null)
  if [[ -n $before && $before == "$after" ]]; then
    ok "OpenWebRX+ container already matched; Compose left it running"
  else
    ok "OpenWebRX+ container recreated; listeners reconnect in about 10 s"
  fi
}

# An OpenWebRX+ account for sdrbox (issue 116), so the bridge can take a radio
# away from a running OpenWebRX+ through its settings page instead of
# restarting the container and dropping every listener. Created once with a
# random password, kept in /etc/sdrbox/openwebrx-login (owner sdr, mode 0600),
# which sdrbox uses by default (`openwebrx: login: false` turns it off).
# OpenWebRX+ re-reads its
# users file, so no restart is needed. SDRBOX_OWRX_LOGIN=0 skips it.
# Usage: openwebrx_bridge_login. Never fails the install.
openwebrx_bridge_login() {
  local file=/etc/sdrbox/openwebrx-login user=sdrbox pw tmp
  [[ ${SDRBOX_OWRX_LOGIN:-1} == 0 ]] && return 0
  id sdr >/dev/null 2>&1 || return 0
  [[ $(docker inspect -f '{{.State.Running}}' openwebrx 2>/dev/null) == true ]] || return 0
  if docker exec openwebrx openwebrx admin hasuser "$user" >/dev/null 2>&1; then
    if [[ -f $file && ! -L $file && -s $file ]]; then
      ok "OpenWebRX+ login for sdrbox already set up ($file)"
    else
      warn "OpenWebRX+ user $user already exists. Its password was left unchanged. See docs/openwebrx-devices.md"
    fi
    return 0
  fi
  if [[ -e $file || -L $file ]]; then
    warn "$file already exists. No OpenWebRX+ user was created. See docs/openwebrx-devices.md"
    return 0
  fi
  # Stage a private file before adding the account. Preserve any existing
  # directory permissions and never overwrite a concurrent installer's file.
  if ! mkdir -p "${file%/*}" || ! tmp=$(mktemp "$file.XXXXXXXX"); then
    warn "Cannot prepare $file. Skipping the OpenWebRX+ login."
    return 0
  fi
  if ! pw=$(head -c 24 /dev/urandom | base64 | tr '+/' '-_') || [[ ${#pw} != 32 ]] ||
     ! printf '%s\n' "$pw" >"$tmp" || ! chown sdr "$tmp"; then
    rm -f -- "$tmp"
    warn "Cannot prepare a private password file. Skipping the OpenWebRX+ login."
    return 0
  fi
  # -e NAME without a value: Docker takes it from this environment, so the
  # password never shows in the process list.
  if ! OWRX_PASSWORD="$pw" docker exec -e OWRX_PASSWORD openwebrx \
       openwebrx admin --noninteractive adduser "$user" >/dev/null 2>&1; then
    warn "Could not create the OpenWebRX+ user $user. See docs/openwebrx-devices.md"
  elif ! ln -T -- "$tmp" "$file"; then
    warn "OpenWebRX+ user $user created but $file could not be installed. See docs/openwebrx-devices.md"
  else
    ok "OpenWebRX+ user $user created for sdrbox (password in $file). Restart with sudo systemctl try-restart sdrbox"
  fi
  rm -f -- "$tmp"
}

# SDR++ is in Debian 13 backports but not in the Ubuntu 26.04 archive.
# Fallback: an immutable snapshot of an upstream release asset, identified by
# GitHub asset ID and checked against scripts/sdrpp-pins.txt before apt sees it.
# Upstream updates the files behind its `nightly` tag in place; never download
# that mutable URL here. Updating SDR++ is an explicit review of the asset ID,
# filename and SHA-256 together.
# The desktop SDR apps (config/packages/desktop.list). SDR++ is only in
# backports on Debian 13 (else upstream's .deb); the rest is in the main archive.
# Needs setup_repos first (BACKPORTS).
install_desktop() {
  local p desk=()
  mapfile -t desk < <(pkglist desktop)
  for p in "${desk[@]}"; do
    if [[ $p == sdrpp ]]; then
      if apt-cache policy sdrpp 2>/dev/null | grep 'Candidate: [0-9]' >/dev/null; then APT_EXTRA="${BACKPORTS:-}" install_each sdrpp
      else install_sdrpp_upstream; fi
    else install_each "$p"; fi
  done
}

install_sdrpp_upstream() {
  local pins arch row asset sha name url tmp file got_arch got_package
  pins="${SDRBOX_SDRPP_PINS:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sdrpp-pins.txt}"
  arch=$(dpkg --print-architecture)
  [[ -r $pins ]] || die "SDR++ pin table is missing: $pins (refusing an unverified download)"
  row=$(awk -v d="$DISTRO" -v c="$CODENAME" -v a="$arch" \
    '$1 == d && $2 == c && $3 == a {print $4, $5, $6}' "$pins")
  if [[ -z $row ]]; then
    warn "No verified SDR++ package is pinned for ${DISTRO} ${CODENAME} ${arch}; not installing one"
    warn "Use the distribution package or build a reviewed commit explicitly with sdr-build"
    return 0
  fi
  read -r asset sha name <<<"$row"
  [[ $asset =~ ^[0-9]+$ && $sha =~ ^[0-9a-f]{64}$ && $name != */* ]] \
    || die "Bad SDR++ entry for ${DISTRO} ${CODENAME} ${arch} in $pins"
  url="https://api.github.com/repos/AlexandreRouma/SDRPlusPlus/releases/assets/$asset"
  tmp=$(mktemp -d); file="$tmp/$name"
  if [[ -n ${SDRBOX_SDRPP_DEB:-} ]]; then
    # Verify the private copy below just like a network download.
    if ! cp -- "$SDRBOX_SDRPP_DEB" "$file"; then
      rm -rf "$tmp"
      die "Cannot stage the pinned SDR++ package"
    fi
  elif ! curl --fail --location --silent --show-error --retry 3 \
      -H 'Accept: application/octet-stream' -H 'X-GitHub-Api-Version: 2022-11-28' \
      -o "$file" "$url"; then
    rm -rf "$tmp"
    die "Could not download the pinned SDR++ asset $asset; not falling back to mutable nightly bytes"
  fi
  if ! printf '%s  %s\n' "$sha" "$file" | sha256sum --check --status; then
    rm -rf "$tmp"
    die "SDR++ asset $asset failed its SHA-256 check; not installing it"
  fi
  got_package=$(dpkg-deb -f "$file" Package 2>/dev/null || true)
  got_arch=$(dpkg-deb -f "$file" Architecture 2>/dev/null || true)
  # Upstream currently labels these packages Architecture: all even though the
  # asset filename identifies the reviewed CPU build.  Accept Debian's `all`
  # marker as well as an explicit target architecture; reject every other
  # architecture before apt is allowed to inspect the package.
  if [[ $got_package != sdrpp || ( $got_arch != all && $got_arch != "$arch" ) ]]; then
    rm -rf "$tmp"
    die "SDR++ asset $asset is package '$got_package' for '$got_arch', expected sdrpp for '$arch'"
  fi
  info "Installing verified SDR++ snapshot ($name, asset $asset)"
  if apt-get install -y -qq "$file" >/dev/null 2>&1; then
    rm -rf "$tmp"
    ok "SDR++ installed (verified SHA-256)"
    return 0
  fi
  rm -rf "$tmp"
  die "The verified SDR++ package did not install cleanly"
}

# The workstation's Python venv (04-workstation.sh). It sees the system site
# packages, so the apt-installed SoapySDR, GNU Radio and numpy bindings work in
# it. pip must not replace those: a newer h11 or httpcore in the venv breaks
# the apt-installed httpx/httpcore that sdrbox's web stack pulls in, and pip
# prints "dependency resolver ... incompatible". So the install is constrained
# to the versions apt already has; only packages the system lacks come from PyPI.
# Usage: setup_python_venv VENV PACKAGE...
setup_python_venv() {
  local venv=$1 cons log base new rc=0; shift
  [[ -x $venv/bin/python ]] || python3 -m venv --system-site-packages "$venv"
  "$venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade pip
  cons=$(mktemp); log=$(mktemp); base=$(mktemp)
  # Conflicts the distribution already ships with (seen before pip adds anything);
  # only new ones are worth a warning.
  "$venv/bin/python" -m pip check 2>/dev/null | grep -v '^No broken' | sort >"$base" || true
  python3 -I - > "$cons" <<'PY'
# One "name==version" line per distribution installed outside the venv.
import importlib.metadata as md
import re
seen = set()
for d in md.distributions():
    name = (d.metadata["Name"] or "").strip()
    ver = (d.version or "").strip()
    key = re.sub(r"[-_.]+", "-", name).lower()
    if not name or key in seen or key in ("pip", "setuptools", "wheel"):
        continue
    if re.fullmatch(r"\d+(\.\d+)*((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?", ver):
        seen.add(key)
        print(f"{key}=={ver}")
PY
  if "$venv/bin/python" -m pip install -q --disable-pip-version-check --constraint "$cons" "$@" >"$log" 2>&1; then
    ok "pip: $* (system packages left as apt installed them)"
  else
    # A package needs something newer than apt has: let pip add it to the
    # venv, which shadows the system copy only inside the venv.
    warn "pip: $* need newer versions than apt has; installing those inside the venv"
    grep -E '^ *(The conflict is caused by|.* depends on )' "$log" | head -n 6 | sed 's/^ */    /' >&2 || true
    "$venv/bin/python" -m pip install -q --disable-pip-version-check "$@" >"$log" 2>&1 || rc=$?
  fi
  if [[ $rc != 0 ]]; then
    warn "pip packages failed; retry later: $venv/bin/pip install $*"
    tail -n 5 "$log" >&2
  else
    "$venv/bin/python" -m pip check 2>/dev/null | grep -v '^No broken' | sort >"$log" || true
    new=$(comm -13 "$base" "$log")
    if [[ -n "$new" ]]; then
      warn "pip check: the venv added conflicts (the system packages are unchanged):"
      sed 's/^/    /' <<<"$new" >&2
    elif [[ -s "$base" ]]; then
      info "pip check: only conflicts the distribution itself ships with ($(wc -l <"$base") line(s)); none added"
    fi
  fi
  rm -f "$cons" "$log" "$base"
  return 0
}

# apt options for installing the box's own .debs: a conffile changed both by
# the admin (/etc/sdrbox/stations.yaml, written by the wizard and the editor)
# and in the new package keeps the admin's copy without asking. Without them
# apt -y stops at dpkg's conffile prompt, or fails without a terminal.
KEEP_CONFFILES=(-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

# Drain the full reply even on an early match. grep -q can make a successful
# producer exit on SIGPIPE, which pipefail reports as a failed package query.
package_installed() {
  dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null | grep '^ii' >/dev/null
}

# packaged <file>: true when an installed package ships <file> (dpkg -S).
packaged() {
  [[ -e $1 ]] && have dpkg-query && dpkg-query -S "$1" >/dev/null 2>&1
}

# install_unpackaged <mode> <src> <dest> [<packaged-file>]: `install -D -m`,
# unless an installed package ships <dest> itself or <packaged-file> (the
# /usr/lib copy of a unit the script would put in /etc/systemd/system).
# Writing over a package's file is undone by its next upgrade, and a copy in
# /etc or /usr/local shadows the package's copy and every update to it.
install_unpackaged() {
  local mode=$1 src=$2 dest=$3 pkgfile=${4:-$3}
  if packaged "$dest"; then pkgfile=$dest
  elif ! packaged "$pkgfile"; then install -D -m "$mode" "$src" "$dest"; return 0; fi
  info "  $dest: the $(dpkg-query -S "$pkgfile" 2>/dev/null | head -n1 | cut -d: -f1) package provides $pkgfile"
}

# drop_shadow <copy> <packaged-file>: remove <copy>, left in /etc or
# /usr/local by an earlier script install, once an installed package ships
# <packaged-file> and the copy is identical or a known installer shortcut.
# A copy that differs may hold local edits: it is kept
# with a warning, since it overrides the package. Returns 0 when it removed it.
drop_shadow() {
  local copy=$1 pkgfile=$2
  [[ -e $copy || -L $copy ]] && packaged "$pkgfile" || return 1
  local shortcut=0
  if [[ -L $copy ]]; then
    case "${copy##*/}:$(readlink "$copy")" in
      sdr-record:/opt/sdr-box/scripts/record-iq.sh|sdr-check:/opt/sdr-box/scripts/02-check-devices.sh)
        shortcut=1 ;;
      sdr-record:/usr/lib/sdr-box/scripts/record-iq.sh|sdr-check:/usr/lib/sdr-box/scripts/02-check-devices.sh)
        if [[ $copy -ef $pkgfile ]]; then shortcut=1; fi ;;
    esac
  fi
  if [[ $shortcut == 1 ]] || { [[ -f $copy && ! -L $copy ]] && cmp -s "$copy" "$pkgfile"; }; then
    rm -f -- "$copy"
    ok "Removed $copy (the package's $pkgfile replaces it)"
    return 0
  fi
  warn "$copy overrides the packaged $pkgfile; remove it unless you changed it on purpose"
  return 1
}

# drop_script_shadows: after the .debs are installed, remove the copies a
# script-only install (01-install.sh without --with-debs, 04-workstation.sh)
# left in /etc and /usr/local, which would hide the packaged files. A unit
# that was enabled through the removed copy is enabled again from /usr/lib.
drop_script_shadows() {
  local pair unit reload=0 relink=()
  for pair in /etc/modprobe.d/sdr-box-blacklist.conf:/usr/lib/modprobe.d/sdr-box-blacklist.conf \
              /etc/udev/rules.d/60-sdr-box.rules:/usr/lib/udev/rules.d/60-sdr-box.rules \
              /usr/local/bin/sdr-record:/usr/bin/sdr-record \
              /usr/local/bin/sdr-check:/usr/bin/sdr-check; do
    drop_shadow "${pair%%:*}" "${pair#*:}" || true
  done
  for unit in sdr-healthcheck.service sdr-healthcheck.timer sdr-box-firewall.service \
              sdrbox-backup.service sdrbox-backup.timer; do
    local enabled=0
    systemctl is-enabled --quiet "$unit" 2>/dev/null && enabled=1
    if drop_shadow "/etc/systemd/system/$unit" "/usr/lib/systemd/system/$unit"; then
      reload=1
      [[ $enabled == 0 ]] || relink+=("$unit")
    fi
  done
  [[ $reload == 1 ]] || return 0
  if [[ -d /run/systemd/system ]]; then systemctl daemon-reload || true; fi
  for unit in "${relink[@]}"; do
    systemctl reenable "$unit" >/dev/null 2>&1 || warn "Could not enable $unit again; by hand: sudo systemctl reenable $unit"
  done
  return 0
}

# note_downgrades <deb...>: say which installed packages are newer than the
# .debs about to replace them (installers pass --allow-downgrades: the
# checkout being installed wins over a build from another branch).
note_downgrades() {
  local f pkg new old
  for f in "$@"; do
    pkg=$(dpkg-deb -f "$f" Package 2>/dev/null) || continue
    new=$(dpkg-deb -f "$f" Version)
    old=$(dpkg-query -W -f='${Status} ${Version}' "$pkg" 2>/dev/null | sed -n 's/^install ok installed //p') || old=''
    if [[ -n "$old" ]] && dpkg --compare-versions "$old" gt "$new"; then
      warn "$pkg $old is installed and newer than this checkout's $new; installing $new"
    fi
  done
  return 0
}

# An apt exit status alone cannot tell us which version was configured.
verify_installed_debs() {
  local f pkg expected actual
  for f in "$@"; do
    pkg=$(dpkg-deb -f "$f" Package) || die "Cannot read package name from $f"
    expected=$(dpkg-deb -f "$f" Version) || die "Cannot read version from $f"
    actual=$(dpkg-query -W -f='${db:Status-Status} ${Version}' "$pkg" 2>/dev/null) || actual=missing
    [[ "$actual" == "installed $expected" ]] ||
      die "$pkg should be installed at $expected, but dpkg reports: $actual"
  done
}
